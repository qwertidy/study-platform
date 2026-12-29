"""Notice import, date rules, AI draft editing and AI quality records."""
import io
import json
import shutil
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from .local_ai import DraftError
from .models import AIDraftLog, Course, NoticeImport, PlanVersion, ScheduleItem, Step, StudyLog, Task
from .notices import OcrError, find_deadline, find_labels, read_image, separate, suggest_fields

TODAY = date(2026, 12, 22)
MEDIA = tempfile.mkdtemp()


class DateRuleTests(SimpleTestCase):
    def check(self, text, day, clock):
        found = find_deadline(text, TODAY)
        self.assertEqual((str(found["date"] or ""), found["time"].strftime("%H:%M") if found["time"] else ""), (day, clock), text)
        return found

    def test_clear_dates(self):
        for text, day, clock in [
            ("繳交期限：2027/01/08 23:59", "2027-01-08", "23:59"),
            ("截止:2027年1月5日晚上10點前", "2027-01-05", "22:00"),
            ("考試日期：2027年1月12日（二）上午9:10", "2027-01-12", "09:10"),
            ("請於116/1/11 12:00前繳交", "2027-01-11", "12:00"),
            ("Due: 2027/01/15 11:59 PM", "2027-01-15", "23:59"),
            ("期限：2027/1/16 中午12點", "2027-01-16", "12:00"),
            ("日期：2027/1/15\n時間：下午3點半", "2027-01-15", "15:30"),
            ("繳交期限\n2027/01/10 24:00", "2027-01-11", "00:00"),
            ("考試時間：2027/1/13（三）10:10-12:00", "2027-01-13", "10:10"),
            ("公告日期：2026/12/20\n繳交期限：2027/1/18 17:00", "2027-01-18", "17:00"),
            ("開放繳交：2026/12/28 08:00\n截止：2027/1/4 08:00", "2027-01-04", "08:00"),
        ]:
            self.check(text, day, clock)

    def test_lost_space_between_date_and_time(self):
        self.check("期限:2027/01/0823:59", "2027-01-08", "23:59")
        self.check("期限:2027/1/617:00", "2027-01-06", "17:00")
        self.assertIn("黏在一起", self.check("期限:2027/1/113:10", "", "")["reason"])

    def test_unclear_dates_stay_empty(self):
        self.assertEqual(self.check("截止：1月9日 23:59", "", "23:59")["reason"], "沒有寫年份")
        self.check("時間：1月6日（三）下午2:10", "2027-01-06", "14:10")
        self.assertIn("不一致", self.check("考試日期：2027/1/12（三）09:00", "", "09:00")["reason"])
        self.check("截止：2027/2/30 10:00", "", "10:00")
        self.check("期限：2027/1/7", "2027-01-07", "")
        self.check("範圍：第1章至第5章，不含4.3節", "", "")
        both = self.check("初稿截止：2027/1/6 17:00\n完稿截止：2027/1/20 17:00", "", "")
        self.assertEqual([str(option["date"]) for option in both["options"]], ["2027-01-06", "2027-01-20"])

    def test_missing_space_is_restored_in_the_text(self):
        for line, expected in (("截止：2027/1/617:00", "截止：2027/1/6 17:00"), ("2027/01/0823:59", "2027/01/08 23:59"), ("2027/1/6 17:00", "2027/1/6 17:00"), ("2027/1/12", "2027/1/12"), ("2027/1/113:10", "2027/1/113:10"), ("第1章至第5章", "第1章至第5章")):
            self.assertEqual(separate(line), expected)

    def test_relative_dates_need_a_known_starting_day(self):
        for text, day, clock in [
            ("下週五交英文報告", "2027-01-01", ""),
            ("明天晚上九點前要交作業三", "2026-12-23", "21:00"),
            ("1/8 微積分小考", "2027-01-08", ""),
            ("十二天後交心得", "2027-01-03", ""),
            ("資料結構期中考，下下週三早上十點半", "2027-01-06", "10:30"),
            ("每週五要寫讀書心得", "", ""),
            ("上週五的作業還沒交", "", ""),
            ("本週一交作業", "", ""),
            ("這週二交作業", "2026-12-22", ""),
            ("週二交作業", "", ""),
        ]:
            found = find_deadline(text, TODAY, base=TODAY)
            self.assertEqual((str(found["date"] or ""), found["time"].strftime("%H:%M") if found["time"] else ""), (day, clock), text)
        self.assertIn("2026/12/22（週二）", find_deadline("下週五交報告", TODAY, base=TODAY)["basis"])
        self.assertIn("需要公告日期", self.check("各位同學\n報告下週五交", "", "")["reason"])
        self.check("公告日期：2026/12/14\n報告下週五交", "2026-12-25", "")
        self.assertIn("需要公告日期", self.check("同學好\n雜湊表實作請於下週三晚上十點前上傳", "", "22:00")["reason"])
        self.check("請於下週三（12/30）晚上11:59前上傳", "2026-12-30", "23:59")
        unsure = self.check("線上測驗 2027/1/5 20:00 開始", "2027-01-05", "20:00")
        unsure = self.check("線上測驗\n2027/1/5 20:00 開始", "", "")
        self.assertEqual([str(option["date"]) for option in unsure["options"]], ["2027-01-05"])

    def test_model_wording_must_be_in_the_text(self):
        text = "同學好，\n微積分第二次期中考在 2027/1/7 13:20 舉行"
        def fields(answer):
            with patch("planner.notices.ask_model", **answer):
                return suggest_fields(text, ["微積分"], TODAY, use_model=True)
        good = fields({"return_value": {"course": "微積分", "title": "第二次期中考", "kind": "exam", "date": "2030-01-01"}})
        self.assertEqual((good["course"], good["title"], good["date"], good["by"]), ("微積分", "第二次期中考", "2027-01-07", "model"))
        rules = suggest_fields(text, ["微積分"], TODAY)
        for answer in ({"return_value": {"course": "物理", "title": "期末報告", "kind": "report"}}, {"return_value": {"course": 3, "title": None}}, {"return_value": []}, {"side_effect": DraftError("x", "connection")}):
            found = fields(answer)
            self.assertEqual([found[name] for name in ("course", "title", "kind", "date")], [rules[name] for name in ("course", "title", "kind", "date")])

    def test_labels(self):
        found = find_labels("資料結構（甲班）公告\n作業五：特徵值\n範圍：第1章", ["資料結構"])
        self.assertEqual(found, {"course": "資料結構", "title": "作業五：特徵值", "kind": "assignment"})


