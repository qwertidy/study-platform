"""Export of a student's own data, and restoring it into an empty account."""
import copy
import json
from datetime import date, time, timedelta
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from .backup import BackupError, export, restore
from .models import AvailabilityRule, BusyBlock, Course, ExtraAvailability, PlannerPreference, PlanVersion, RecurringBusyBlock, RecurringBusyException, ScheduleItem, Step, StudyLog, Task


class BackupTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.a, self.b = User.objects.create(username="a"), User.objects.create(username="b")
        now = timezone.now()
        course = Course.objects.create(user=self.a, name="程式設計", code="CS1", color="#123456", note="評分")
        task = Task.objects.create(user=self.a, course=course, title="作業一", deadline=now + timedelta(days=3))
        Task.objects.filter(pk=task.pk).update(created_at=now - timedelta(days=30))
        first = Step.objects.create(user=self.a, task=task, title="讀題", minutes=30, status="done", remaining_minutes=0)
        second = Step.objects.create(user=self.a, task=task, title="寫程式", minutes=90, order=2, splittable=False)
        Step.objects.create(user=self.a, task=task, title="舊步驟", archived_at=now)
        second.depends_on.add(first)
        log = StudyLog.objects.create(user=self.a, step=first, minutes=25, note="順利")
        StudyLog.objects.filter(pk=log.pk).update(created_at=now - timedelta(days=2))
        plan = PlanVersion.objects.create(user=self.a, active=True)
        ScheduleItem.objects.create(plan=plan, step=first, start=now - timedelta(days=2), end=now - timedelta(days=2, minutes=-30), log=log)
        ScheduleItem.objects.create(plan=plan, step=second, start=now + timedelta(days=1), end=now + timedelta(days=1, minutes=30), locked=True)
        AvailabilityRule.objects.create(user=self.a, weekday=1, start=time(18), end=time(20))
        AvailabilityRule.objects.create(user=self.a, weekday=1, start=time(9), end=time(10), start_date=date(2027, 1, 4), until=date(2027, 1, 20))
        BusyBlock.objects.create(user=self.a, title="看診", start=now, end=now + timedelta(hours=1))
        ExtraAvailability.objects.create(user=self.a, start=now, end=now + timedelta(hours=2))
        rule = RecurringBusyBlock.objects.create(user=self.a, title="打工", weekday=2, start=time(8), end=time(12))
        RecurringBusyException.objects.create(rule=rule, date=date(2027, 1, 6))
        PlannerPreference.objects.create(user=self.a, daily_minutes=240)
        self.raw = json.loads(json.dumps(export(self.a)))

    def shape(self, value):
        """The export without what may differ: row numbers and the time of the export."""
        order = {}
        def clean(item, key=None, table=""):
            if isinstance(item, dict):
                return {k: clean(v, k, key) for k, v in item.items() if k != "exported_at"}
            if isinstance(item, list):
                return [clean(v, key, table) for v in item]
            if key in ("id", "course", "task", "step", "log", "depends_on") and item is not None:
                name = {"id": table[:-1], "depends_on": "step"}.get(key, key)
                return order.setdefault((name, item), len(order))
            return item
        return clean(value)

    def upload(self, data, user=None):
        self.client.force_login(user or self.b)
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        return self.client.post(reverse("restore_data"), {"file": SimpleUploadedFile("備份.json", raw)}, follow=True)

    def test_everything_comes_back(self):
        self.client.force_login(self.a)
        response = self.client.get(reverse("export_data"))
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertContains(self.upload(response.content), "已還原 1 項課業")
        self.assertEqual(self.shape(json.loads(json.dumps(export(self.b)))), self.shape(self.raw))
        self.assertEqual(Course.objects.filter(user=self.a).count(), 1)
        for page in ("dashboard", "schedule_current", "schedule_preview", "time_settings"):
            self.assertEqual(self.client.get(reverse(page)).status_code, 200)

    def test_file_holds_only_own_data(self):
        Course.objects.create(user=self.b, name="別人的課")
        self.assertNotIn("別人的課", json.dumps(export(self.a), ensure_ascii=False))
        self.assertEqual(export(self.b)["tasks"], [])

    def test_account_with_data_is_left_alone(self):
        self.assertContains(self.upload(self.raw, self.a), "已經有資料")
        self.assertEqual(Course.objects.count(), 1)
        self.upload(self.raw)
        self.assertContains(self.upload(self.raw), "已經有資料")

    def test_wrong_files(self):
        for data in (b"", b"\xff\xfe", b"[]", b"{}", b"[" * 100000, {"format": "study-platform", "version": 99}, {"format": "study-platform", "version": 1}):
            self.assertEqual(self.upload(data).redirect_chain[0][0], reverse("account"))
        self.assertFalse(Course.objects.filter(user=self.b).exists())

    def test_changed_files_restore_nothing(self):
        def changed(path, value):
            data = copy.deepcopy(self.raw)
            target = data
            for part in path[:-1]:
                target = target[part]
            target[path[-1]] = value
            return data
        first, second = self.raw["steps"][0]["id"], self.raw["steps"][1]["id"]
        cases = [
            (("courses", 0, "color"), "red;x:y"), (("courses", 0, "name"), "x" * 500), (("courses", 0, "name"), "a\0b"), (("tasks", 0, "course"), 999999), (("tasks", 0, "deadline"), "明天"),
            (("tasks", 0, "importance"), 9), (("steps", 0, "minutes"), 0), (("steps", 0, "minutes"), -5), (("steps", 0, "minutes"), 10 ** 30), (("steps", 0, "status"), "x"), (("steps", 0, "depends_on"), [second]),
            (("steps", 0, "depends_on"), [first]), (("logs", 0, "step"), None), (("schedule", 0, "end"), "2020-01-01T00:00:00+08:00"), (("availability", 0, "until"), None), (("availability", 0, "weekday"), 8),
            (("recurring", 0, "exceptions", 0, "start"), "08:00"), (("busy",), None), (("preference", "daily_minutes"), 7), (("schedule", 0, "step"), []),
        ]
        for path, value in cases:
            with self.subTest(path=path, value=value), self.assertRaises(BackupError):
                restore(self.b, json.dumps(changed(path, value)).encode())
            self.assertFalse(Course.objects.filter(user=self.b).exists(), path)

    def test_too_many_rows(self):
        self.raw["busy"] = [{}] * 20001
        self.assertContains(self.upload(self.raw), "資料太多")

    def test_account_page(self):
        self.client.force_login(self.b)
        self.assertContains(self.client.get(reverse("account")), "還原備份")
        self.client.force_login(self.a)
        page = self.client.get(reverse("account"))
        self.assertContains(page, "下載備份檔")
        self.assertNotContains(page, 'type="file"')
        self.client.logout()
        self.assertEqual(self.client.get(reverse("export_data")).status_code, 302)
