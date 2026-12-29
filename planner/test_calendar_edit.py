"""Dragging a block, restoring an earlier version, and timetables read from pictures."""
import io
from datetime import time, timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from .models import AvailabilityRule, BusyBlock, Course, PlanVersion, RecurringBusyBlock, ScheduleItem, Step, StudyLog, Task
from .notices import OcrError
from .timetable import TimetableError
from .timetable_image import read_positions, to_entries


class CalendarTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.a, self.b = User.objects.create(username="a"), User.objects.create(username="b")
        self.course = Course.objects.create(user=self.a, name="程式設計")
        self.day = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=2)
        self.task = Task.objects.create(user=self.a, course=self.course, title="作業", deadline=self.day + timedelta(days=5))
        self.first = Step.objects.create(user=self.a, task=self.task, title="讀題", minutes=60, order=1)
        self.second = Step.objects.create(user=self.a, task=self.task, title="寫程式", minutes=30, order=2)
        self.second.depends_on.add(self.first)
        for weekday in range(7):
            AvailabilityRule.objects.create(user=self.a, weekday=weekday, start=time(8), end=time(22))
        self.plan = self.make_plan((self.first, 10), (self.first, 10.5), (self.second, 14))
        self.client.force_login(self.a)

    def at(self, hour):
        return self.day + timedelta(hours=hour)

    def make_plan(self, *slots, active=True):
        plan = PlanVersion.objects.create(user=self.a, active=active)
        for step, hour in slots:
            ScheduleItem.objects.create(plan=plan, step=step, start=self.at(hour), end=self.at(hour + 0.5))
        return plan

    def hours(self, plan=None):
        plan = plan or PlanVersion.objects.get(user=self.a, active=True)
        return [(item.step.title, (item.start - self.day).total_seconds() / 3600) for item in plan.items.order_by("start")]

    def drag(self, item, start):
        return self.client.post(reverse("drag_item", args=[item.pk]), {"start": timezone.localtime(start).strftime("%Y-%m-%dT%H:%M") if start else ""})

    def test_drag_moves_the_whole_block_and_keeps_history(self):
        item = self.plan.items.first()
        self.assertEqual(self.drag(item, self.at(12)).status_code, 200)
        self.assertEqual(self.hours(), [("讀題", 12), ("讀題", 12.5), ("寫程式", 14)])
        old = PlanVersion.objects.get(active=False)
        self.assertEqual(self.hours(old), [("讀題", 10), ("讀題", 10.5), ("寫程式", 14)])

    def test_drag_follows_every_rule(self):
        BusyBlock.objects.create(user=self.a, title="社團", start=self.at(16), end=self.at(17))
        item, before = self.plan.items.first(), self.hours()
        for hour, words in ((-60, "過去"), (22, "可用時間"), (23.5, "同一天"), (14, "重疊"), (16, "忙碌"), (15, "後續步驟"), (24 * 6, "期限")):
            answer = self.drag(item, self.at(hour))
            self.assertEqual(answer.status_code, 409)
            self.assertIn(words, answer.json()["error"])
        self.assertEqual(self.drag(item, None).status_code, 400)
        self.plan.items.update(locked=True)
        self.assertEqual(self.drag(item, self.at(12)).status_code, 409)
        self.plan.items.update(locked=False, log=StudyLog.objects.create(user=self.a, step=self.first, minutes=30))
        self.assertEqual(self.drag(item, self.at(12)).status_code, 409)
        self.assertEqual(self.hours(), before)
        self.assertEqual(PlanVersion.objects.count(), 1)
        self.client.force_login(self.b)
        self.assertEqual(self.drag(item, self.at(12)).status_code, 404)

    def test_only_movable_blocks_can_be_dragged(self):
        ScheduleItem.objects.filter(step=self.second).update(locked=True)
        events = [event for event in self.client.get(reverse("schedule_current")).context["events"] if "｜" in event.get("title", "") and not event.get("allDay")]
        self.assertEqual([bool(event.get("move")) for event in events], [True, False])

    def test_restore_brings_back_an_earlier_version(self):
        old = self.make_plan((self.first, 9), (self.first, 9.5), (self.second, 11), active=False)
        page = self.client.get(reverse("schedule_version", args=[old.pk]))
        self.assertContains(page, "恢復可用的時段")
        self.client.post(reverse("restore_version", args=[old.pk]))
        self.assertEqual(self.hours(), [("讀題", 9), ("讀題", 9.5), ("寫程式", 11)])
        self.assertEqual(PlanVersion.objects.filter(active=True).count(), 1)
        self.assertTrue(PlanVersion.objects.filter(pk=self.plan.pk, active=False).exists())

    def test_restore_leaves_out_what_no_longer_fits(self):
        old = self.make_plan((self.first, 9), (self.first, 9.5), (self.second, 11), active=False)
        BusyBlock.objects.create(user=self.a, title="看診", start=self.at(9), end=self.at(9.5))
        page = self.client.get(reverse("schedule_version", args=[old.pk]))
        self.assertEqual([(d["slot"]["step"].title, d["message"][:4]) for d in page.context["dropped"]], [("讀題", "和忙碌行"), ("寫程式", "前置步驟")])
        self.client.post(reverse("restore_version", args=[old.pk]))
        self.assertEqual(self.hours(), [("讀題", 9.5)])

    def test_restore_keeps_records_and_drops_finished_work(self):
        log = StudyLog.objects.create(user=self.a, step=self.first, minutes=60)
        past = ScheduleItem.objects.create(plan=self.plan, step=self.first, start=self.at(-60), end=self.at(-59.5), log=log)
        Step.objects.filter(pk=self.first.pk).update(status="done", remaining_minutes=0)
        old = self.make_plan((self.first, 9), (self.second, 11), (self.second, 12), active=False)
        self.client.post(reverse("restore_version", args=[old.pk]))
        self.assertEqual(self.hours(), [("讀題", -60), ("寫程式", 11)])
        self.assertEqual(PlanVersion.objects.get(active=True).items.first().log, past.log)

    def test_restore_refuses_empty_foreign_and_active_versions(self):
        gone = self.make_plan((self.first, -60), active=False)
        self.assertContains(self.client.post(reverse("restore_version", args=[gone.pk]), follow=True), "沒有可以恢復的時段")
        self.assertTrue(PlanVersion.objects.get(pk=self.plan.pk).active)
        self.assertEqual(self.client.post(reverse("restore_version", args=[self.plan.pk])).status_code, 404)
        self.client.force_login(self.b)
        self.assertEqual(self.client.post(reverse("restore_version", args=[gone.pk])).status_code, 404)


