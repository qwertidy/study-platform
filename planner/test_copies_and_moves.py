"""Copying a task to later weeks, several tasks in one notice, and changing a plan before accepting it."""
from datetime import date, time, timedelta
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from .copy_tasks import next_title
from .models import AvailabilityRule, BusyBlock, Course, NoticeImport, PlanVersion, Step, StudyLog, Task
from .notice_split import split_rows

TODAY = date(2026, 12, 23)


class Base(TestCase):
    def setUp(self):
        User = get_user_model()
        self.a, self.b = User.objects.create(username="a"), User.objects.create(username="b")
        self.course = Course.objects.create(user=self.a, name="程式設計")
        self.midnight = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        self.task = Task.objects.create(user=self.a, course=self.course, title="作業三", instructions="上傳 zip", importance=3, deadline=self.midnight + timedelta(days=8, hours=23))
        self.client.force_login(self.a)


class CopyTests(Base):
    def setUp(self):
        super().setUp()
        self.first = Step.objects.create(user=self.a, task=self.task, title="讀題", minutes=30, order=1, status="done", remaining_minutes=0)
        self.second = Step.objects.create(user=self.a, task=self.task, title="寫程式", minutes=90, order=2, splittable=False)
        self.second.depends_on.add(self.first)
        StudyLog.objects.create(user=self.a, step=self.first, minutes=30)
        self.url = reverse("copy_task", args=[self.task.pk])

    def rows(self, weeks=2, every=1):
        page = self.client.get(self.url, {"weeks": weeks, "every": every})
        return [form.initial for form in page.context["rows"]]

    def post(self, rows):
        data = {"form-TOTAL_FORMS": len(rows), "form-INITIAL_FORMS": 0}
        for number, row in enumerate(rows):
            deadline = row["deadline"] and timezone.localtime(row["deadline"])
            data |= {f"form-{number}-title": row["title"], f"form-{number}-deadline_0": deadline.strftime("%Y-%m-%d") if deadline else "", f"form-{number}-deadline_1": deadline.strftime("%H:%M") if deadline else ""}
        return self.client.post(self.url, data, follow=True)

    def test_steps_are_copied_without_progress(self):
        rows = self.rows()
        self.assertEqual([(r["title"], r["deadline"] - self.task.deadline) for r in rows], [("作業四", timedelta(weeks=1)), ("作業五", timedelta(weeks=2))])
        self.assertContains(self.post(rows), "已新增 2 項課業")
        copy = Task.objects.get(title="作業四")
        self.assertEqual((copy.instructions, copy.importance, copy.completed), ("上傳 zip", 3, False))
        first, second = copy.steps.all()
        self.assertEqual((first.status, first.left, first.logs.count()), ("todo", 30, 0))
        self.assertEqual((second.splittable, list(second.depends_on.all())), (False, [first]))
        self.assertEqual(self.task.steps.count(), 2)

    def test_saving_twice_creates_nothing_new(self):
        rows = self.rows()
        self.post(rows)
        self.assertContains(self.post(rows), "相同名稱與期限")
        self.assertEqual(Task.objects.count(), 3)

    def test_every_other_week_and_without_a_number(self):
        Task.objects.update(title="讀書心得")
        row = self.rows(1, 2)[0]
        self.assertEqual(row["deadline"], self.task.deadline + timedelta(weeks=2))
        self.assertEqual(row["title"], f"讀書心得（{timezone.localtime(row['deadline']):%m/%d}）")
        Task.objects.update(deadline=None)
        self.assertEqual(self.rows(1), [{"title": "讀書心得（2）", "deadline": None}])

    def test_limits_and_ownership(self):
        self.assertIsNone(self.client.get(self.url, {"weeks": 17, "every": 1}).context["rows"])
        self.assertEqual(self.post([]).status_code, 200)
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.post([{"title": "x", "deadline": None}]).status_code, 404)
        self.assertEqual(Task.objects.count(), 1)


