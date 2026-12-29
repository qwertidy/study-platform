"""Changing a step draft in words, and changing time with one sentence."""
from datetime import date, datetime, time, timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from .local_ai import REVISE_VERSION, DraftError, revise_step_draft
from .models import AIDraftLog, AvailabilityRule, BusyBlock, Course, ExtraAvailability, RecurringBusyBlock, RecurringBusyException, Task
from .time_sentence import read_range, read_sentence, split_by_rules, to_rows, weekly_days

THURSDAY = date(2026, 12, 24)
OFF = DraftError("x", "connection")


def step(title, minutes=60, after=0):
    return {"title": title, "detail": "", "result_check": "", "minutes": minutes, "depends_on": after}


class ReviseDraftTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("a", password="x")
        self.client.force_login(self.user)
        self.task = Task.objects.create(user=self.user, course=Course.objects.create(user=self.user, name="演算法"), title="報告", deadline=timezone.now() + timedelta(days=5))
        self.url = reverse("ai_step_draft", args=[self.task.pk])
        with patch("planner.views.generate_step_draft", return_value=[step("甲"), step("乙", after=1), step("丙", after=2)]):
            self.client.post(self.url, {"action": "generate"})

    def data(self, rows, action, **extra):
        data = {"action": action, "draft-TOTAL_FORMS": len(rows), "draft-INITIAL_FORMS": 3, **extra}
        for index, row in enumerate(rows):
            data.update({f"draft-{index}-{key}": value for key, value in row.items()})
        return data

    def revise(self, rows, wish="拆細一點", **answer):
        with patch("planner.views.revise_step_draft", **answer) as model:
            page = self.client.post(self.url, self.data(rows, "revise", wish=wish), follow=True)
        return page, model

    ROWS = [{"title": "甲改", "minutes": 45}, {"title": "乙", "minutes": 60, "depends_on": [1], "DELETE": "on"}, {"title": "丙", "minutes": 60, "depends_on": [2]}]

    def test_revision_starts_from_the_page_and_can_be_undone(self):
        page, model = self.revise(self.ROWS, return_value=[step("甲一", 30), step("甲二", 30, 1), step("丙", 60, 2)])
        sent = model.call_args.args
        self.assertEqual([(s["title"], s["minutes"], s["depends_on"]) for s in sent[1]], [("甲改", 45, []), ("丙", 60, [1])])
        self.assertEqual(sent[2], "拆細一點")
        self.assertContains(page, "原本 2 步共 1 小時 45 分，現在 3 步共 2 小時")
        self.assertContains(page, "甲二")
        self.assertEqual(self.task.steps.count(), 0)
        page = self.client.post(self.url, {"action": "undo"}, follow=True)
        self.assertContains(page, "甲改")
        self.assertNotContains(page, "甲二")
        self.assertNotContains(page, "恢復修改前的草案")

    def test_steps_above_the_wished_limit_are_named(self):
        page, _ = self.revise(self.ROWS, "每步不要超過一小時", return_value=[step("甲", 60), step("乙", 120, 1)])
        self.assertContains(page, "第 2 步仍超過 1 小時")

    def test_unchanged_step_keeps_its_description(self):
        kept = step("甲") | {"detail": "讀第一章", "depends_on": []}
        with patch("planner.local_ai.ask_model", return_value={"steps": [step("甲"), step("乙", after=1)]}) as model:
            self.assertEqual([s["detail"] for s in revise_step_draft(self.task, [kept], "加一步")], ["讀第一章", ""])
        self.assertIn("讀第一章", model.call_args.args[0])

    def test_saving_a_revision_counts_it_apart_from_first_drafts(self):
        self.revise(self.ROWS, return_value=[step("甲一"), step("甲二", after=1), step("丙", after=2)])
        self.client.post(self.url, self.data([{"title": "甲一", "minutes": 60}, {"title": "甲二", "minutes": 60, "depends_on": [1]}, {"title": "丙", "minutes": 30, "depends_on": [2]}], "save"))
        self.assertEqual([s.title for s in self.task.steps.all()], ["甲一", "甲二", "丙"])
        log = AIDraftLog.objects.get(prompt_version=REVISE_VERSION)
        self.assertEqual((log.saved, log.kept, log.edited), (True, 2, 1))
        self.assertFalse(AIDraftLog.objects.exclude(prompt_version=REVISE_VERSION).get().saved)

    def test_failure_or_missing_wish_keeps_the_page(self):
        for wish, answer, message in (("", {}, "請先寫出想怎麼修改"), ("拆細", {"side_effect": OFF}, "x")):
            page, _ = self.revise(self.ROWS, wish, **answer)
            self.assertContains(page, "甲改")
            self.assertContains(page, message)
        page, model = self.revise([{"title": "", "minutes": 45}, *self.ROWS[1:]])
        self.assertContains(page, "請先修正草案")
        model.assert_not_called()

    def test_model_answer_is_checked(self):
        with patch("planner.local_ai.ask_model", return_value={"steps": [step("甲", after=3)]}), self.assertRaises(DraftError):
            revise_step_draft(self.task, [step("甲") | {"depends_on": []}], "拆細")


