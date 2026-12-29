"""Changes that make the work fit, and the weekly review. The local model is always replaced here."""
from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from . import test_plan_rules
from .advice import recommend, supported, write_review
from .local_ai import DraftError
from .models import BusyBlock, DailyOverride, ExtraAvailability, ScheduleItem, Step, StudyLog, Task
from .options import find_options, shortage
from .review import review_facts, week_review
from .scheduling import build_preview
from .test_daily_use import at

ASK = "planner.advice.ask_model"


class OptionCase(TestCase):
    """The same student as in the scheduling rules: two hours every evening except Monday."""
    setUp, task, item = test_plan_rules.PlanRuleTests.setUp, test_plan_rules.PlanRuleTests.task, test_plan_rules.PlanRuleTests.item

    def options(self):
        found = find_options(self.user)
        return found, {option["kind"]: option for option in found["options"]}

    def apply(self, kind):
        page = self.client.get(reverse("plan_options"))
        token = next(option["token"] for option in page.context["options"] if option["kind"] == kind)
        return token, self.client.post(reverse("plan_options"), {"token": token}, follow=True)

    def missing(self):
        return shortage(build_preview(self.user)[1])


class OptionTests(OptionCase):
    def test_nothing_to_suggest_when_everything_fits(self):
        self.task(at(23, day=2), 60)
        self.assertEqual(self.options()[0], {"short": 0, "rows": [], "options": []})
        self.assertNotContains(self.client.get(reverse("schedule_preview")), reverse("plan_options"))

    def test_trying_changes_stores_nothing(self):
        steps = self.task(at(23, day=1), 180, 120)
        before = list(Step.objects.values()), list(Task.objects.values())
        found, options = self.options()
        self.assertEqual(found["short"], self.missing())
        self.assertIn("extra", options)
        self.assertEqual((list(Step.objects.values()), list(Task.objects.values()), ExtraAvailability.objects.count()), (*before, 0))

    def test_extra_time_is_free_and_really_solves_it(self):
        self.task(at(23, day=3), 480, 120)
        BusyBlock.objects.create(user=self.user, title="打工", start=at(21), end=at(23))
        short = self.missing()
        self.assertGreater(short, 0)
        _, options = self.options()
        self.assertEqual(options["extra"]["left"], 0)
        _, page = self.apply("extra")
        self.assertContains(page, "已增加讀書時間")
        self.assertEqual(self.missing(), 0)
        for extra in ExtraAvailability.objects.all():
            self.assertFalse(extra.start < at(23) and extra.end > at(21))
            self.assertLessEqual(extra.end, at(23, day=3))

    def test_no_extra_time_today_when_the_student_limited_today(self):
        self.task(at(23, day=1), 300)
        DailyOverride.objects.create(user=self.user, date=at(18).date(), available_minutes=30, set_at=at(18))
        _, options = self.options()
        self.assertTrue(all(start[:10] != at(18).date().isoformat() for start, _ in options["extra"]["data"]))

    def test_small_shortage_can_be_cut_but_a_large_one_cannot(self):
        steps = self.task(at(23, day=1), 150, 120)
        _, options = self.options()
        self.assertEqual(options["shorten"]["left"], 0)
        self.apply("shorten")
        self.assertEqual(sum(step.left for step in Step.objects.all()), 240)
        Step.objects.filter(pk=steps[0].pk).update(minutes=600)
        self.assertNotIn("shorten", self.options()[1])

    def test_a_step_that_needs_one_block_can_be_split(self):
        step, = self.task(at(23, day=2), 180)
        Step.objects.filter(pk=step.pk).update(splittable=False)
        self.assertEqual(self.options()[1]["split"]["left"], 0)
        self.apply("split")
        self.assertTrue(Step.objects.get(pk=step.pk).splittable)
        self.assertEqual(self.missing(), 0)

    def test_only_a_less_important_task_that_helps_is_paused(self):
        first = self.task(at(20, day=1), 60)[0].task
        important = self.task(at(23, day=1), 240)[0].task
        Task.objects.filter(pk=important.pk).update(importance=3)
        later = self.task(at(23, day=9), 60)[0].task
        _, options = self.options()
        self.assertEqual((options["pause"]["data"], options["pause"]["left"]), (first.pk, 0))
        Task.objects.filter(pk=first.pk).update(importance=3)
        Task.objects.filter(pk=important.pk).update(importance=2)
        self.assertNotIn("pause", self.options()[1])
        self.assertFalse(Task.objects.get(pk=later.pk).paused)

    def test_deadline_is_only_suggested_and_never_for_an_exam(self):
        task = self.task(at(23, day=1), 300)[0].task
        _, options = self.options()
        self.assertEqual((options["extend"]["left"], options["extend"]["task"]), (0, task.pk))
        page = self.client.get(reverse("plan_options"))
        self.assertContains(page, reverse("edit_task", args=[task.pk]))
        self.assertNotIn("token", options["extend"])
        Task.objects.update(kind="exam")
        self.assertNotIn("extend", self.options()[1])

    def test_late_and_far_work_is_left_alone(self):
        self.task(at(17), 60)
        self.assertEqual(self.options()[0]["short"], 0)

    def test_changed_data_other_users_and_bad_tokens_are_refused(self):
        steps = self.task(at(23, day=1), 150, 120)
        page = self.client.get(reverse("plan_options"))
        token = next(option["token"] for option in page.context["options"] if option["kind"] == "shorten")
        Step.objects.filter(pk=steps[0].pk).update(minutes=140)
        Step.objects.filter(pk=steps[1].pk).update(minutes=130)
        for value in (token, token + "x", ""):
            self.assertContains(self.client.post(reverse("plan_options"), {"token": value}, follow=True), "請重新查看建議")
        self.client.force_login(get_user_model().objects.create(username="b"))
        self.client.post(reverse("plan_options"), {"token": token})
        self.assertEqual([step.minutes for step in Step.objects.all()], [140, 130])

    def test_only_the_time_that_is_needed_is_added(self):
        step, = self.task(at(23, day=3), 180)
        Step.objects.filter(pk=step.pk).update(splittable=False)
        extra = self.options()[1]["extra"]
        self.assertEqual((extra["left"], len(extra["data"])), (0, 1))

    def test_model_only_explains(self):
        self.task(at(23, day=1), 150, 120)
        reply = {"choice": 1, "sentences": ["先採用方法 1。", "這樣可以多出 987 分鐘。"]}
        with patch(ASK, return_value=reply):
            page = self.client.post(reverse("plan_options"))
        self.assertContains(page, "先採用「增加")
        self.assertNotContains(page, "987")
        self.assertContains(page, "AI 建議先考慮：增加", count=1)
        with patch(ASK, side_effect=DraftError("無法連接本地模型")):
            page = self.client.post(reverse("plan_options"))
        self.assertContains(page, "無法連接本地模型")
        self.assertContains(page, "採用並重新預覽")
        for broken in ({}, [], {"choice": 9, "sentences": ["好"]}, {"choice": 1, "sentences": []}, {"choice": "1", "sentences": ["好"]}):
            with patch(ASK, return_value=broken), self.assertRaises(DraftError):
                recommend(find_options(self.user))


