"""Class timetable import from Word. All names and numbers here are made up."""
import io
import zipfile
from datetime import date, time
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from .models import Course, RecurringBusyBlock
from .timetable import TimetableError, read_timetable

NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
DAYS = ["時間", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
VISION = "電子碩一 (ES508)\n1543電腦視覺\n王小明老師"
C_LANG = "電機碩一 (EL308)\n1321Ｃ語言程式設計\n陳小華老師"


def cell(text, props=""):
    return f"<w:tc><w:tcPr>{props}</w:tcPr>" + "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in text.split("\n")) + "</w:tc>"


def docx(rows, head='<?xml version="1.0" encoding="UTF-8"?>'):
    body = "".join("<w:tr>" + "".join(item if item.startswith("<w:tc>") else cell(item) for item in row) + "</w:tr>" for row in rows)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", f"{head}<w:document {NS}><w:body><w:tbl>{body}</w:tbl></w:body></w:document>")
    return output.getvalue()


def sample():
    return docx([
        [cell("某大學115學年度第1學期課程時間表", '<w:gridSpan w:val="8"/>')],
        [cell("M00000000林小美/電子碩一", '<w:gridSpan w:val="8"/>')],
        DAYS,
        ["A.\n08:10\n|\n09:00", "", "", "", "", "", "", ""],
        ["B.\n09:10\n|\n10:00", "", VISION, "", "", C_LANG, "", ""],
        ["C.\n10:10\n|\n11:00", "", VISION, "", "", C_LANG, "", ""],
        ["E.\n13:10\n|\n14:00", "", VISION, "", "", "", "", ""],
    ])


class ReadTimetableTests(SimpleTestCase):
    def rows(self, data):
        return [(e["course"], e["room"], e["weekday"], e["start"], e["end"]) for e in read_timetable(data)["entries"]]

    def test_periods_are_joined_but_not_across_a_long_gap(self):
        self.assertEqual(read_timetable(sample())["semester"], "115-1")
        self.assertEqual(self.rows(sample()), [
            ("電腦視覺", "ES508", 1, time(9, 10), time(11)),
            ("電腦視覺", "ES508", 1, time(13, 10), time(14)),
            ("C語言程式設計", "EL308", 4, time(9, 10), time(11)),
        ])
        self.assertNotIn("林小美", str(read_timetable(sample())))

    def test_cells_merged_downwards_and_two_classes_at_once(self):
        data = docx([DAYS, ["09:10-10:00", cell(VISION, '<w:vMerge w:val="restart"/>'), *[""] * 6], ["10:10-11:00", cell("", "<w:vMerge/>"), f"{VISION}\n{C_LANG}", *[""] * 5]])
        self.assertEqual(self.rows(data), [
            ("電腦視覺", "ES508", 0, time(9, 10), time(11)),
            ("C語言程式設計", "EL308", 1, time(10, 10), time(11)),
            ("電腦視覺", "ES508", 1, time(10, 10), time(11)),
        ])

    def test_class_without_a_number(self):
        self.assertEqual(self.rows(docx([DAYS, ["09:10-10:00", "英文寫作\n李小強老師", *[""] * 6]])), [("英文寫作", "", 0, time(9, 10), time(10))])

    def test_unusable_files_are_explained(self):
        for data, reason in [
            (b"not a word file", "請上傳 .docx"),
            (docx([["a", "b"]]), "找不到課表"),
            (docx([DAYS, ["第一節", VISION]]), "找不到課表"),
            (docx([DAYS, ["09:10-10:00", ""]]), "沒有課程"),
            (docx([DAYS], head='<!DOCTYPE x [<!ENTITY a "b">]>'), "無法讀取"),
        ]:
            with self.assertRaisesMessage(TimetableError, reason):
                read_timetable(data)


class ImportTimetableTests(TestCase):
    url = "/time/timetable/"

    def setUp(self):
        self.user = get_user_model().objects.create(username="a")
        self.client.force_login(self.user)

    def upload(self, data=None):
        return self.client.post(self.url, {"file": SimpleUploadedFile("t.docx", sample() if data is None else data)})

    def confirm(self, page, **changes):
        rows, dates = page.context["rows"], page.context["dates"]
        data = {"form-TOTAL_FORMS": len(rows), "form-INITIAL_FORMS": rows.initial_form_count(), "semester": dates["semester"].value(), "start_date": dates["start_date"].value(), "until": "2099-01-15"}
        for row in rows:
            data |= {row.add_prefix(name): value for name, value in row.initial.items() if name != "known" and value is not False}
        return self.client.post(self.url, {key: value for key, value in (data | changes).items() if value is not None}, follow=True)

    def test_nothing_is_stored_before_confirming(self):
        self.assertContains(self.client.get(reverse("time_settings")), self.url)
        page = self.upload()
        self.assertContains(page, "電腦視覺")
        self.assertNotContains(page, "林小美")
        self.assertFalse(Course.objects.exists() or RecurringBusyBlock.objects.exists())

    def test_confirm_creates_courses_and_blocks_once(self):
        page = self.upload()
        self.assertContains(self.confirm(page), "已建立 2 門課程和 3 個每週固定行程")
        self.assertEqual(set(Course.objects.values_list("name", "semester")), {("電腦視覺", "115-1"), ("C語言程式設計", "115-1")})
        block = RecurringBusyBlock.objects.get(weekday=4)
        self.assertEqual((block.user, block.title, block.start, block.end, block.start_date, block.until), (self.user, "C語言程式設計（EL308）", time(9, 10), time(11), timezone.localdate(), date(2099, 1, 15)))
        self.assertContains(self.confirm(page), "沒有新增內容")
        again = self.upload()
        self.assertContains(again, "先前已經匯入")
        self.assertFalse(any(row.initial["include"] for row in again.context["rows"]))
        self.assertEqual((Course.objects.count(), RecurringBusyBlock.objects.count()), (2, 3))

    def test_existing_course_is_reused_and_other_users_are_not_touched(self):
        Course.objects.create(user=self.user, name="電腦視覺")
        Course.objects.create(user=get_user_model().objects.create(username="b"), name="C語言程式設計", semester="115-1")
        self.assertContains(self.confirm(self.upload()), "已建立 1 門課程")
        self.assertEqual(Course.objects.filter(user=self.user).count(), 2)

    def test_edits_errors_and_left_out_rows(self):
        page = self.upload()
        left_out = {"form-0-include": None, "form-0-course": ""}
        self.assertContains(self.confirm(page, until="", **left_out), "這個欄位是必須的")
        self.assertContains(self.confirm(page, **{"form-1-end": "08:00"}), "結束時間必須晚於開始時間")
        self.assertContains(self.confirm(page, **{f"form-{n}-include": None for n in range(3)}), "請至少勾選一堂課")
        self.assertFalse(Course.objects.exists())
        self.confirm(page, **left_out, **{"form-1-room": "", "form-1-end": "15:00"})
        self.assertEqual(set(RecurringBusyBlock.objects.values_list("title", "end")), {("電腦視覺", time(15)), ("C語言程式設計（EL308）", time(11))})

    def test_bad_file_and_login(self):
        self.assertContains(self.upload(b"x"), "請上傳 .docx")
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