class RuleTests(SimpleTestCase):
    def split(self, text, base=None):
        return [(r["title"], r["kind"], r["date"], r["time"]) for r in split_rows(text, ["英文", "線性代數"], base, TODAY)]

    def test_titles_count_on(self):
        cases = {"作業三": "作業四", "作業九": "作業十", "第十九次習題": "第二十次習題", "HW 3": "HW 4", "2027 報告": None, "期末報告": None, "1/5 繳交": None}
        self.assertEqual({title: next_title(title, 1) for title in cases}, cases)

    def test_one_row_for_each_line(self):
        text = "作業三 截止：2027/1/5（二）23:59\n期末報告 2027/1/15（五）下午5:00前繳交\n公告日期：2026/12/20\n補考：2027/1/20 10:10"
        self.assertEqual(self.split(text), [("作業三", "assignment", date(2027, 1, 5), time(23, 59)), ("期末報告", "report", date(2027, 1, 15), time(17))])

    def test_title_on_the_line_above(self):
        text = "作業五\n繳交期限：2027年1月8日 23:59\n作業六\n繳交期限：2027年1月15日 24:00"
        self.assertEqual(self.split(text), [("作業五", "assignment", date(2027, 1, 8), time(23, 59)), ("作業六", "assignment", date(2027, 1, 16), time(0))])

    def test_a_time_is_not_borrowed_from_another_task(self):
        self.assertEqual(self.split("下週五晚上九點前交英文報告，下週三考線性代數", TODAY), [("英文報告", "report", date(2027, 1, 1), time(21)), ("線性代數", "exam", date(2026, 12, 30), None)])

    def test_unknown_dates_stay_empty(self):
        rows = split_rows("作業三 1/5 23:59\n作業四 下週二截止", [], None, TODAY)
        self.assertEqual([(r["date"], bool(r["reason"])) for r in rows], [(None, True), (None, True)])


class SplitTests(Base):
    def setUp(self):
        super().setUp()
        self.client.post(reverse("import_text"), {"text": "課程：網頁設計\n作業三 截止：2027/1/5 23:59\n作業四 截止：2027/1/12 23:59"})
        self.notice = NoticeImport.objects.get()
        self.url = reverse("split_task_import", args=[self.notice.pk])
        self.data = {"form-TOTAL_FORMS": 2, "form-INITIAL_FORMS": 2, "new_course": "網頁設計", "checked": "on"}
        for number, day in enumerate((5, 12)):
            self.data |= {f"form-{number}-{name}": value for name, value in {"include": "on", "title": f"作業{number}", "kind": "assignment", "deadline_0": f"2027-01-{day:02}", "deadline_1": "23:59"}.items()}

    def test_chosen_rows_become_tasks(self):
        self.assertContains(self.client.get(reverse("confirm_task_import", args=[self.notice.pk])), "2 筆不同的課業")
        page = self.client.get(self.url)
        self.assertEqual([form.initial["title"] for form in page.context["rows"]], ["作業三", "作業四"])
        self.client.post(self.url, self.data)
        self.assertEqual(list(Task.objects.filter(course__name="網頁設計").values_list("title", flat=True)), ["作業0", "作業1"])
        self.assertFalse(NoticeImport.objects.exists())
        self.assertEqual(self.client.post(self.url, self.data).status_code, 404)

    def test_left_out_rows_need_not_be_complete(self):
        del self.data["form-1-include"]
        self.data |= {"form-1-title": "", "form-1-deadline_1": ""}
        self.client.post(self.url, self.data)
        self.assertEqual(Task.objects.filter(course__name="網頁設計").count(), 1)

    def test_incomplete_input_creates_nothing(self):
        for change, message in (({"checked": ""}, "請對照公告確認後勾選"), ({"new_course": ""}, "沒有選擇課程"), ({"form-0-kind": ""}, "請選擇類型"), ({"form-0-include": "", "form-1-include": ""}, "至少勾選一筆")):
            self.assertContains(self.client.post(self.url, {**self.data, **change}), message)
        self.assertEqual(Task.objects.count(), 1)

    def test_other_users(self):
        foreign = Course.objects.create(user=self.b, name="別人的課")
        self.assertEqual(self.client.post(self.url, {**self.data, "form-0-course": foreign.pk}).status_code, 200)
        self.assertFalse(foreign.tasks.exists())
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_notice_with_one_task(self):
        self.client.post(reverse("import_text"), {"text": "下週五交報告"})
        notice = NoticeImport.objects.latest("pk")
        self.assertRedirects(self.client.get(reverse("split_task_import", args=[notice.pk])), reverse("confirm_task_import", args=[notice.pk]))


