"""Mistakes found on 2026-12-24 by checking each feature against answers written beforehand."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase
from .local_ai import revise_step_draft
from .notices import find_deadline, guess_kind, suggest_fields
from .study_ai import answer_question
from .time_sentence import read_sentence, split_by_rules, to_rows, written
from .web_reading import Passage, search_words, without_formulas

THURSDAY = date(2026, 12, 24)


def step(title, minutes, after=0):
    return {"title": title, "detail": "", "result_check": "", "minutes": minutes, "depends_on": after}


class NoticeAccuracyTests(SimpleTestCase):
    def test_month_and_day_in_chinese_numerals(self):
        found = find_deadline("心得一月十日晚上十一點前上傳", THURSDAY, THURSDAY)
        self.assertEqual((found["date"], found["time"].hour), (date(2027, 1, 10), 23))
        self.assertEqual(find_deadline("十二月三十日早上十點口試", THURSDAY, THURSDAY)["date"], date(2026, 12, 30))

    def test_make_up_exam_has_its_own_date(self):
        self.assertEqual(find_deadline("期中補考\n考試時間：2027/1/6（三）09:10", THURSDAY)["date"], date(2027, 1, 6))
        self.assertEqual(find_deadline("期中補考\n考試時間：2027/1/9（日）13:10", THURSDAY)["reason"], "日期和星期幾不一致")
        self.assertIsNone(find_deadline("課程：法文\n補考日期：2027/1/6（三）09:10", THURSDAY)["date"])

    def test_kinds(self):
        self.assertEqual((guess_kind("小論文"), guess_kind("專題口試")), ("report", "exam"))

    def test_model_does_not_replace_a_good_title_or_name_a_place_as_course(self):
        with patch("planner.notices.ask_model", return_value={"course": "工程五館", "title": "完成指令練習 1-10 題", "kind": "assignment"}):
            fields = suggest_fields("第三次作業公告\n完成指令練習 1-10 題\n地點：工程五館", [], THURSDAY, use_model=True)
        self.assertEqual((fields["course"], fields["title"]), ("", "第三次作業公告"))


class SentenceAccuracyTests(SimpleTestCase):
    def rows(self, text):
        return [(r["date"], r["start"], r["end"]) for r in to_rows(split_by_rules(text), THURSDAY, [])]

    def test_time_in_the_next_clause(self):
        self.assertEqual(self.rows("週六早上要搬家，九點到十一點半"), [("2026-12-26", "09:00", "11:30")])
        self.assertEqual(self.rows("下週三下午三點開始社團成發，大概三小時"), [("2026-12-30", "15:00", "18:00")])
        self.assertEqual(self.rows("明天早上看牙醫，下午三點打工"), [("2026-12-25", "", ""), ("2026-12-25", "15:00", "")])

    def test_time_put_together_by_the_model(self):
        self.assertTrue(written("早上九點到十一點半", "週六早上要搬家，九點到十一點半"))
        self.assertFalse(written("早上三點", "早上看牙醫，下午三點打工"))

    def test_afternoon_that_the_model_left_out(self):
        item = {"kind": "extra", "title": "讀書", "day": "明天", "time": "三點到六點"}
        with patch("planner.time_sentence.ask_model", return_value={"items": [item]}):
            found = read_sentence("明天下午可以讀書，三點到六點", THURSDAY)
        self.assertEqual((found["rows"][0]["start"], found["rows"][0]["end"], found["rows"][0]["notes"], found["missed"]), ("15:00", "18:00", [], []))
        item = {"kind": "busy", "title": "聚餐", "day": "下週五", "time": "晚上七點"}
        with patch("planner.time_sentence.ask_model", return_value={"items": [item, item]}):
            rows = read_sentence("下週五晚上七點開始聚餐，差不多兩小時", THURSDAY)["rows"]
        self.assertEqual([(row["start"], row["end"]) for row in rows], [("19:00", "21:00")])

    def test_day_that_the_model_copied_wrongly(self):
        item = {"kind": "extra", "title": "讀書", "day": "這週下午", "time": "一點到六點"}
        with patch("planner.time_sentence.ask_model", return_value={"items": [item]}):
            row = read_sentence("這週日下午一點到六點可以念書", THURSDAY)["rows"][0]
        self.assertEqual((row["date"], row["start"], row["end"]), ("2026-12-27", "13:00", "18:00"))


class DraftAccuracyTests(SimpleTestCase):
    task = SimpleNamespace(pk=1, title="報告", instructions="", course=SimpleNamespace(name="文學"))

    def revise(self, wish):
        old = [{**step("閱讀", 75), "depends_on": []}, {**step("撰寫", 90), "depends_on": [1]}]
        with patch("planner.local_ai.ask_model", return_value={"steps": [step("閱讀", 45), step("整理", 15, 1), step("撰寫", 90, 2)]}):
            return [(s["title"], s["minutes"], s["depends_on"]) for s in revise_step_draft(self.task, old, wish)]

    def test_step_nobody_asked_for_is_dropped(self):
        self.assertEqual(self.revise("把第一步改成 45 分鐘"), [("閱讀", 45, 0), ("撰寫", 90, 1)])
        self.assertEqual(len(self.revise("中間加一步整理")), 3)


class FormulaAccuracyTests(SimpleTestCase):
    def test_flattened_formulas_are_not_shown(self):
        self.assertEqual(without_formulas("此時：limx→cf(x)g(x)=limx→cf′(x)g′(x)。"), "此時：（公式請看原網頁）。")
        for text in ("時間複雜度為 O(n log n)，優於 O(n2)。", "一公升水有 1000 毫升（mL）。"):
            self.assertEqual(without_formulas(text), text)

    def test_formula_of_the_model_is_dropped(self):
        passage = Passage("歐姆定律說明電壓與電流成正比，電阻定義為電壓除以電流。", "歐姆定律", "https://zh.wikipedia.org/", "維基百科")
        texts = ["歐姆定律說明電壓與電流成正比。", "歐姆定律的電阻定義為電壓除以電流，R=VI。"]
        with patch("planner.study_ai.ask_model", side_effect=[{"found": True, "sentences": [{"text": t, "source": 1} for t in texts]}, {"answers_question": True}]):
            self.assertEqual([s["text"] for s in answer_question("歐姆定律是什麼", [passage])], texts[:1])

    def test_split_name_is_joined(self):
        with patch("planner.web_reading.ask_model", return_value={"words": ["堆積", "排序"]}):
            self.assertEqual(search_words("堆積排序怎麼運作", SimpleNamespace(name="資料結構")), ["堆積排序", "堆積"])
