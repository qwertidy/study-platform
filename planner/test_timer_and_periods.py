"""Study timer, calendar export, several notices at once, special periods and course notes."""
import io
import shutil
import tempfile
from datetime import date, time, timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from .busy import study_windows
from .calendar_data import free_events
from .ics import escape, fold
from .local_ai import DraftError
from .models import AvailabilityRule, Course, NoticeImport, PlanVersion, ScheduleItem, Step, StudyLog, StudyTimer, Task
from .plan_check import available_periods

MEDIA = tempfile.mkdtemp()


class Base(TestCase):
    def setUp(self):
        User = get_user_model()
        self.a, self.b = User.objects.create(username="a"), User.objects.create(username="b")
        self.course = Course.objects.create(user=self.a, name="程式設計")
        self.now = timezone.now()
        self.task = Task.objects.create(user=self.a, course=self.course, title="作業, 一", deadline=self.now + timedelta(days=9))
        self.step = Step.objects.create(user=self.a, task=self.task, title="讀題", minutes=90)
        self.client.force_login(self.a)

    def block(self, hours, plan=None):
        plan = plan or PlanVersion.objects.get_or_create(user=self.a, active=True)[0]
        start = self.now + timedelta(hours=hours)
        return ScheduleItem.objects.create(plan=plan, step=self.step, start=start, end=start + timedelta(minutes=30))


class TimerTests(Base):
    def start(self, item=None):
        url = reverse("start_item_timer", args=[item.pk]) if item else reverse("start_step_timer", args=[self.task.pk, self.step.pk])
        return self.client.post(url, follow=True)

    def change(self, action):
        return self.client.post(reverse("change_timer"), {"action": action}, follow=True)

    def passed(self, minutes):
        StudyTimer.objects.filter(running_since__isnull=False).update(running_since=timezone.now() - timedelta(minutes=minutes))

    def test_time_is_carried_into_the_progress_form(self):
        page = self.start()
        self.assertContains(page, "關閉頁面也會繼續計時")
        self.assertContains(page, 'aria-current="page">我的課業')
        self.assertContains(page, 'aria-current="page"', count=1)
        self.passed(25)
        self.assertContains(self.change("pause"), "已暫停")
        self.assertEqual(StudyTimer.objects.get().minutes, 25)
        self.change("resume")
        self.passed(20)
        page = self.change("finish")
        self.assertEqual((page.context["form"].initial["minutes"], page.context["form"].initial["remaining"]), (45, 45))
        self.assertIsNone(StudyTimer.objects.get().running_since)
        self.client.post(page.request["PATH_INFO"] + "?timer=1", {"minutes": 45, "remaining": 45})
        self.assertEqual(StudyLog.objects.get().minutes, 45)
        self.assertFalse(StudyTimer.objects.exists())

    def test_scheduled_block_is_marked_as_recorded(self):
        item = self.block(-0.2)
        self.start(item)
        page = self.change("finish")
        self.assertEqual(page.request["PATH_INFO"], reverse("log_schedule_item", args=[item.pk]))
        self.client.post(page.request["PATH_INFO"] + "?timer=1", {"minutes": 10, "remaining": 60})
        item.refresh_from_db()
        self.assertEqual(item.log.minutes, 10)

    def test_block_that_has_not_begun_or_was_replaced_is_recorded_on_the_step(self):
        step_url = reverse("log_step", args=[self.task.pk, self.step.pk])
        self.start(self.block(3))
        self.assertEqual(self.change("finish").request["PATH_INFO"], step_url)
        self.change("discard")
        self.start(self.block(-0.2))
        PlanVersion.objects.update(active=False)
        self.assertEqual(self.change("finish").request["PATH_INFO"], step_url)

    def test_one_timer_at_a_time_and_discard(self):
        self.start()
        other = Step.objects.create(user=self.a, task=self.task, title="寫程式")
        page = self.client.post(reverse("start_step_timer", args=[self.task.pk, other.pk]), follow=True)
        self.assertContains(page, "「讀題」還在計時")
        self.assertContains(self.client.get(reverse("dashboard")), "計時中")
        self.change("discard")
        self.assertFalse(StudyTimer.objects.exists() or StudyLog.objects.exists())
        self.assertContains(self.change("finish"), "目前沒有計時")

    def test_recording_without_the_timer_leaves_it_alone(self):
        self.start()
        self.client.post(reverse("log_step", args=[self.task.pk, self.step.pk]), {"minutes": 10, "remaining": 60})
        self.assertTrue(StudyTimer.objects.exists())

    def test_finished_or_foreign_steps_cannot_be_timed(self):
        item = self.block(-0.2)
        self.client.force_login(self.b)
        self.assertEqual(self.start().status_code, 404)
        self.assertEqual(self.start(item).status_code, 404)
        self.client.force_login(self.a)
        Step.objects.update(status="done")
        self.assertEqual(self.start().status_code, 404)

    def test_archived_step_can_only_be_discarded(self):
        self.start()
        Step.objects.update(archived_at=timezone.now())
        self.assertContains(self.change("finish"), "已封存")
        self.change("discard")
        self.assertFalse(StudyTimer.objects.exists())