class ReviewTests(OptionCase):
    def log(self, step, minutes, moment):
        entry = StudyLog.objects.create(user=self.user, step=step, minutes=minutes)
        StudyLog.objects.filter(pk=entry.pk).update(created_at=moment)

    def facts(self, monday):
        return review_facts(self.user, week_review(self.user, monday), monday)

    def test_facts_come_from_the_records(self):
        step, other = self.task(at(23, day=3), 60, 90)
        monday = at(18).date() - timedelta(days=at(18).weekday())
        self.log(step, 45, at(12))
        self.log(step, 30, at(12, day=-7))
        Step.objects.filter(pk=step.pk).update(status="done")
        lines, attention, ahead = self.facts(monday)
        text = "\n".join(lines)
        for part in ("共讀 45 分鐘，前一週讀了 30 分鐘", "比前一週多 15 分鐘", "已完成的步驟：第1步", "還有 1 小時 30 分沒排入週曆"):
            self.assertIn(part, text)
        self.assertEqual((len(attention), ahead["planned"]), (1, 0))
        ScheduleItem.objects.create(plan=self.plan, step=other, start=at(19, day=1), end=at(20, 30, day=1))
        self.assertEqual(self.facts(monday)[1], [])
        self.assertEqual(self.facts(monday - timedelta(days=7))[1:], ([], None))

    def test_late_and_unplanned_tasks_need_attention(self):
        self.task(at(12), 60)
        Task.objects.create(user=self.user, course=self.course, title="報告", deadline=at(23, day=5))
        Task.objects.create(user=self.user, course=self.course, title="很久以後", deadline=at(23, day=40))
        Task.objects.create(user=self.user, course=self.course, title="暫停中", deadline=at(23, day=5), paused=True)
        messages = [row["message"] for row in self.facts(at(18).date() - timedelta(days=at(18).weekday()))[1]]
        self.assertEqual([message.split("，")[1] for message in messages], ["已經過期", "還沒拆成步驟"])

    def test_page_writes_only_on_request(self):
        address = reverse("schedule_review")
        step, = self.task(at(23, day=3), 60)
        with patch(ASK) as model:
            self.assertNotContains(self.client.get(address), "請 AI 寫這週的回顧")
            self.client.post(address)
            model.assert_not_called()
            self.log(step, 45, at(12))
            self.assertContains(self.client.get(address), "請 AI 寫這週的回顧")
            model.assert_not_called()
            model.return_value = {"review": ["這週讀了 45 分鐘。", "多讀了 999 分鐘。"], "next": ["先排「<作業>」。"]}
            page = self.client.post(address)
        self.assertContains(page, "這週讀了 45 分鐘。")
        self.assertContains(page, "&lt;作業&gt;")
        self.assertNotContains(page, "999")
        with patch(ASK, side_effect=DraftError("無法連接本地模型")):
            page = self.client.post(address)
        self.assertContains(page, "無法連接本地模型")
        self.assertContains(page, "共讀 45 分鐘")


class FactTests(SimpleTestCase):
    def test_numbers_must_stand_in_the_facts(self):
        facts = "共讀 1 小時 30 分，1/3 截止"
        self.assertEqual(supported(["讀了 1 小時 30 分", "讀了 90 分鐘", "1/4 截止", "", 3, "讀了 1 小時 30 分"], facts), ["讀了 1 小時 30 分"])
        self.assertEqual(supported("x", facts), [])

    def test_broken_review_is_refused(self):
        for broken in ([], {}, {"review": ["讀了 5 天"], "next": []}):
            with patch(ASK, return_value=broken), self.assertRaises(DraftError):
                write_review(["共讀 1 小時"])
        with patch(ASK, return_value={"review": ["讀了 1 小時"], "next": None}):
            self.assertEqual(write_review(["共讀 1 小時"])["next"], [])