class SentenceRuleTests(SimpleTestCase):
    def test_times(self):
        for text, start, end in (
            ("晚上六點到十點", time(18), time(22)), ("早上九點到下午三點", time(9), time(15)), ("18:00-20:00", time(18), time(20)), ("1600-1800", time(16), time(18)),
            ("晚上十點到十二點", time(22), time(23, 59)), ("中午十二點到一點", time(12), time(13)), ("上午十一點到兩點", time(11), time(14)), ("整天", time(0), time(23, 59)),
            ("六點到十點", None, None), ("晚上十一點到一點", time(23), None), ("晚上八點前", None, time(20)), ("晚上", None, None),
        ):
            with self.subTest(text):
                self.assertEqual(read_range(text)[:2], (start, end))
                self.assertEqual(bool(read_range(text)[2]), not (start and end))

    def test_weekdays(self):
        for text, days in (("每週一、三、五", [0, 2, 4]), ("每週一到週五", [0, 1, 2, 3, 4]), ("每星期二和星期四", [1, 3]), ("平日", [0, 1, 2, 3, 4]), ("每週三晚上", [2]), ("週三", [])):
            with self.subTest(text):
                self.assertEqual(weekly_days(text), days)

    def rows(self, text):
        return [(r["kind"], r["title"], r["date"] or r["weekday"], r["start"], r["end"]) for r in to_rows(split_by_rules(text), THURSDAY, [])]

    def test_rules_alone_read_plain_sentences(self):
        self.assertEqual(self.rows("週三晚上六點到十點要打工，這週六下午兩點到五點可以多讀書"), [("busy", "打工", "2026-12-30", "18:00", "22:00"), ("extra", "", "2026-12-26", "14:00", "17:00")])
        self.assertEqual(self.rows("明天下午兩點到四點看牙醫，晚上七點開始可以讀書兩小時"), [("busy", "看牙醫", "2026-12-25", "14:00", "16:00"), ("extra", "", "2026-12-25", "19:00", "21:00")])
        self.assertEqual(self.rows("每週一、三晚上七點到九點要補習"), [("weekly_busy", "補習", 0, "19:00", "21:00"), ("weekly_busy", "補習", 2, "19:00", "21:00")])

    def test_unclear_parts_stay_empty(self):
        row = to_rows(split_by_rules("週四六點到十點要打工"), THURSDAY, [])[0]
        self.assertEqual((row["date"], row["start"], row["end"]), ("", "", ""))
        self.assertEqual(len(row["notes"]), 2)

    def model(self, text, *items):
        keys = ("kind", "title", "day", "time")
        with patch("planner.time_sentence.ask_model", return_value={"items": [dict(zip(keys, item)) for item in items]}):
            return read_sentence(text, THURSDAY)

    def test_model_only_splits_and_its_wording_must_be_in_the_sentence(self):
        found = self.model("週三晚上六點到十點打工", ("busy", "打工", "週三", "晚上六點到十點"))
        self.assertEqual((found["by"], found["rows"][0]["date"], found["rows"][0]["end"], found["missed"]), ("model", "2026-12-30", "22:00", []))
        self.assertEqual(self.model("週三晚上六點到十點打工", ("busy", "打工", "週三晚上", "六點到十點"))["rows"][0]["start"], "18:00")
        invented = self.model("週三打工", ("busy", "打工", "2027/1/9", "晚上六點到十點"))
        self.assertEqual((invented["rows"][0]["date"], invented["rows"][0]["start"]), ("2026-12-30", ""))
        self.assertEqual(self.model("每週三晚上六點到十點打工", ("busy", "打工", "每週三", "晚上六點到十點"))["rows"][0]["kind"], "weekly_busy")

    def test_cancelled_period_and_split_wording_are_read_by_rules(self):
        rule = RecurringBusyBlock(pk=7, title="打工", weekday=4, start=time(18), end=time(22), start_date=date(2026, 9, 1))
        answer = {"items": [{"kind": "extra", "title": "讀書", "day": "這週五", "time": ""}]}
        with patch("planner.time_sentence.ask_model", return_value=answer):
            row = read_sentence("這週五不用打工", THURSDAY, [rule])["rows"][0]
        self.assertEqual((row["kind"], row["rule"], row["notes"]), ("cancel", 7, []))
        row = self.model("後天早上九點考多益到十二點", ("busy", "考多益", "後天", "早上九點到十二點"))["rows"][0]
        self.assertEqual((row["date"], row["start"], row["end"]), ("2026-12-26", "09:00", "12:00"))

    def test_part_the_model_left_out_is_pointed_out(self):
        found = self.model("週三晚上六點到十點打工，週六下午兩點到五點看展", ("busy", "打工", "週三", "晚上六點到十點"))
        self.assertEqual(len(found["missed"]), 1)
        self.assertIn("下午兩點到五點", found["missed"][0])


