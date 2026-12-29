"""Weekly review, missed time, step order, study time for several days, account, and draft safeguards."""
from datetime import date, datetime, time, timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from .local_ai import DraftError
from .models import AIDraftLog, AvailabilityRule, BusyBlock, Course, DailyOverride, PlanVersion, RecurringBusyBlock, ScheduleItem, Step, StudyLog, Task
from .review import free_minutes, next_week, week_review
from .scheduling import active_plan


def moment(day, hour, minute=0):
    return timezone.make_aware(datetime(2030, 1, day, hour, minute))  # 7 January 2030 is a Monday


class Base(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("a", password="plan-weekly-42")
        self.course = Course.objects.create(user=self.user, name="資料結構")
        self.task = Task.objects.create(user=self.user, course=self.course, title="期中考", deadline=timezone.now() + timedelta(days=9))
        self.steps = [Step.objects.create(user=self.user, task=self.task, title=title, order=1, minutes=60) for title in ("甲", "乙", "丙")]
        self.client.force_login(self.user)

    def plan(self, *slots):
        plan = PlanVersion.objects.create(user=self.user, active=True)
        return plan, [ScheduleItem.objects.create(plan=plan, step=step, start=start, end=start + timedelta(minutes=30)) for step, start in slots]


class ReviewTests(Base):
    def log(self, minutes, at, step=0, item=None):
        log = StudyLog.objects.create(user=self.user, step=self.steps[step], minutes=minutes)
        StudyLog.objects.filter(pk=log.pk).update(created_at=at)
        if item:
            ScheduleItem.objects.filter(pk=item.pk).update(log=log)

    def test_time_counts_on_the_day_it_was_studied(self):
        _, items = self.plan((self.steps[0], moment(13, 20)))
        self.log(40, moment(14, 9), item=items[0])  # studied on Sunday, recorded on Monday
        self.log(20, moment(7, 0, 5), step=1)
        self.log(90, moment(6, 23, 55))
        review = week_review(self.user, date(2030, 1, 7))
        self.assertEqual((review["total"], review["previous"]), (60, 90))
        self.assertEqual([day["minutes"] for day in review["days"]], [20, 0, 0, 0, 0, 0, 40])
        self.assertEqual([(row["course"], row["minutes"], row["percent"]) for row in review["courses"]], [(self.course, 60, 100)])
        self.assertEqual(week_review(self.user, date(2030, 1, 14))["total"], 0)
        other = get_user_model().objects.create(username="b")
        self.assertEqual(week_review(other, date(2030, 1, 7))["total"], 0)

    def test_page_handles_any_week(self):
        self.log(45, timezone.now())
        page = self.client.get(reverse("schedule_review"))
        self.assertContains(page, "共讀 45 分鐘")
        self.assertIsNone(page.context["next_week"])
        for value in ("x", "0001-01-01", "9999-12-31", "2020-02-30"):
            self.assertEqual(self.client.get(reverse("schedule_review"), {"week": value}).status_code, 200)
        self.assertContains(self.client.get(reverse("schedule_review"), {"week": "2020-01-01"}), "這一週沒有進度紀錄")

    def test_capacity_leaves_out_busy_time_once(self):
        AvailabilityRule.objects.create(user=self.user, weekday=0, start=time(18), end=time(22))
        RecurringBusyBlock.objects.create(user=self.user, title="社團", weekday=0, start=time(17), end=time(19), start_date=date(2030, 1, 1))
        BusyBlock.objects.create(user=self.user, title="聚餐", start=moment(7, 18, 30), end=moment(7, 20))
        self.assertEqual(free_minutes(self.user, moment(7, 0), moment(8, 0)), 120)
        self.assertEqual(free_minutes(self.user, moment(7, 21), moment(8, 0)), 60)
        self.plan((self.steps[0], moment(7, 20)), (self.steps[1], moment(7, 20, 30)), (self.steps[2], moment(20, 20)))
        Step.objects.filter(pk=self.steps[1].pk).update(status="done")
        self.assertEqual(next_week(self.user, moment(7, 12)), {"free": 120, "planned": 30})
        DailyOverride.objects.create(user=self.user, date=date(2030, 1, 7), available_minutes=30, set_at=moment(7, 11))
        self.assertEqual(next_week(self.user, moment(7, 12))["free"], 30)


class MissedTimeTests(Base):
    def setUp(self):
        super().setUp()
        past = timezone.now().replace(minute=0, second=0, microsecond=0) - timedelta(days=1)
        self.old, self.items = self.plan((self.steps[0], past), (self.steps[0], past + timedelta(minutes=30)), (self.steps[1], past + timedelta(hours=3)), (self.steps[2], past + timedelta(days=3)))

    def test_one_sitting_is_removed_and_the_earlier_version_is_kept(self):
        page = self.client.post(reverse("skip_missed"), {"item": self.items[0].pk}, follow=True)
        self.assertContains(page, "已將 1 段時間標記為沒讀")
        self.assertEqual(set(active_plan(self.user).items.values_list("step__title", flat=True)), {"乙", "丙"})
        self.assertEqual(PlanVersion.objects.get(active=False).items.count(), 4)
        self.assertEqual(Step.objects.get(pk=self.steps[0].pk).left, 60)
        self.assertContains(self.client.post(reverse("skip_missed"), {"item": self.items[0].pk}, follow=True), "已經處理過")
        self.assertEqual(PlanVersion.objects.count(), 2)

    def test_all_keeps_recorded_and_future_time(self):
        log = StudyLog.objects.create(user=self.user, step=self.steps[1], minutes=30)
        ScheduleItem.objects.filter(pk=self.items[2].pk).update(log=log)
        self.client.post(reverse("skip_missed"), {"item": "all"})
        self.assertEqual(set(active_plan(self.user).items.values_list("step__title", flat=True)), {"乙", "丙"})

    def test_future_time_and_other_users_are_refused(self):
        self.client.post(reverse("skip_missed"), {"item": self.items[3].pk})
        self.client.force_login(get_user_model().objects.create(username="b"))
        self.client.post(reverse("skip_missed"), {"item": "all"})
        self.assertEqual(ScheduleItem.objects.count(), 4)


class StepTests(Base):
    def titles(self):
        return "".join(self.task.steps.values_list("title", flat=True))

    def test_steps_move_even_when_their_numbers_are_equal(self):
        move = lambda index, direction: self.client.post(reverse("move_step", args=[self.task.pk, self.steps[index].pk]), {"direction": direction})
        move(2, "up")
        self.assertEqual(self.titles(), "甲丙乙")
        move(0, "down")
        self.assertEqual(self.titles(), "丙甲乙")
        move(2, "up")
        self.assertEqual(self.titles(), "丙甲乙")
        self.assertEqual(list(self.task.steps.values_list("order", flat=True)), [1, 2, 3])
        self.client.force_login(get_user_model().objects.create(username="b"))
        self.assertEqual(move(1, "up").status_code, 404)

    def test_finishing_the_task_is_offered_but_never_automatic(self):
        page, complete = reverse("task_detail", args=[self.task.pk]), reverse("complete_task", args=[self.task.pk])
        self.assertContains(self.client.post(complete, follow=True), "還有步驟沒完成")
        self.task.steps.update(status="done")
        self.assertContains(self.client.get(page), "標記課業完成")
        self.task.refresh_from_db()
        self.assertFalse(self.task.completed)
        self.client.post(complete)
        self.task.refresh_from_db()
        self.assertTrue(self.task.completed)
        self.assertNotContains(self.client.get(page), "標記課業完成")


class AvailabilityTests(Base):
    def rules(self):
        return [(r.weekday, r.start.hour, r.end.hour) for r in AvailabilityRule.objects.filter(user=self.user)]

    def test_several_days_at_once_join_what_they_overlap(self):
        AvailabilityRule.objects.create(user=self.user, weekday=1, start=time(17), end=time(19))
        AvailabilityRule.objects.create(user=self.user, weekday=1, start=time(8), end=time(9))
        AvailabilityRule.objects.create(user=get_user_model().objects.create(username="b"), weekday=1, start=time(17), end=time(23))
        page = self.client.post(reverse("add_availability"), {"weekdays": [0, 1, 4], "start": "18:00", "end": "21:00"}, follow=True)
        self.assertContains(page, "1 個時段合併")
        self.assertEqual(self.rules(), [(0, 18, 21), (1, 8, 9), (1, 17, 21), (4, 18, 21)])
        self.assertContains(self.client.post(reverse("add_availability"), {"start": "18:00", "end": "21:00"}), "請至少選一天")

    def test_editing_a_day_does_not_join_with_itself(self):
        rule = AvailabilityRule.objects.create(user=self.user, weekday=1, start=time(17), end=time(22))
        self.client.post(reverse("edit_availability", args=[rule.pk]), {"weekday": 1, "start": "18:00", "end": "20:00"})
        self.assertEqual(self.rules(), [(1, 18, 20)])


class AccountTests(Base):
    url = "/account/"

    def test_change_password_and_stay_signed_in(self):
        weak = self.client.post(self.url, {"action": "password", "old_password": "plan-weekly-42", "new_password1": "1234", "new_password2": "1234"})
        self.assertEqual(weak.status_code, 200)
        self.assertRedirects(self.client.post(self.url, {"action": "password", "old_password": "plan-weekly-42", "new_password1": "river-stone-88", "new_password2": "river-stone-88"}), self.url)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("river-stone-88"))

    def test_delete_needs_the_password_and_removes_only_own_data(self):
        other = Course.objects.create(user=get_user_model().objects.create(username="b"), name="英文")
        self.assertContains(self.client.post(self.url, {"action": "delete", "password": "x"}), "密碼不正確")
        self.assertContains(self.client.post(self.url, {"action": "delete", "password": "plan-weekly-42"}, follow=True), "都已刪除")
        self.assertEqual((list(Course.objects.all()), Step.everything.count(), list(get_user_model().objects.values_list("username", flat=True))), ([other], 0, ["b"]))

    @override_settings(PUBLIC_DEMO=True)
    def test_shared_demo_account_is_protected(self):
        demo = get_user_model().objects.create_user("demo", password="plan-weekly-42")
        self.client.force_login(demo)
        self.assertNotContains(self.client.get(self.url), "永久刪除帳號")
        self.client.post(self.url, {"action": "delete", "password": "plan-weekly-42"})
        self.client.post(self.url, {"action": "password", "old_password": "plan-weekly-42", "new_password1": "river-stone-88", "new_password2": "river-stone-88"})
        demo.refresh_from_db()
        self.assertTrue(demo.check_password("plan-weekly-42"))