class ExportTests(Base):
    def test_file_holds_coming_blocks_and_deadlines(self):
        self.block(5), self.block(5.5), self.block(-5)
        response = self.client.post(reverse("schedule_export"), {"study": "on", "deadlines": "on"})
        self.assertIn("text/calendar", response["Content-Type"])
        text = response.content.decode()
        self.assertEqual(text.count("BEGIN:VEVENT"), 2)
        self.assertIn("SUMMARY:截止｜作業\\, 一\r\n", text)
        self.assertIn(f"DTSTART:{(self.now + timedelta(hours=5)).strftime('%Y%m%dT%H%M%SZ')}", text)
        self.assertIn(f"DTEND:{(self.now + timedelta(hours=6)).strftime('%Y%m%dT%H%M%SZ')}", text)
        self.assertEqual(self.client.post(reverse("schedule_export"), {"study": "on"}).content.decode().count("BEGIN:VEVENT"), 1)

    def test_nothing_to_export(self):
        self.assertContains(self.client.post(reverse("schedule_export"), {}), "請至少選一項")
        self.client.force_login(self.b)
        self.assertContains(self.client.post(reverse("schedule_export"), {"study": "on", "deadlines": "on"}), "目前沒有可以匯出")


class FormatTests(SimpleTestCase):
    def test_text_is_escaped_and_long_lines_are_folded(self):
        self.assertEqual(escape("a;b,c\\d\r\nEND:VEVENT"), "a\\;b\\,c\\\\d\\nEND:VEVENT")
        folded = fold("SUMMARY:" + "讀書" * 40)
        self.assertTrue(all(len(line.encode()) <= 75 for line in folded.split("\r\n")))
        self.assertEqual(folded.replace("\r\n ", ""), "SUMMARY:" + "讀書" * 40)