class MoveTests(Base):
    def setUp(self):
        super().setUp()
        for weekday in range(7):
            AvailabilityRule.objects.create(user=self.a, weekday=weekday, start=time(8), end=time(12))
        self.first = Step.objects.create(user=self.a, task=self.task, title="讀題", minutes=60, order=1)
        self.second = Step.objects.create(user=self.a, task=self.task, title="寫程式", minutes=60, order=2)
        self.second.depends_on.add(self.first)
        BusyBlock.objects.create(user=self.a, title="今天", start=self.midnight, end=self.midnight + timedelta(days=1))
        self.preview, self.accept = reverse("schedule_preview"), reverse("schedule_accept")
        self.client.get(self.preview)

    def at(self, day, hour):
        return self.midnight + timedelta(days=day, hours=hour)

    def move(self, step, start, target):
        return self.client.post(reverse("move_preview"), {"step": step.pk, "start": start.isoformat(), "date": f"{target:%Y-%m-%d}", "time": f"{target:%H:%M}"}, follow=True)

    def starts(self, step):
        plan = PlanVersion.objects.get(active=True)
        return [timezone.localtime(item.start) for item in plan.items.filter(step=step)]

    def test_moved_block_is_stored_on_acceptance(self):
        page = self.move(self.second, self.at(1, 9), self.at(3, 10))
        self.assertContains(page, "手動改期")
        self.assertFalse(PlanVersion.objects.exists())
        self.client.post(self.accept)
        self.assertEqual(self.starts(self.second), [self.at(3, 10), self.at(3, 10.5)])
        self.assertEqual(self.starts(self.first), [self.at(1, 8), self.at(1, 8.5)])
        self.assertEqual(PlanVersion.objects.get().source, "manual")
        self.assertNotIn("preview_moves", self.client.session)

    def test_a_block_can_be_moved_again_and_reset(self):
        self.move(self.second, self.at(1, 9), self.at(3, 10))
        self.move(self.second, self.at(3, 10), self.at(4, 8))
        self.client.post(reverse("move_preview"), {"action": "reset"})
        self.client.get(self.preview)
        self.client.post(self.accept)
        self.assertEqual(self.starts(self.second)[0], self.at(1, 9))

    def test_rules_still_apply(self):
        BusyBlock.objects.create(user=self.a, title="打工", start=self.at(2, 8), end=self.at(2, 10))
        for step, start, target, message in (
            (self.second, 9, self.at(2, 9), "打工"), (self.second, 9, self.at(1, 13), "不在可用時間內"), (self.second, 9, self.at(1, 8), "沒有改期"),
            (self.first, 8, self.at(3, 8), "前置步驟"), (self.second, 9, self.at(9, 8), "超過課業期限"), (self.second, 9, self.at(-1, 8), "過去"),
            (self.second, 11, self.at(3, 8), "找不到這個時段"),
        ):
            self.assertContains(self.move(step, self.at(1, start), target), message)
        self.assertNotIn("preview_moves", self.client.session)

    def test_changed_conditions_cancel_the_move(self):
        self.move(self.second, self.at(1, 9), self.at(3, 10))
        Step.objects.filter(pk=self.second.pk).update(status="done")
        self.assertContains(self.client.post(self.accept, follow=True), "手動改期已取消")
        self.assertFalse(PlanVersion.objects.exists())

    def test_new_busy_period_blocks_acceptance(self):
        self.move(self.second, self.at(1, 9), self.at(3, 10))
        BusyBlock.objects.create(user=self.a, title="打工", start=self.at(3, 10), end=self.at(3, 11))
        self.client.post(self.accept)
        self.assertFalse(PlanVersion.objects.exists())

    def test_opening_the_preview_again_starts_over(self):
        self.move(self.second, self.at(1, 9), self.at(3, 10))
        self.client.get(self.preview)
        self.assertNotIn("preview_moves", self.client.session)

    def test_bad_input(self):
        for data in ({}, {"step": "x", "start": "y"}, {"step": self.second.pk, "start": self.at(1, 9).isoformat(), "date": "", "time": ""}):
            self.assertContains(self.client.post(reverse("move_preview"), data, follow=True), "請填寫新的日期和時間")

    def test_todays_own_limit(self):
        from .models import DailyOverride
        from .preview_moves import move_error
        now = self.at(0, 7)
        BusyBlock.objects.all().delete()
        slot = {"step": self.first, "start": self.at(1, 8), "end": self.at(1, 9), "locked": False, "log": None}
        moved = {**slot, "start": self.at(0, 9), "end": self.at(0, 10)}
        for minutes, message in ((30, "超過你設定的今天可用時間"), (60, "")):
            limit = DailyOverride(user=self.a, date=now.date(), available_minutes=minutes, set_at=now)
            self.assertEqual(move_error(self.a, [slot], [moved], self.first.pk, moved["start"], [], limit, now), message)