class DraftSafeguardTests(Base):
    draft = [{"title": "讀第一章", "detail": "", "result_check": "", "minutes": 60, "depends_on": 0}]

    def generate(self, *results):
        self.url = reverse("ai_step_draft", args=[self.task.pk])
        with patch("planner.views.generate_step_draft", side_effect=results) as model:
            page = self.client.post(self.url, {"action": "generate"}, follow=True)
        return page, model.call_count

    def test_malformed_answer_is_tried_once_more_and_both_are_recorded(self):
        _, calls = self.generate(DraftError("格式錯誤"), self.draft)
        self.assertEqual((calls, sorted(AIDraftLog.objects.values_list("outcome", flat=True))), (2, ["format", "ok"]))
        page, calls = self.generate(DraftError("格式錯誤"), DraftError("仍然錯誤"), self.draft)
        self.assertEqual(calls, 2)
        self.assertContains(page, "仍然錯誤")
        self.assertEqual(self.generate(DraftError("沒有連線", "connection"), self.draft)[1], 1)

    def test_draft_from_before_an_edit_needs_confirming(self):
        self.generate(self.draft)
        self.assertNotContains(self.client.get(self.url), "產生這份草案後")
        Task.objects.filter(pk=self.task.pk).update(instructions="範圍改為第三章")
        save = {"action": "save", "mode": "append", "draft-TOTAL_FORMS": 1, "draft-INITIAL_FORMS": 1, "draft-0-title": "讀第一章", "draft-0-minutes": 60}
        page = self.client.post(self.url, save)
        self.assertContains(page, "產生這份草案後")
        self.assertEqual(self.task.steps.count(), 3)
        self.client.post(self.url, {**save, "seen": page.context["current"]})
        self.assertEqual(self.task.steps.count(), 4)
