"""Deadline alerts, browser announcements and the readiness check before a demo."""
import io
from contextlib import redirect_stdout
from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from tools import check_demo
from .models import Course, PlanVersion, ScheduleItem, Step, StudyLog, Task
from .overview import task_rows
from .reminders import deadline_alerts, due_now


class Base(TestCase):
    def setUp(self):
        User = get_user_model()
        self.a, self.b = User.objects.create(username="a"), User.objects.create(username="b")
        self.course = Course.objects.create(user=self.a, name="程式設計")
        self.now = timezone.now()
        self.client.force_login(self.a)

    def task(self, title, hours, **values):
        return Task.objects.create(user=self.a, course=self.course, title=title, deadline=self.now + timedelta(hours=hours), **values)

    def step(self, task, **values):
        return Step.objects.create(user=self.a, task=task, title="讀題", minutes=30, **values)

    def block(self, step, minutes, **values):
        plan = PlanVersion.objects.get_or_create(user=self.a, active=True)[0]
        start = self.now + timedelta(minutes=minutes)
        return ScheduleItem.objects.create(plan=plan, step=step, start=start, end=start + timedelta(minutes=30), **values)


class AlertTests(Base):
    def alerts(self):
        rows = task_rows(self.a, Task.objects.current().filter(user=self.a).prefetch_related("steps"))
        return [(row["task"].title, row["alert"], row["short"]) for row in deadline_alerts(rows)]

    def test_only_close_and_unplanned_work_is_listed(self):
        self.step(self.task("沒排", 48))
        self.task("沒拆", 24)
        self.task("過期", -1)
        self.step(self.task("都做完", 72), status="done")
        self.step(self.task("很久以後", 24 * 8))
        self.step(self.task("暫停", 10, paused=True))
        self.task("完成", 10, completed=True)
        Task.objects.create(user=self.a, course=self.course, title="沒期限")
        self.assertEqual(self.alerts(), [("過期", "late", 0), ("沒拆", "steps", 0), ("沒排", "short", 30), ("都做完", "finish", 0)])

    def test_planned_work_is_not_listed(self):
        from .models import AvailabilityRule
        from datetime import time
        for weekday in range(7):
            AvailabilityRule.objects.create(user=self.a, weekday=weekday, start=time(0), end=time(23, 59))
        step = self.step(self.task("排好了", 72))
        tomorrow = timezone.localtime(self.now).replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=1)
        ScheduleItem.objects.create(plan=PlanVersion.objects.create(user=self.a, active=True), step=step, start=tomorrow, end=tomorrow + timedelta(minutes=30))
        self.assertEqual(self.alerts(), [])
        self.assertNotContains(self.client.get(reverse("dashboard")), "期限快到了")


class AnnouncementTests(Base):
    def titles(self, minutes=0):
        return [item["title"].split(" ", 1)[-1] if item["id"].startswith("study") else item["title"] for item in due_now(self.a, self.now + timedelta(minutes=minutes))]

    def test_study_block_is_announced_once_near_its_start(self):
        step = self.step(self.task("作業", 24 * 9))
        self.block(step, 30), self.block(step, 60)
        self.assertEqual([len(self.titles(m)) for m in (19, 20, 30, 39, 40, 55, 60)], [0, 1, 1, 1, 0, 0, 0])
        ids = {item["id"] for m in (20, 39) for item in due_now(self.a, self.now + timedelta(minutes=m))}
        self.assertEqual(len(ids), 1)

    def test_deadline_has_two_stages(self):
        self.task("作業", 30)
        stages = [due_now(self.a, self.now + timedelta(hours=h)) for h in (5, 7, 26, 28, 31)]
        self.assertEqual([[item["title"] for item in stage] for stage in stages], [[], ["24 小時內截止：作業"], ["24 小時內截止：作業"], ["3 小時內截止：作業"], []])
        self.assertNotEqual(stages[2][0]["id"], stages[3][0]["id"])

    def test_finished_paused_and_recorded_work_is_silent(self):
        for values in ({"completed": True}, {"paused": True}, {"archived_at": self.now}):
            self.block(self.step(self.task("x", 2, **values)), 5)
        later = self.task("y", 24 * 9)
        self.block(self.step(later, status="done"), 5)
        recorded = self.step(later)
        self.block(recorded, 5, log=StudyLog.objects.create(user=self.a, step=recorded, minutes=30))
        self.assertEqual(due_now(self.a, self.now), [])

    def test_only_own_items_and_only_when_signed_in(self):
        self.task("作業", 2)
        url = reverse("reminders")
        response = self.client.get(url)
        self.assertEqual(len(response.json()["items"]), 1)
        self.assertIn("no-store", response["Cache-Control"])
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(url).json()["items"], [])
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertNotContains(self.client.get(reverse("login")), "reminders.js")


class ReadinessTests(SimpleTestCase):
    def output(self, checks):
        text = io.StringIO()
        with patch.object(check_demo, "CHECKS", checks), redirect_stdout(text):
            failed = check_demo.run()
        return failed, text.getvalue()

    def test_a_broken_check_does_not_hide_the_others(self):
        def broken():
            raise ValueError
        failed, text = self.output([("甲", broken), ("乙", lambda: (check_demo.FAIL, "關閉")), ("丙", lambda: (check_demo.OK, "好"))])
        self.assertEqual(failed, 1)
        for part in ("甲：無法檢查", "[未就緒] 乙：關閉", "[正常] 丙：好", "有 1 項需要先處理"):
            self.assertIn(part, text)

    def test_database_says_what_to_do(self):
        postgres = {"default": {"ENGINE": "django.db.backends.postgresql"}}
        for answers, docker, state in ((True, True, check_demo.OK), (False, True, check_demo.WARN), (False, False, check_demo.FAIL)):
            with patch("config.settings.DATABASES", postgres), patch.object(check_demo, "database_answers", return_value=answers), patch.object(check_demo, "docker_answers", return_value=docker):
                self.assertEqual(check_demo.database()[0], state)

    def test_missing_model_is_named(self):
        with patch.dict("os.environ", OLLAMA_MODEL="one:1", EMBED_MODEL="two"):
            with patch.object(check_demo, "installed_models", return_value=["one:1", "two:latest"]):
                self.assertEqual(check_demo.local_ai()[0], check_demo.OK)
            with patch.object(check_demo, "installed_models", return_value=["two:latest"]):
                self.assertIn("one:1", check_demo.local_ai()[1])

    def test_site_that_cannot_be_reached_from_outside(self):
        with patch.object(check_demo.demo, "listening", return_value=True), patch.object(check_demo.demo, "reachable", return_value=False):
            self.assertEqual(check_demo.site()[0], check_demo.FAIL)
        with patch.object(check_demo.demo, "listening", return_value=False):
            self.assertEqual(check_demo.site()[0], check_demo.WARN)
