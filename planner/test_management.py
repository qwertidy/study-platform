"""Archive, pause, unconfirmed deadlines, whole steps, daily limit, one-off times, task list and versions."""
from datetime import time, timedelta
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from .busy import busy_periods
from .calendar_data import calendar_events
from .estimates import estimate_hint
from .models import AvailabilityRule, BusyBlock, Course, ExtraAvailability, PlannerPreference, PlanVersion, RecurringBusyBlock, RecurringBusyException, ScheduleItem, Step, StudyLog, Task
from .overview import task_rows
from .scheduling import active_plan
from .test_daily_use import at
from .test_plan_rules import PlanRuleTests as Base


class Rules(Base):
    """Reuses the helpers of the rule tests, not the tests themselves."""


for name in [name for name in dir(Base) if name.startswith("test_")]:
    setattr(Rules, name, None)
del Base


class SchedulingTests(Rules):
    def limit(self, daily=0, session=0):
        PlannerPreference.objects.update_or_create(user=self.user, defaults={"daily_minutes": daily, "session_minutes": session})

    def test_s03_whole_step_needs_one_long_opening(self):
        step, = self.task(at(23, day=5), 150)
        Step.objects.update(splittable=False)
        slots, missing, conflicts = self.build()
        self.assertEqual((slots, missing[0]["reason"], conflicts), ([], "沒有夠長的空檔", []))
        self.assertIn("需要連續 150 分鐘；期限前最長的空檔是 120 分鐘", missing[0]["detail"])
        ExtraAvailability.objects.create(user=self.user, start=at(21, day=2), end=at(22, day=2))
        slots, missing, conflicts = self.build()
        self.assertEqual((slots[0]["start"], slots[-1]["end"], len(slots), missing, conflicts), (at(19, day=2), at(21, 30, day=2), 5, [], []))

    def test_s04_splittable_work_uses_two_openings(self):
        self.limit()
        AvailabilityRule.objects.all().delete()
        ExtraAvailability.objects.create(user=self.user, start=at(19), end=at(20, 30))
        ExtraAvailability.objects.create(user=self.user, start=at(19, day=1), end=at(20, day=1))
        self.task(at(23, day=5), 150)
        slots, missing, conflicts = self.build()
        self.assertEqual(([s["start"].day for s in slots], missing, conflicts), ([8, 8, 8, 9, 9], [], []))

    def test_s15_work_beyond_the_two_weeks_is_reported(self):
        AvailabilityRule.objects.all().delete()
        ExtraAvailability.objects.create(user=self.user, start=at(19), end=at(20))
        self.task(at(23, day=20), 120)
        slots, missing, _ = self.build()
        self.assertEqual((len(slots), missing[0]["minutes"], missing[0]["reason"]), (2, 60, "超出 14 天"))

    def test_whole_step_is_held_before_small_steps_break_up_the_opening(self):
        self.limit()
        mock, = self.task(at(23, day=1), 120)
        Step.objects.update(splittable=False)
        self.task(at(22, day=0), 30)  # takes 19:00 today, so the two hours only fit tomorrow
        self.task(at(20, day=1), 90)  # would take 19:00 tomorrow when filled in time order only
        slots, missing, conflicts = self.build()
        self.assertEqual((missing, conflicts), ([], []))
        self.assertEqual([s["start"] for s in slots if s["step"] == mock], [at(19, day=1) + n * timedelta(minutes=30) for n in range(4)])

    def test_whole_step_in_progress_is_not_moved(self):
        step, = self.task(at(23, day=5), 120)
        Step.objects.update(splittable=False)
        for n in range(4):
            self.item(step, at(17, 45) + n * timedelta(minutes=30), locked=False)
        self.assertEqual([s["start"] for s in self.build()[0]], [at(17, 45) + n * timedelta(minutes=30) for n in range(4)])

    def test_lock_on_part_of_a_whole_step_is_reported(self):
        step, = self.task(at(23, day=5), 120)
        self.item(step, at(19))
        Step.objects.update(splittable=False)
        slots, missing, conflicts = self.build()
        self.assertEqual((len(slots), missing[0]["reason"], conflicts), (1, "鎖定衝突", ["這個步驟不可拆分，這段時間不夠做完"]))

    def test_whole_step_moves_and_is_added_in_one_piece(self):
        step, = self.task(at(23, day=5), 60)
        Step.objects.update(splittable=False)
        self.client.post(reverse("schedule_item_add"), {"step": step.pk, "start_0": "2026-12-08", "start_1": "19:00"})
        first = active_plan(self.user).items.first()
        self.assertEqual(active_plan(self.user).items.count(), 2)
        self.client.post(reverse("schedule_item_edit", args=[first.pk]) + "?single=1", {"start_0": "2026-12-09", "start_1": "19:00"})
        self.assertEqual([i.start for i in active_plan(self.user).items.all()], [at(19, day=1), at(19, 30, day=1)])

    def test_s13_paused_prerequisite_holds_back_everything_after_it(self):
        first, second, third = self.task(at(23, day=5), 30, 30, 30)
        self.client.post(reverse("pause_step", args=[first.task_id, first.pk]))
        slots, missing, conflicts = self.build()
        self.assertEqual((slots, conflicts, [(m["step"], m["reason"]) for m in missing]), ([], [], [(second, "前置步驟已暫停"), (third, "前置步驟已暫停")]))
        self.assertContains(self.client.get(reverse("schedule_preview")), "「第1步」暫停中")
        self.client.post(reverse("pause_step", args=[first.task_id, first.pk]))
        self.assertEqual(len(self.build()[0]), 3)

    def test_s14_unconfirmed_deadline_is_left_out_and_shown(self):
        step, = self.task(None, 60)
        self.assertEqual(self.build(), ([], [], []))
        for url in ("schedule_preview", "dashboard"):
            self.assertContains(self.client.get(reverse(url)), reverse("edit_task", args=[step.task_id]))
        self.assertContains(self.client.get(reverse("task_detail", args=[step.task_id])), "期限待確認")

    def test_pausing_with_a_locked_slot_is_a_conflict(self):
        step, = self.task(at(23, day=5), 60)
        self.item(step, at(19))
        self.client.post(reverse("pause_task", args=[step.task_id]))
        self.assertEqual(self.build()[2], ["步驟或課業已暫停"])
        self.assertContains(self.client.get(reverse("dashboard")), "目前的週曆已經不符合")
        self.assertNotContains(self.client.get(reverse("schedule_preview")), "接受這份安排")
        ScheduleItem.objects.update(locked=False)
        self.assertEqual(self.build(), ([], [], []))

    def test_daily_limit_spreads_work_but_never_loses_any(self):
        self.task(at(23, day=5), 120)
        self.limit(daily=60)
        self.assertEqual([s["start"] for s in self.build()[0]], [at(19), at(19, 30), at(19, day=1), at(19, 30, day=1)])
        Task.objects.update(deadline=at(23))
        slots, missing, _ = self.build()
        self.assertEqual((len(slots), missing), (4, []))
        self.client.post(reverse("schedule_accept"))
        self.assertContains(self.client.get(reverse("schedule_preview")), "超過每天 1 小時的上限")

    def test_overlapping_windows_never_give_overlapping_slots(self):
        AvailabilityRule.objects.create(user=self.user, weekday=1, start=time(19, 15), end=time(21, 30))
        self.limit()
        self.task(at(23), 150)
        slots, missing, conflicts = self.build()
        self.assertEqual((len(slots), missing, conflicts), (5, [], []))

    def test_weekly_busy_time_can_be_cancelled_or_moved_once(self):
        rule = RecurringBusyBlock.objects.create(user=self.user, title="打工", weekday=1, start=time(19), end=time(21), start_date=at(0).date())
        self.task(at(23), 30)
        self.assertEqual(self.build()[0], [])
        url = reverse("add_recurring_exception", args=[rule.pk])
        self.assertContains(self.client.post(url, {"date": "2026-12-09", "cancelled": "on"}), "沒有行程")
        self.assertContains(self.client.post(url, {"date": "2026-12-08"}), "請填寫新的開始與結束時間")
        self.client.post(url, {"date": "2026-12-08", "start": "20:00", "end": "21:00"})
        self.assertEqual([s["start"] for s in self.build()[0]], [at(19)])
        self.assertContains(self.client.post(url, {"date": "2026-12-08", "cancelled": "on"}), "已經調整過")
        RecurringBusyException.objects.update(start=None, end=None)
        self.assertEqual([p.start for p in busy_periods(self.user, at(0), at(23, day=8))], [at(19, day=7)])
        series = [e for e in calendar_events(self.user, []) if "打工" in e.get("title", "")]
        self.assertEqual([(e["startRecur"], e.get("endRecur")) for e in series], [("2026-12-09", None)])
        self.client.post(reverse("delete_recurring_exception", args=[RecurringBusyException.objects.get().pk]))
        self.assertEqual(self.build()[0], [])

    def test_extra_time_is_used_and_checked(self):
        AvailabilityRule.objects.all().delete()
        step, = self.task(at(23, day=5), 30)
        form = {"date": "2026-12-12", "start": "14:00", "end": "13:00"}
        self.assertContains(self.client.post(reverse("add_extra_time"), form), "必須晚於")
        self.client.post(reverse("add_extra_time"), {**form, "end": "15:00"})
        slots, _, conflicts = self.build()
        self.assertEqual(([s["start"] for s in slots], conflicts), ([at(14, day=4)], []))
        item = self.item(step, at(14, day=4))
        self.client.post(reverse("delete_extra_time", args=[ExtraAvailability.objects.get().pk]))
        self.assertEqual(self.build()[2], ["不在可用時間內"])
        self.assertTrue(item.pk)