@override_settings(MEDIA_ROOT=MEDIA)
class NoticeTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        User = get_user_model()
        self.a = User.objects.create(username="a")
        self.b = User.objects.create(username="b")
        self.course = Course.objects.create(user=self.a, name="程式設計")
        self.client.force_login(self.a)
        model = patch("planner.notices.ask_model", side_effect=DraftError("x", "connection"))
        model.start()
        self.addCleanup(model.stop)

    def picture(self, **options):
        output = io.BytesIO()
        Image.new("RGB", (60, 40), "white").save(output, "JPEG", **options)
        return SimpleUploadedFile("公告.jpg", output.getvalue())

    def upload(self):
        self.client.post(reverse("import_task"), {"image": self.picture()})
        return NoticeImport.objects.latest("pk")

    def recognise(self, notice, text):
        with patch("planner.notice_views.read_image", return_value=text):
            return self.client.post(reverse("recognise_task_import", args=[notice.pk]), follow=True)

    def test_upload_confirm_and_create_task(self):
        notice = self.upload()
        path = Path(MEDIA, notice.image.name)
        url = reverse("confirm_task_import", args=[notice.pk])
        self.assertContains(self.client.get(url), "開始辨識")
        page = self.recognise(notice, "程式設計作業三\n繳交期限：2027/01/08 23:59")
        self.assertContains(page, 'value="2027-01-08"')
        self.assertContains(page, 'value="程式設計作業三"')
        self.assertFalse(Task.objects.exists())
        data = {"course": self.course.pk, "kind": "assignment", "title": "作業三", "deadline_0": "2027-01-08", "deadline_1": "23:59", "importance": 2}
        self.assertContains(self.client.post(url, data), "請對照公告確認期限後勾選")
        self.assertTrue(path.exists())
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, {**data, "checked": "on"})
        self.assertEqual(timezone.localtime(Task.objects.get().deadline).strftime("%m-%d %H:%M"), "01-08 23:59")
        self.assertFalse(path.exists())
        self.assertEqual(self.client.post(url, {**data, "checked": "on"}).status_code, 404)

    def test_new_course_and_missing_fields(self):
        notice = self.upload()
        page = self.recognise(notice, "課程：統計學\n初稿截止：2027/1/6 17:00\n完稿截止：2027/1/20 17:00")
        self.assertContains(page, "有多個日期")
        self.assertContains(page, 'data-date="2027-01-20"')
        self.assertContains(page, 'value="統計學"')
        url = reverse("confirm_task_import", args=[notice.pk])
        data = {"new_course": "統計學", "kind": "report", "title": "報告", "deadline_0": "2027-01-20", "deadline_1": "17:00", "importance": 2, "checked": "on"}
        self.assertContains(self.client.post(url, {**data, "course": self.course.pk}), "請只選一種")
        self.assertContains(self.client.post(url, {**data, "new_course": ""}), "請選擇課程")
        self.client.post(url, data)
        self.assertEqual(Task.objects.get().course.name, "統計學")

    def test_service_failure_keeps_manual_entry(self):
        notice = self.upload()
        with patch("planner.notices.request.urlopen", side_effect=URLError("down")):
            page = self.client.post(reverse("recognise_task_import", args=[notice.pk]), follow=True)
        self.assertContains(page, "無法使用圖片辨識服務")
        self.assertContains(page, "確認並建立課業")
        with patch("planner.notices.request.urlopen", return_value=io.BytesIO(b'{"lines": []}')), self.assertRaises(OcrError):
            read_image(b"x")

    def test_bad_files_are_rejected_and_metadata_removed(self):
        for upload in (SimpleUploadedFile("a.jpg", b"<script>"), SimpleUploadedFile("a.svg", b"<svg/>"), SimpleUploadedFile("a.jpg", b"0" * (10 * 1024 * 1024 + 1))):
            self.assertEqual(self.client.post(reverse("import_task"), {"image": upload}).status_code, 200)
        self.assertFalse(NoticeImport.objects.exists())
        exif = Image.Exif()
        exif[0x010E] = "secret place"
        self.client.post(reverse("import_task"), {"image": self.picture(exif=exif)})
        with NoticeImport.objects.get().image.open("rb") as file:
            self.assertNotIn(b"secret place", file.read())

    def test_other_users_cannot_reach_a_notice(self):
        notice = self.upload()
        response = self.client.get(reverse("task_import_image", args=[notice.pk]))
        self.assertEqual((response.status_code, response["Cache-Control"]), (200, "private, no-store"))
        b"".join(response.streaming_content)  # reading to the end closes the file
        self.client.force_login(self.b)
        for name in ("confirm_task_import", "task_import_image"):
            self.assertEqual(self.client.get(reverse(name, args=[notice.pk])).status_code, 404)
        for name in ("confirm_task_import", "recognise_task_import", "delete_task_import"):
            self.assertEqual(self.client.post(reverse(name, args=[notice.pk])).status_code, 404)
        self.assertTrue(NoticeImport.objects.exists())

    def test_picture_can_stay_with_the_task(self):
        notice = self.upload()
        path = Path(MEDIA, notice.image.name)
        self.recognise(notice, "作業三\n期限：2027/01/08 23:59")
        data = {"course": self.course.pk, "kind": "assignment", "title": "作業三", "deadline_0": "2027-01-08", "deadline_1": "23:59", "importance": 2, "checked": "on", "keep_image": "on"}
        url = reverse("confirm_task_import", args=[notice.pk])
        page = self.client.post(url, data, follow=True)
        self.assertContains(page, reverse("task_import_image", args=[notice.pk]))
        self.assertNotContains(self.client.get(reverse("import_task")), "還沒確認的公告")
        self.assertEqual(self.client.post(url, data).status_code, 404)
        self.assertEqual(self.client.post(reverse("recognise_task_import", args=[notice.pk])).status_code, 404)
        self.assertEqual(Task.objects.count(), 1)
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(reverse("task_import_image", args=[notice.pk])).status_code, 404)
        self.client.force_login(self.a)
        with self.captureOnCommitCallbacks(execute=True):
            page = self.client.post(reverse("delete_task_import", args=[notice.pk]), follow=True)
        self.assertContains(page, "作業三")
        self.assertFalse(path.exists())
        self.assertTrue(Task.objects.exists())

    def test_deleting_the_task_deletes_its_picture(self):
        notice = self.upload()
        path = Path(MEDIA, notice.image.name)
        task = Task.objects.create(user=self.a, course=self.course, title="x")
        NoticeImport.objects.filter(pk=notice.pk).update(task=task)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("delete_task", args=[task.pk]))
        self.assertFalse(NoticeImport.objects.exists())
        self.assertFalse(path.exists())

    def test_one_sentence_and_pasted_text(self):
        def paste(text):
            return self.client.post(reverse("import_text"), {"text": text}, follow=True)
        today = timezone.localdate()
        page = paste("明天晚上九點前交程式設計作業三")
        self.assertContains(page, f'value="{today + timedelta(days=1)}"')
        self.assertContains(page, 'value="21:00"')
        self.assertNotContains(page, "把公告圖片留在課業中")
        self.assertFalse(Task.objects.exists())
        notice = NoticeImport.objects.get()
        self.assertEqual(self.client.get(reverse("task_import_image", args=[notice.pk])).status_code, 404)
        self.client.post(reverse("confirm_task_import", args=[notice.pk]), {"course": self.course.pk, "kind": "assignment", "title": "作業三", "deadline_0": "2027-01-08", "deadline_1": "21:00", "importance": 2, "checked": "on"})
        self.assertEqual((Task.objects.count(), NoticeImport.objects.count()), (1, 0))
        self.assertContains(paste("   "), "這個欄位是必須的")
        # A pasted notice may be old, so the student gives its date first.
        page = paste("各位同學\n報告三天後 17:00 交")
        self.assertContains(page, "需要公告日期才能換算")
        url = reverse("confirm_task_import", args=[NoticeImport.objects.get().pk])
        page = self.client.post(url, {"action": "count", "posted": today.isoformat(), "title": "我改過的名稱", "course": self.course.pk})
        self.assertContains(page, f'value="{today + timedelta(days=3)}"')
        self.assertContains(page, "我改過的名稱")
        self.assertContains(self.client.post(url, {"action": "count", "posted": "abc"}), "請填寫一年內的公告日期")
        self.client.force_login(self.b)
        self.assertEqual(self.client.post(url, {"action": "count", "posted": today.isoformat()}).status_code, 404)

    def test_task_page_lists_upcoming_slots(self):
        task = Task.objects.create(user=self.a, course=self.course, title="x")
        step = Step.objects.create(user=self.a, task=task, title="寫程式")
        start = timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(days=2)
        plan = PlanVersion.objects.create(user=self.a, active=True)
        for part in (0, 1):
            ScheduleItem.objects.create(plan=plan, step=step, start=start + timedelta(minutes=30 * part), end=start + timedelta(minutes=30 * part + 30))
        ScheduleItem.objects.create(plan=plan, step=step, start=start - timedelta(days=5), end=start - timedelta(days=4))
        page = self.client.get(reverse("task_detail", args=[task.pk]))
        self.assertEqual(len(page.context["slots"]), 1)
        self.assertContains(page, f"?date={timezone.localtime(start).date()}")

    # AI drafts
    def generate(self):
        self.task = Task.objects.create(user=self.a, course=self.course, title="作業", deadline=timezone.now() + timedelta(days=5))
        self.url = reverse("ai_step_draft", args=[self.task.pk])
        self.draft = [{"title": name, "detail": "", "result_check": "", "minutes": 60, "depends_on": dep} for name, dep in (("甲", 0), ("乙", 1), ("丙", 2))]
        with patch("planner.views.generate_step_draft", return_value=self.draft):
            self.client.post(self.url, {"action": "generate"})

    def form_data(self, rows, **extra):
        data = {"action": "save", "draft-TOTAL_FORMS": len(rows), "draft-INITIAL_FORMS": 3, **extra}
        for index, row in enumerate(rows):
            data.update({f"draft-{index}-{key}": value for key, value in row.items()})
        return data

    def test_draft_rows_can_be_removed_added_and_given_several_dependencies(self):
        self.generate()
        rows = [
            {"title": "甲", "minutes": 60}, {"title": "乙", "minutes": 60, "depends_on": [1], "DELETE": "on"},
            {"title": "丙改", "minutes": 60, "depends_on": [2]}, {"title": "丁", "minutes": 30, "depends_on": [1, 3]},
        ]
        self.assertContains(self.client.post(self.url, self.form_data([rows[0], {**rows[1], "depends_on": [3], "DELETE": ""}, rows[2]])), "只能選前面的步驟")
        self.assertEqual(self.client.post(self.url, self.form_data(rows)).status_code, 302)
        steps = {step.title: sorted(step.depends_on.values_list("title", flat=True)) for step in self.task.steps.all()}
        self.assertEqual(steps, {"甲": [], "丙改": ["甲"], "丁": ["丙改", "甲"]})
        log = AIDraftLog.objects.get()
        self.assertEqual((log.outcome, log.steps, log.saved, log.kept, log.edited, log.deleted, log.added), ("ok", 3, True, 1, 1, 1, 1))

    def test_existing_steps_need_a_choice_and_progress_is_kept(self):
        self.generate()
        Step.objects.create(user=self.a, task=self.task, title="未開始", minutes=30)
        started = Step.objects.create(user=self.a, task=self.task, title="已登記", minutes=30)
        StudyLog.objects.create(user=self.a, step=started, minutes=10)
        rows = [{"title": "甲", "minutes": 60}, {"title": "乙", "minutes": 60, "depends_on": [1]}, {"title": "丙", "minutes": 60, "depends_on": [2]}]
        self.assertContains(self.client.post(self.url, self.form_data(rows)), "請選擇要取代還是加在後面")
        self.assertEqual(self.task.steps.count(), 2)
        self.client.post(self.url, self.form_data(rows, mode="replace"))
        self.assertEqual([step.title for step in self.task.steps.all()], ["已登記", "甲", "乙", "丙"])
        self.assertEqual(AIDraftLog.objects.get().kept, 3)

    def test_failures_are_recorded_and_statistics_are_staff_only(self):
        self.generate()
        for reason in ("connection", "format"):
            with patch("planner.views.generate_step_draft", side_effect=DraftError("x", reason)):
                self.client.post(self.url, {"action": "generate"})
        self.assertEqual(sorted(AIDraftLog.objects.values_list("outcome", flat=True)), ["connection", "format", "format", "ok"])
        self.assertEqual(self.client.get(reverse("ai_quality")).status_code, 404)
        self.a.is_staff = True
        self.a.save()
        page = self.client.get(reverse("ai_quality"))
        self.assertContains(page, "25%")
        self.assertNotIn("甲", json.dumps(list(AIDraftLog.objects.values()), default=str, ensure_ascii=False))