def picture_lines(clocks=True, header="星期一 星期二 星期三 星期四 星期五", lined=True):
    """A table with 100 x 60 cells: 資料結構 on Monday, periods 1 and 2 merged; 英文 on Friday, period 3."""
    def line(text, column, top, bottom, y=None):
        y, left = y or (top + bottom) / 2, column * 100
        return {"text": text, "box": [left + 20, y - 8, left + 80, y + 8], "cell": [left, top, left + 100, bottom] if lined else None}
    lines = [line(name, column, 0, 40) for column, name in enumerate(header.split(), 1)]
    for row, label in enumerate(("08:10-09:00", "09:10-10:00", "10:10-11:00") if clocks else "123"):
        lines.append(line(label, 0, 40 + 60 * row, 100 + 60 * row))
    return lines + [line("資料結構", 1, 40, 160, 90), line("E203", 1, 40, 160, 110), line("英文", 5, 160, 220)]


class PictureTests(SimpleTestCase):
    def test_merged_cells_cover_every_period(self):
        found = read_positions(picture_lines())
        self.assertEqual([(e["course"], e["room"], e["weekday"], str(e["start"])[:5], str(e["end"])[:5]) for e in to_entries(found)], [("資料結構", "E203", 0, "08:10", "10:00"), ("英文", "", 4, "10:10", "11:00")])
        self.assertFalse(found["guessed"])

    def test_missing_weekday_names_and_lines(self):
        lines = [line for line in picture_lines(header="一 二 三 四 五", lined=False) if line["text"] != "一"]
        found = read_positions(lines)
        self.assertEqual([(c["course"], c["weekday"], c["period"]) for c in found["classes"]], [("資料結構", 0, 0), ("資料結構", 0, 1), ("英文", 4, 2)])
        self.assertTrue(found["guessed"])

    def test_pictures_that_are_not_timetables(self):
        lines = picture_lines()
        for wrong in ([], lines[:5], lines[5:], lines[:8]):
            with self.assertRaises(TimetableError):
                read_positions(wrong)


class PictureImportTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create(username="a"))

    def upload(self, **result):
        output = io.BytesIO()
        Image.new("RGB", (60, 40), "white").save(output, "PNG")
        with patch("planner.timetable_image.read_lines", **result):
            return self.client.post(reverse("import_timetable"), {"file": SimpleUploadedFile("t.png", output.getvalue())}, follow=True)

    def test_picture_goes_to_the_same_confirmation(self):
        page = self.upload(return_value=picture_lines())
        self.assertContains(page, "確認課表")
        self.assertContains(page, 'value="資料結構"')
        self.assertFalse(Course.objects.exists())

    def test_periods_without_times_are_asked_first(self):
        page = self.upload(return_value=picture_lines(clocks=False))
        self.assertContains(page, "填寫節次時間")
        url = reverse("timetable_periods")
        times = {"p0-start": "08:10", "p0-end": "09:00", "p1-start": "09:10", "p1-end": "10:00", "p2-start": "10:10", "p2-end": "10:00"}
        self.assertContains(self.client.post(url, times), "結束時間必須晚於開始時間")
        page = self.client.post(url, {**times, "p2-end": "11:00"})
        self.assertContains(page, f'action="{reverse("import_timetable")}"')
        self.assertEqual([(row.initial["course"], str(row.initial["end"])) for row in page.context["rows"]], [("資料結構", "10:00:00"), ("英文", "11:00:00")])
        self.assertRedirects(self.client.get(url), reverse("import_timetable"))
        self.assertFalse(RecurringBusyBlock.objects.exists())

    def test_service_problems_are_explained(self):
        self.assertContains(self.upload(side_effect=OcrError("x")), "無法使用圖片辨識服務")
        self.assertContains(self.upload(return_value=[{"text": "星期一"}]), "舊版")