class ManagementTests(Rules):
    def test_progress_records_survive_deleting_steps_and_tasks(self):
        steps = self.task(at(23, day=5), *[60] * 5)
        for step in steps:
            StudyLog.objects.create(user=self.user, step=step, minutes=90)
        Step.objects.update(status="done")
        hint = estimate_hint(self.user, "assignment")
        self.item(steps[0], at(19), locked=False)
        self.client.post(reverse("delete_step", args=[steps[0].task_id, steps[0].pk]))
        page = self.client.get(reverse("task_detail", args=[steps[0].task_id]))
        self.assertEqual((page.context["summary"]["total"], ScheduleItem.objects.count(), steps[1].depends_on.count()), (4, 0, 0))
        self.assertContains(page, "已封存的步驟（1）")
        self.assertEqual(estimate_hint(self.user, "assignment"), hint)
        self.client.post(reverse("restore_step", args=[steps[0].task_id, steps[0].pk]))
        self.assertEqual(Step.objects.count(), 5)
        delete = reverse("delete_task", args=[steps[0].task_id])
        self.client.post(delete)
        self.assertEqual((estimate_hint(self.user, "assignment"), StudyLog.objects.count()), (hint, 5))
        self.assertNotContains(self.client.get(reverse("dashboard")), "作業</a>")
        self.assertContains(self.client.get(reverse("task_list"), {"status": "archived"}), "已封存")
        self.client.post(delete)
        self.assertEqual((Task.objects.count(), StudyLog.objects.count()), (0, 0))

    def test_unused_step_is_really_deleted(self):
        step, = self.task(at(23), 30)
        self.client.post(reverse("delete_step", args=[step.task_id, step.pk]))
        self.assertEqual(Step.everything.count(), 0)

    def test_semesters_and_archived_courses(self):
        step, = self.task(at(23, day=5), 30)
        add = reverse("add_course")
        self.assertContains(self.client.post(add, {"name": "程式設計", "semester": "", "color": "#112233"}), "已經有同名的課程")
        self.client.post(add, {"name": "程式設計", "semester": "115-2", "color": "#112233"})
        self.assertEqual(Course.objects.filter(name="程式設計").count(), 2)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Course.objects.create(user=self.user, name="程式設計", semester="115-2")
        archive = reverse("archive_course", args=[self.course.pk])
        self.client.post(archive, {"pause": "on"})
        self.assertEqual(self.build()[0], [])
        page = self.client.get(reverse("dashboard"))
        self.assertEqual(([c.semester for c in page.context["courses"]], page.context["open_rows"]), (["115-2"], []))
        self.assertContains(self.client.get(reverse("task_list"), {"course": self.course.pk}), "已暫停")
        self.assertEqual([c.semester for c in self.client.get(reverse("add_task")).context["form"].fields["course"].queryset], ["115-2"])
        self.client.post(archive)
        self.course.refresh_from_db()
        self.assertIsNone(self.course.archived_at)

    def test_task_list_filters(self):
        late, = self.task(at(12), 30)
        soon, = self.task(at(23, day=3), 30)
        self.task(None, 30)
        Task.objects.filter(pk=soon.task_id).update(title="期末 Report")
        def found(**params):
            return [row["task"].deadline for row in self.client.get(reverse("task_list"), params).context["rows"]]
        self.assertEqual(found(), [at(12), at(23, day=3), None])  # unconfirmed deadlines come last on every database
        self.assertEqual((found(due="late"), found(due="7"), found(due="none"), found(q="report")), ([at(12)], [at(23, day=3)], [None], [at(23, day=3)]))
        self.assertEqual(found(due="bad", status="bad", course="x"), found())
        self.assertContains(self.client.get(reverse("task_list"), {"q": "沒有"}), "沒有符合條件")

    def test_plan_state_of_a_task(self):
        step, = self.task(at(23, day=3), 60)
        def state():
            row = task_rows(self.user, Task.objects.filter(pk=step.task_id))[0]["plan"]
            return row and (row["label"], row["short"])
        self.assertEqual(state(), ("尚未排入", 60))
        self.item(step, at(19), locked=False)
        self.assertEqual(state(), ("部分已排", 30))
        self.item(step, at(19, 30), locked=False)
        self.assertEqual(state(), ("已排入", 0))
        BusyBlock.objects.create(user=self.user, title="社團", start=at(19), end=at(20))
        self.assertEqual(state(), ("需重新排程", 0))
        self.assertContains(self.client.get(reverse("dashboard")), "目前的週曆已經不符合")
        Step.objects.update(status="done")
        self.assertEqual(state()[0], "需重新排程")

    def test_manual_changes_keep_the_earlier_version(self):
        step, = self.task(at(23, day=3), 60)
        item = self.item(step, at(19), locked=False)
        edit = reverse("schedule_item_edit", args=[item.pk])
        self.client.post(edit, {"start_0": "2026-12-08", "start_1": "19:00"})
        self.assertEqual(PlanVersion.objects.count(), 1)  # nothing changed
        self.client.post(edit, {"start_0": "2026-12-08", "start_1": "20:00"})
        self.client.post(reverse("schedule_item_delete", args=[item.pk]))
        self.assertEqual([[i.start for i in plan.items.all()] for plan in PlanVersion.objects.filter(active=False).order_by("pk")], [[at(19)], [at(20)]])
        self.assertEqual((active_plan(self.user).source, active_plan(self.user).items.count()), ("manual", 0))
        self.assertContains(self.client.get(reverse("schedule_versions")), "手動調整")
        old = PlanVersion.objects.filter(active=False).order_by("pk").first()
        self.assertContains(self.client.get(reverse("schedule_version", args=[old.pk])), "19:00–19:30")

    def test_old_preview_has_to_be_checked_again(self):
        self.task(at(23, day=3), 60)
        self.client.get(reverse("schedule_preview"))
        session = self.client.session
        session["schedule_preview"] = {**session["schedule_preview"], "at": (timezone.now() - timedelta(minutes=31)).isoformat()}
        session.save()
        self.assertContains(self.client.post(reverse("schedule_accept"), follow=True), "超過 30 分鐘")
        self.assertEqual(PlanVersion.objects.count(), 1)

    def test_calendar_shows_deadlines_and_free_time(self):
        step, = self.task(at(23, day=3), 60)
        events = calendar_events(self.user, [])
        self.assertEqual([(e["title"], e["start"]) for e in events if e.get("allDay")], [("截止 23:00｜作業", "2026-12-11")])
        self.assertEqual(sum(e.get("display") == "background" for e in events), 6)

    def test_other_users_cannot_change_or_read(self):
        step, = self.task(at(23, day=3), 60)
        rule = RecurringBusyBlock.objects.create(user=self.user, title="x", weekday=1, start=time(9), end=time(10))
        change = RecurringBusyException.objects.create(rule=rule, date=at(0).date())
        extra = ExtraAvailability.objects.create(user=self.user, start=at(8), end=at(9))
        self.client.force_login(get_user_model().objects.create(username="b"))
        posts = [("pause_task", [step.task_id]), ("restore_task", [step.task_id]), ("delete_task", [step.task_id]), ("pause_step", [step.task_id, step.pk]), ("restore_step", [step.task_id, step.pk]),
                 ("delete_step", [step.task_id, step.pk]), ("archive_course", [self.course.pk]), ("add_recurring_exception", [rule.pk]), ("delete_recurring_exception", [change.pk]), ("delete_extra_time", [extra.pk])]
        for name, args in posts:
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 404, name)
        self.assertEqual(self.client.get(reverse("schedule_version", args=[self.plan.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("task_list"), {"course": self.course.pk}).context["rows"], [])


del Rules