class SentencePageTests(TestCase):
    def setUp(self):
        self.a, self.b = (get_user_model().objects.create_user(name, password="x") for name in "ab")
        self.client.force_login(self.a)
        self.url = reverse("time_sentence")
        self.day = timezone.localdate() + timedelta(days=3)

    def read(self, text):
        with patch("planner.time_sentence.ask_model", side_effect=OFF):
            return self.client.post(self.url, {"text": text}, follow=True)

    def save(self, *rows, **extra):
        data = {"change-TOTAL_FORMS": len(rows), "change-INITIAL_FORMS": len(rows), **extra}
        for index, row in enumerate(rows):
            data.update({f"change-{index}-{key}": value for key, value in row.items()})
        return self.client.post(self.url, data)

    def test_nothing_is_stored_before_confirming_and_every_kind_can_be_saved(self):
        rule = RecurringBusyBlock.objects.create(user=self.a, title="打工", weekday=self.day.weekday(), start=time(18), end=time(20))
        page = self.read(f"{self.day:%Y/%m/%d} 不用打工，大後天下午兩點到五點可以多讀書")
        self.assertContains(page, "本地 AI 沒有回應")
        self.assertEqual([row["rule"] for row in page.context["found"]["rows"]], [rule.pk, ""])
        self.assertFalse(ExtraAvailability.objects.exists() or RecurringBusyException.objects.exists())
        answer = self.save(
            {"kind": "cancel", "rule": rule.pk, "date": self.day}, {"kind": "extra", "date": self.day, "start": "14:00", "end": "17:00"},
            {"kind": "busy", "title": "看牙醫", "date": self.day, "start": "09:00", "end": "10:00"}, {"kind": "weekly_busy", "title": "補習", "weekday": 0, "start": "19:00", "end": "21:00"},
            {"kind": "weekly_study", "weekday": 1, "start": "19:00", "end": "21:00"}, {"kind": "busy", "title": "", "DELETE": "on"}, preview="1",
        )
        self.assertRedirects(answer, reverse("schedule_preview"))
        self.assertEqual(rule.exceptions.get().date, self.day)
        self.assertEqual(timezone.localtime(ExtraAvailability.objects.get(user=self.a).start), timezone.make_aware(datetime.combine(self.day, time(14))))
        self.assertEqual((BusyBlock.objects.get().title, RecurringBusyBlock.objects.filter(title="補習").count(), AvailabilityRule.objects.get().weekday), ("看牙醫", 1, 1))
        self.assertEqual(self.save({"kind": "busy"}).status_code, 200)  # sent twice: nothing is waiting any more
        self.assertEqual(BusyBlock.objects.count(), 1)

    def test_missing_or_wrong_values_are_reported(self):
        self.read("明天下午兩點到四點看牙醫")
        for row, message in (
            ({"kind": "busy", "title": "看牙醫", "date": self.day, "start": "14:00"}, "請填寫這一欄"), ({"kind": "extra", "date": self.day, "start": "14:00", "end": "13:00"}, "結束時間必須晚於開始時間"),
            ({"kind": "extra", "date": "2020-01-01", "start": "14:00", "end": "15:00"}, "已經過去"), ({"kind": "cancel", "date": self.day}, "請選擇"), ({"kind": "busy", "DELETE": "on"}, "請至少保留一項"),
        ):
            with self.subTest(message):
                self.assertContains(self.save(row), message)
        self.assertFalse(BusyBlock.objects.exists() or ExtraAvailability.objects.exists())

    def test_other_users_rule_cannot_be_cancelled(self):
        rule = RecurringBusyBlock.objects.create(user=self.b, title="打工", weekday=self.day.weekday(), start=time(18), end=time(20))
        self.assertNotContains(self.read("明天不用打工"), "打工（")
        self.assertEqual(self.save({"kind": "cancel", "rule": rule.pk, "date": self.day}).status_code, 200)
        self.assertFalse(RecurringBusyException.objects.exists())

    def test_sentence_without_a_time_and_discarding(self):
        self.assertContains(self.read("你好"), "看不出要調整哪一段時間")
        self.read("明天下午兩點到四點看牙醫")
        self.save(discard="1")
        self.assertNotContains(self.client.get(self.url), "看牙醫\"")
        self.assertContains(self.client.get(reverse("time_settings")), "整理時間")