class SpecialPeriodTests(Base):
    def setUp(self):
        super().setUp()
        self.monday = timezone.localdate() + timedelta(days=14 - timezone.localdate().weekday())
        for weekday in range(7):
            AvailabilityRule.objects.create(user=self.a, weekday=weekday, start=time(18), end=time(20))
        self.url = reverse("add_availability")
        self.data = {"weekdays": [0, 2], "start": "09:00", "end": "11:00", "start_date": self.monday, "until": self.monday + timedelta(days=6)}

    def hours(self, day):
        start = timezone.make_aware(timezone.datetime.combine(day, time(0)))
        found = [study_windows(self.a, start, start + timedelta(hours=23)), available_periods(self.a, start, start + timedelta(hours=23))]
        self.assertEqual([tuple(w) for w in found[0]], [tuple(w) for w in found[1]])
        return [timezone.localtime(opens).hour for opens, _ in found[0]]

    def test_period_replaces_the_ordinary_week(self):
        self.client.post(self.url, self.data)
        self.assertEqual([self.hours(self.monday + timedelta(days=n)) for n in (-1, 0, 1, 2, 6, 7)], [[18], [9], [], [9], [], [18]])
        self.assertContains(self.client.get(reverse("time_settings")), "專用")
        self.assertEqual(self.client.get(reverse("time_settings")).context["week_minutes"], 7 * 120)

    def test_periods_only_join_with_the_same_dates(self):
        self.client.post(self.url, {**self.data, "start": "17:00", "end": "19:00"})
        self.assertEqual(AvailabilityRule.objects.count(), 9)
        self.client.post(self.url, {**self.data, "start": "19:00", "end": "21:00"})
        self.assertEqual(AvailabilityRule.objects.count(), 9)

    def test_dates_are_checked_and_can_be_edited(self):
        self.assertContains(self.client.post(self.url, {**self.data, "until": ""}), "請同時填寫")
        self.assertContains(self.client.post(self.url, {**self.data, "until": self.monday - timedelta(days=1)}), "不能早於")
        rule = AvailabilityRule.objects.first()
        url = reverse("edit_availability", args=[rule.pk])
        self.assertContains(self.client.get(url), 'value="18:00"')
        self.client.post(url, {"weekday": 0, "start": "08:00", "end": "09:00", "start_date": self.monday, "until": self.monday})
        rule.refresh_from_db()
        self.assertEqual((rule.start, rule.start_date, rule.until), (time(8), self.monday, self.monday))

    def test_calendar_leaves_out_ordinary_time_in_every_period(self):
        ordinary = AvailabilityRule(weekday=0, start=time(18), end=time(20))
        def special(first, last):
            return AvailabilityRule(weekday=1, start=time(9), end=time(10), start_date=date(2027, 1, first), until=date(2027, 1, last))
        events = list(free_events([ordinary, special(4, 10), special(8, 12), special(20, 22)]))
        self.assertEqual([(e.get("startRecur"), e.get("endRecur")) for e in events[:3]], [(None, "2027-01-04"), ("2027-01-13", "2027-01-20"), ("2027-01-23", None)])
        self.assertEqual(events[3]["endRecur"], "2027-01-11")
        self.assertNotIn("startRecur", list(free_events([ordinary]))[0])


@override_settings(MEDIA_ROOT=MEDIA)
class SeveralNoticesTests(Base):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def picture(self, name="a.webp", kind="WEBP"):
        output = io.BytesIO()
        Image.new("RGB", (60, 40), "white").save(output, kind)
        return SimpleUploadedFile(name, output.getvalue())

    def test_pictures_are_confirmed_one_after_another(self):
        self.client.post(reverse("import_task"), {"image": [self.picture(), self.picture("b.png", "PNG"), self.picture("c.jpg", "JPEG")]})
        first, second, third = NoticeImport.objects.order_by("pk")
        with patch("planner.notice_views.read_image", return_value="作業三"), patch("planner.notices.ask_model", side_effect=DraftError("x", "connection")):
            self.client.post(reverse("recognise_task_import", args=[first.pk]))
        page = self.client.post(reverse("confirm_task_import", args=[first.pk]), {"course": self.course.pk, "kind": "assignment", "title": "作業三", "importance": 2})
        self.assertRedirects(page, reverse("confirm_task_import", args=[second.pk]))
        self.assertRedirects(self.client.post(reverse("delete_task_import", args=[second.pk])), reverse("confirm_task_import", args=[third.pk]))
        self.assertRedirects(self.client.post(reverse("delete_task_import", args=[third.pk])), reverse("import_task"))

    def test_one_bad_file_stops_the_whole_upload(self):
        page = self.client.post(reverse("import_task"), {"image": [self.picture(), SimpleUploadedFile("壞檔.png", b"x")]})
        self.assertContains(page, "壞檔.png：無法讀取")
        self.assertContains(self.client.post(reverse("import_task"), {"image": [self.picture() for _ in range(6)]}), "一次最多 5 張")
        self.assertContains(self.client.post(reverse("import_task"), {}), "這個欄位是必須的")
        self.assertFalse(NoticeImport.objects.exists())


class CourseNoteTests(Base):
    def test_code_and_note_are_shown_as_text(self):
        url = reverse("course_detail", args=[self.course.pk])
        self.client.post(url, {"name": "程式設計", "code": "CS101", "color": "#3769d6", "note": "<b>期末占 40%</b>"})
        page = self.client.get(url)
        self.assertContains(page, "CS101")
        self.assertContains(page, "&lt;b&gt;期末占 40%&lt;/b&gt;")
        self.assertNotContains(page, "<b>期末")
