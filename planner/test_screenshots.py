"""Notices as phones show them: status bar, heading above 發布時間, moved dates and 明天. All texts are fictional."""
import io
from datetime import date
from unittest.mock import patch
from django.test import SimpleTestCase
from PIL import Image
from .notices import deadline_fields, find_deadline, find_labels, heading, read_image, shrink_screenshot, spell_hours, suggest_fields, tidy_screen, without_status_bar

TODAY = date(2026, 12, 23)


def picture(width, height):
    file = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(file, "PNG")
    return file.getvalue()


def line(text, middle, height=20):
    return {"text": text, "box": [0, middle - height // 2, 100, middle + height // 2], "cell": None}


class ScreenTests(SimpleTestCase):
    def test_only_large_phone_screens_shrink(self):
        for size, expected, width in (((1080, 2400), (720, 1600), 720), ((600, 1300), (600, 1300), 600), ((3000, 4000), (3000, 4000), None), ((2400, 1080), (2400, 1080), None)):
            data, found = shrink_screenshot(picture(*size))
            self.assertEqual((Image.open(io.BytesIO(data)).size, found), (expected, width))
        self.assertEqual(shrink_screenshot(b"no picture"), (b"no picture", None))

    def test_status_bar(self):
        lines = [line("10:56", 22), line("LINE", 15), line("91%", 24), line("公告", 80), line("微積分小考 10:10 開始", 160)]
        self.assertEqual([item["text"] for item in without_status_bar(lines, 720)], ["公告", "微積分小考 10:10 開始"])
        for kept in (lines[3:], [line("10:56", 300), line("作業三", 330)], [line("10:56", 22)], [{"text": "10:56"}]):
            self.assertEqual(without_status_bar(kept, 720), kept)

    def test_back_arrow_and_full_stops(self):
        def box(text, x0, y0, x1, y1):
            return {"text": text, "box": [x0, y0, x1, y1], "cell": None}
        lines = [box("L", 25, 66, 54, 95), box("公告", 326, 58, 393, 98), box("說明", 25, 386, 81, 417), box("0", 86, 396, 94, 407), box("影響成績", 30, 600, 617, 623), box("E", 626, 609, 631, 614)]
        self.assertEqual([item["text"] for item in tidy_screen(lines, 720)], ["公告", "說明。", "影響成績。"])
        # A count beside a heading, an answer in a table and a letter further down stay.
        kept = [box("附件", 22, 1032, 87, 1070), box("0", 95, 1042, 117, 1066), box("E", 300, 1042, 312, 1066), box("L", 25, 1200, 54, 1229), {"text": "O"}]
        self.assertEqual(tidy_screen(kept, 720), kept)

    def test_read_image_uses_both(self):
        with patch("planner.notices.read_lines", return_value=[line("9:05", 20), line("作业三", 160)]) as call:
            self.assertEqual(read_image(picture(1080, 2400)), "作業三")
            self.assertEqual(Image.open(io.BytesIO(call.call_args[0][0])).width, 720)
            self.assertEqual(read_image(picture(800, 600)), "9:05\n作業三")


class WordingTests(SimpleTestCase):
    def test_heading(self):
        for text, title in (
            ("公告\n期末展示順序\n發布時間：2026-12-22 15:29:32\n12/29：A組", "期末展示順序"),
            ("公告\n【重要】計算機概論\n上機測驗規定\n發布時間：2026-10-21 16:40:00\n各位同學好", "【重要】計算機概論上機測驗規定"),
            ("<公告\n<期末展示順序\n發布時間：2026-12-22 15:29:32", "期末展示順序"),
            ("各位同學好\n作業三請準時繳交", ""),
            ("發布時間：2026-10-21", ""),
            ("課程：統計學\n發布時間：2026-10-21\n作業二", ""),
        ):
            self.assertEqual(heading(text), title)
        text = "公告\n演算法作業二\n發布時間：2026-12-20 10:00:00\n期限：2027/1/8 23:59"
        with patch("planner.notices.ask_model", return_value={"course": "演算法", "title": "作業二", "kind": "assignment"}):
            fields = suggest_fields(text, [], TODAY, use_model=True)
        self.assertEqual((fields["title"], fields["course"], fields["date"]), ("演算法作業二", "演算法", "2027-01-08"))
        self.assertEqual(find_labels("作業名稱：報告一\n發布時間：2026-12-20", [])["title"], "報告一")

    def test_update_time_is_no_deadline(self):
        found = find_deadline("公告\n課本範例\n發布時間：2026-09-11 09:52:04\n更新時間：2026-09-11 09:52:18\n附檔為範例", TODAY)
        self.assertEqual((found["date"], found["reason"], found["options"]), (None, "找不到日期", []))

    def test_longer_course_name_wins(self):
        text = "公告\n程式設計上機考試規定\n發布時間：2026-10-21 16:40:00\nC語言程式設計_第X次考試.docx"
        with patch("planner.notices.ask_model", return_value={"course": "程式設計", "title": "上機考試規定", "kind": "exam"}):
            self.assertEqual(suggest_fields(text, ["程式設計", "C語言程式設計"], TODAY, use_model=True)["course"], "C語言程式設計")
            self.assertEqual(suggest_fields(text, ["程式設計"], TODAY, use_model=True)["course"], "程式設計")

    def test_hours_without_colons(self):
        for text, expected in (("1600-1800", " 16:00-18:00"), ("1010~1200", " 10:10-12:00"), ("2026-1231", "2026-1231"), ("1800-1600", "1800-1600"), ("0912-345678", "0912-345678"), ("1660-1800", "1660-1800")):
            self.assertEqual(spell_hours(text), expected)
        found = find_deadline("期中考 2027/1/6 1400-1600", TODAY)
        self.assertEqual((str(found["date"]), f"{found['time']:%H:%M}"), ("2027-01-06", "14:00"))

    def test_moved_dates_are_marked_but_not_chosen(self):
        head = "發布時間：2026-12-07 14:53:19\n"
        for text in ("統計期末報告原本為1/6（星期三）1400-1600改至1/4\n（星期一）1600-1800進行。", "期末考 2027/1/6 14:00 提前至 2027/1/4 16:00"):
            fields = deadline_fields(head + text, TODAY)
            self.assertEqual(fields["date"], "")
            self.assertEqual([(o["date"], o["time"], o["note"]) for o in fields["date_options"]], [("2027-01-06", "14:00", "原本"), ("2027-01-04", "16:00", "改期後")])
        plain = deadline_fields("初稿 2027/1/6 截止，完稿 2027/1/20 截止", TODAY)
        self.assertEqual([o["note"] for o in plain["date_options"]], ["", ""])

    def test_tomorrow_in_a_wrapped_sentence(self):
        head = "發布時間：2026-12-16 12:54:38\n"
        found = find_deadline(head + "請做一份投影片，明天助教會\n來聽你們報告，每組8-10分鐘。", TODAY)
        self.assertEqual((str(found["date"]), found["time"]), ("2026-12-17", None))
        self.assertIn("2026/12/16", found["basis"])
        self.assertIsNone(find_deadline(head + "明天天氣很冷，請多穿衣服。\n報告記得準備", TODAY)["date"])
        self.assertIn("需要公告日期", find_deadline("同學好\n明天助教會\n來聽你們報告", TODAY)["reason"])
