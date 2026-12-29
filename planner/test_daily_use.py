"""Weekly busy periods, session length, reasons for missing work, courses and estimates."""
from datetime import date, datetime, time, timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from .estimates import estimate_hint, original_estimate, suggest
from .models import AvailabilityRule, Course, DailyOverride, PlannerPreference, PlanVersion, RecurringBusyBlock, ScheduleItem, Step, StudyLog, Task
from .scheduling import build_preview

DAY = datetime(2026, 12, 8)  # Tuesday


def at(hour, minute=0, day=0):
    return timezone.make_aware(DAY + timedelta(days=day, hours=hour, minutes=minute))


class DailyUseTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.a = User.objects.create(username="a")
        self.b = User.objects.create(username="b")
        self.course = Course.objects.create(user=self.a, name="資料結構", color="#112233")
        self.task = self.make_task("期中考", 6)
        for weekday in range(7):
            AvailabilityRule.objects.create(user=self.a, weekday=weekday, start=time(19), end=time(22))
        patcher = patch("django.utils.timezone.now", return_value=at(18))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.a)

    def make_task(self, title, days, **kwargs):
        return Task.objects.create(user=self.a, course=self.course, title=title, deadline=at(23, day=days), **kwargs)

    def make_step(self, title, minutes, task=None, **kwargs):
        return Step.objects.create(user=self.a, task=task or self.task, title=title, minutes=minutes, **kwargs)

    def slots(self):
        return [(s["step"].title, timezone.localtime(s["start"]).strftime("%d %H:%M")) for s in build_preview(self.a)[0]]

    # Weekly busy periods
    def recurring(self, **kwargs):
        return RecurringBusyBlock.objects.create(user=self.a, title="打工", weekday=1, start=time(19), end=time(20), start_date=DAY.date(), **kwargs)

    def test_weekly_busy_period_blocks_every_week_until_its_end(self):
        self.task.deadline = at(23, day=13)
        self.task.save()
        self.make_step("複習", 1440)
        PlannerPreference.objects.create(user=self.a, session_minutes=0)
        rule = self.recurring()
        taken = [when for _, when in self.slots()]
        self.assertNotIn("08 19:00", taken)
        self.assertNotIn("15 19:30", taken)
        self.assertIn("08 20:00", taken)
        self.assertIn("09 19:00", taken)
        rule.until = date(2026, 12, 14)
        rule.save()
        self.assertIn("15 19:30", [when for _, when in self.slots()])

    def test_weekly_busy_form_validates_and_warns_about_overlap(self):
        step = self.make_step("複習", 30)
        plan = PlanVersion.objects.create(user=self.a, active=True)
        ScheduleItem.objects.create(plan=plan, step=step, start=at(19), end=at(19, 30))
        data = {"title": "打工", "weekday": 1, "start": "19:00", "end": "18:00", "start_date": "2026-12-08", "until": "2026-12-01"}
        page = self.client.post(reverse("add_recurring"), data)
        self.assertContains(page, "結束時間必須晚於開始時間")
        self.assertContains(page, "結束日期不能早於開始日期")
        page = self.client.post(reverse("add_recurring"), {**data, "end": "21:00", "until": ""}, follow=True)
        self.assertContains(page, "有 30 分鐘的讀書安排和忙碌行程重疊")
        rule = RecurringBusyBlock.objects.get()
        event = [e for e in self.client.get(reverse("schedule_current")).context["events"] if "daysOfWeek" in e][0]
        self.assertEqual((event["daysOfWeek"], event["startTime"]), ([2], "19:00"))
        self.assertContains(self.client.get(reverse("edit_recurring", args=[rule.pk])), 'value="19:00"')

    def test_moving_study_time_into_weekly_busy_period_is_rejected(self):
        step = self.make_step("複習", 30)
        plan = PlanVersion.objects.create(user=self.a, active=True)
        item = ScheduleItem.objects.create(plan=plan, step=step, start=at(21), end=at(21, 30))
        self.recurring()
        page = self.client.post(reverse("schedule_item_edit", args=[item.pk]), {"start_0": "2026-12-08", "start_1": "19:30"})
        self.assertContains(page, "已有忙碌行程")

    # Session length
    def test_session_limit_switches_step_then_rests(self):
        self.make_step("觀念", 120)
        self.assertEqual([when for _, when in self.slots()], ["08 19:00", "08 19:30", "08 20:00", "08 21:00"])
        self.make_step("習題", 60)
        self.assertEqual([title for title, _ in self.slots()], ["觀念"] * 3 + ["習題"] * 2 + ["觀念"])

    def test_session_limit_yields_when_time_is_short(self):
        self.task.deadline = at(22)
        self.task.save()
        self.make_step("觀念", 180)
        slots, missing = build_preview(self.a)
        self.assertEqual((len(slots), missing), (6, []))
        self.assertContains(self.client.get(reverse("schedule_preview")), "超過你設定的連續讀書長度")

    # Reasons
    def reason(self):
        return build_preview(self.a)[1][0]

    def test_shortage_is_proved_with_numbers(self):
        self.task.deadline = at(23)
        self.task.save()
        self.make_step("觀念", 480)
        row = self.reason()
        self.assertEqual((row["reason"], row["free"], row["needed"], row["short"]), ("空檔不足", 180, 480, 300))
        self.client.get(reverse("schedule_preview"))
        self.assertContains(self.client.get(reverse("schedule_preview")), "至少缺 5 小時")

    def test_shortage_counts_todays_limit(self):
        self.task.deadline = at(23)
        self.task.save()
        self.make_step("觀念", 120)
        DailyOverride.objects.create(user=self.a, date=DAY.date(), available_minutes=60, set_at=at(18))
        self.assertEqual(self.reason()["short"], 60)

    def test_other_reasons(self):
        step = self.make_step("觀念", 60)
        self.task.deadline = at(12)
        self.task.save()
        self.assertEqual(self.reason()["reason"], "期限已過")
        self.task.deadline = at(23, day=30)
        self.task.save()
        step.minutes = 1440 * 2
        step.save()
        self.assertEqual(self.reason()["reason"], "超出 14 天")

    # Calendar blocks
    def test_adjacent_slots_show_and_move_as_one_block(self):
        step = self.make_step("觀念", 60)
        plan = PlanVersion.objects.create(user=self.a, active=True)
        items = [ScheduleItem.objects.create(plan=plan, step=step, start=at(19, m), end=at(19, m) + timedelta(minutes=30)) for m in (0, 30)]
        events = self.client.get(reverse("schedule_current")).context["events"]
        self.assertEqual([(e["start"][11:16], e["end"][11:16]) for e in events if "end" in e], [("19:00", "20:00")])
        url = reverse("schedule_item_edit", args=[items[1].pk])
        self.assertEqual(self.client.post(url, {"start_0": "2026-12-08", "start_1": "19:30", "locked": "on"}).status_code, 302)
        self.assertEqual([(timezone.localtime(i.start).strftime("%H:%M"), i.locked) for i in plan.items.all()], [("19:30", True), ("20:00", True)])
        plan.items.update(locked=False)
        self.client.post(url + "?single=1", {"start_0": "2026-12-08", "start_1": "21:00"})
        self.assertEqual([timezone.localtime(i.start).strftime("%H:%M") for i in plan.items.all()], ["19:30", "21:00"])

    def test_remove_one_slot_or_whole_block(self):
        step = self.make_step("觀念", 90)
        plan = PlanVersion.objects.create(user=self.a, active=True)
        items = [ScheduleItem.objects.create(plan=plan, step=step, start=at(19) + timedelta(minutes=m), end=at(19) + timedelta(minutes=m + 30)) for m in (0, 30, 60)]
        self.client.post(reverse("schedule_item_delete", args=[items[2].pk]), {"single": "1"})
        self.assertEqual(plan.items.count(), 2)
        self.client.post(reverse("schedule_item_delete", args=[items[0].pk]))
        self.assertEqual(plan.items.count(), 0)

    # Courses
    def test_course_can_be_edited_and_deleted_by_owner_only(self):
        Course.objects.create(user=self.a, name="英文")
        url = reverse("course_detail", args=[self.course.pk])
        page = self.client.post(url, {"name": "英文", "color": "#112233"})
        self.assertContains(page, "同名的課程")
        self.assertContains(page, "<h1>資料結構</h1>")
        self.client.post(url, {"name": "資料結構（二）", "color": "#445566"})
        self.course.refresh_from_db()
        self.assertEqual((self.course.name, self.course.color), ("資料結構（二）", "#445566"))
        rule = self.recurring()
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(url).status_code, 404)
        for name, pk in (("delete_course", self.course.pk), ("delete_recurring", rule.pk)):
            self.assertEqual(self.client.post(reverse(name, args=[pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("edit_recurring", args=[rule.pk])).status_code, 404)
        self.client.force_login(self.a)
        self.client.post(reverse("delete_course", args=[self.course.pk]))
        self.assertFalse(Task.objects.exists())

    # Estimates
    def finish(self, count, estimate, actual, **kwargs):
        for index in range(count):
            step = self.make_step(f"done{index}", estimate, status="done", **kwargs)
            StudyLog.objects.create(user=self.a, step=step, minutes=actual)

    def test_estimate_hint_needs_enough_own_records(self):
        self.finish(4, 60, 84)
        self.assertIsNone(estimate_hint(self.a, "assignment"))
        self.finish(1, 60, 600)  # one outlier must not dominate
        self.assertEqual(estimate_hint(self.a, "assignment"), {"ratio": 1.4, "count": 5})
        self.assertIsNone(estimate_hint(self.b, "assignment"))
        self.assertIsNone(estimate_hint(self.a, "exam"))

    def test_estimate_ratio_is_limited_and_uses_original_estimate(self):
        self.finish(5, 85, 84, original_minutes=60)
        self.assertEqual(estimate_hint(self.a, "assignment")["ratio"], 1.4)
        StudyLog.objects.update(minutes=600)
        self.assertEqual(estimate_hint(self.a, "assignment")["ratio"], 2)

    def test_applied_suggestion_keeps_original_estimate(self):
        self.finish(5, 60, 84)
        self.assertEqual(suggest(60, 1.4), 85)
        self.assertIsNone(original_estimate(90, 60, {"ratio": 1.4}))
        url = reverse("add_step", args=[self.task.pk])
        self.assertContains(self.client.get(url), "1.4 倍")
        data = {"title": "寫程式", "minutes": 85, "raw_minutes": 60, "order": 1, "status": "todo"}
        self.client.post(url, data)
        step = Step.objects.get(title="寫程式")
        self.assertEqual((step.minutes, step.original_minutes), (85, 60))
        edit = reverse("edit_step", args=[self.task.pk, step.pk])
        self.client.post(edit, {**data, "raw_minutes": "", "title": "寫程式二"})
        step.refresh_from_db()
        self.assertEqual(step.original_minutes, 60)
        self.client.post(edit, {**data, "raw_minutes": "", "minutes": 100})
        step.refresh_from_db()
        self.assertIsNone(step.original_minutes)
