from datetime import datetime, time, timedelta, timezone as dt_timezone
from io import BytesIO
import json
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from .models import Course, Task, Step, AvailabilityRule, BusyBlock, PlanVersion, ScheduleItem
from .scheduling import build_preview
from .presentation import deadline_status, merge_slots, readable_text
from .local_ai import DraftError, generate_step_draft, validate_draft

class OwnershipTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.a = User.objects.create_user("a", password="test-pass-123")
        self.b = User.objects.create_user("b", password="test-pass-123")
        self.course = Course.objects.create(user=self.a, name="程式設計")
        self.task = Task.objects.create(user=self.a, course=self.course, title="作業三", deadline=timezone.now()+timedelta(days=2))

    def test_another_user_cannot_read_or_edit_task(self):
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(reverse("task_detail", args=[self.task.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("edit_task", args=[self.task.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("delete_task", args=[self.task.pk])).status_code, 404)

    def test_another_user_cannot_assign_foreign_course(self):
        self.client.force_login(self.b)
        data = {"course": self.course.pk, "kind": "assignment", "title": "越權", "instructions": "", "deadline_0": "2026-12-31", "deadline_1": "23:00", "importance": 2}
        self.assertEqual(self.client.post(reverse("add_task"), data).status_code, 200)
        self.assertFalse(Task.objects.filter(title="越權").exists())

    def test_entry_shows_login_and_registration_option(self):
        response = self.client.get("/", follow=True)
        self.assertContains(response, "登入")
        self.assertContains(response, "建立帳號")
        self.assertEqual(response.request["PATH_INFO"], "/accounts/login/")

    def test_logout_returns_to_our_login_page(self):
        self.client.force_login(self.a)
        response = self.client.post(reverse("logout"), follow=True)
        self.assertEqual(response.request["PATH_INFO"], "/accounts/login/")
        self.assertContains(response, "建立帳號")

    def test_steps_can_be_added_and_cycle_is_rejected(self):
        self.client.force_login(self.a)
        base = {"detail": "", "result_check": "完成測試", "minutes": 60, "order": 1, "status": "todo"}
        response = self.client.post(reverse("add_step", args=[self.task.pk]), {**base, "title": "釐清規格"})
        self.assertEqual(response.status_code, 302)
        first = Step.objects.get(title="釐清規格")
        response = self.client.post(reverse("add_step", args=[self.task.pk]), {**base, "title": "寫程式", "order": 2, "depends_on": [first.pk]})
        self.assertEqual(response.status_code, 302)
        second = Step.objects.get(title="寫程式")
        self.assertTrue(second.depends_on.filter(pk=first.pk).exists())
        response = self.client.post(reverse("edit_step", args=[self.task.pk, first.pk]), {**base, "title": "釐清規格", "depends_on": [second.pk]})
        self.assertContains(response, "前置條件會形成循環")
        self.assertFalse(first.depends_on.exists())

    def test_other_user_cannot_edit_step(self):
        step = Step.objects.create(user=self.a, task=self.task, title="釐清規格")
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(reverse("edit_step", args=[self.task.pk, step.pk])).status_code, 404)

    def test_time_settings_validate_order_and_isolate_users(self):
        self.client.force_login(self.a)
        invalid = self.client.post(reverse("add_availability"), {"weekdays": [1], "start": "21:00", "end": "19:00"})
        self.assertContains(invalid, "結束時間必須晚於開始時間")
        self.assertFalse(AvailabilityRule.objects.exists())
        valid = self.client.post(reverse("add_availability"), {"weekdays": [1], "start": "19:00", "end": "21:00"})
        self.assertEqual(valid.status_code, 302)
        rule = AvailabilityRule.objects.get()
        self.client.force_login(self.b)
        self.assertNotContains(self.client.get(reverse("time_settings")), "19:00")
        self.assertEqual(self.client.get(reverse("edit_availability", args=[rule.pk])).status_code, 404)

    def test_busy_block_requires_end_after_start(self):
        self.client.force_login(self.a)
        data = {"title": "打工", "start_0": "2026-12-10", "start_1": "19:00", "end_0": "2026-12-10", "end_1": "18:00"}
        self.assertContains(self.client.post(reverse("add_busy"), data), "結束時間必須晚於開始時間")
        self.assertFalse(BusyBlock.objects.exists())

    def test_busy_block_edit_prefills_dates(self):
        self.client.force_login(self.a)
        self.client.post(reverse("add_busy"), {"title": "打工", "start_0": "2026-12-10", "start_1": "18:00", "end_0": "2026-12-10", "end_1": "20:00"})
        block = BusyBlock.objects.get()
        response = self.client.get(reverse("edit_busy", args=[block.pk]))
        self.assertContains(response, 'name="start_0" value="2026-12-10"')
        self.assertContains(response, 'name="end_0" value="2026-12-10"')

    def test_schedule_respects_dependencies_and_busy_time(self):
        now = timezone.make_aware(datetime(2026, 12, 8, 18, 0))
        self.task.deadline = now + timedelta(days=2)
        self.task.save()
        first = Step.objects.create(user=self.a, task=self.task, title="讀規格", minutes=30)
        second = Step.objects.create(user=self.a, task=self.task, title="寫程式", minutes=30)
        second.depends_on.add(first)
        AvailabilityRule.objects.create(user=self.a, weekday=1, start=time(19), end=time(21))
        BusyBlock.objects.create(user=self.a, title="打工", start=now+timedelta(hours=1), end=now+timedelta(hours=1, minutes=30))
        items, missing = build_preview(self.a, now=now)
        self.assertFalse(missing)
        self.assertEqual([x["step"].pk for x in items], [first.pk, second.pk])
        self.assertEqual(items[0]["start"].hour, 19)
        self.assertEqual(items[0]["start"].minute, 30)
        self.assertGreaterEqual(items[1]["start"], items[0]["end"])

    def test_accept_preview_creates_one_active_version(self):
        future = timezone.localtime(timezone.now()) + timedelta(days=1)
        self.task.deadline = future + timedelta(days=3)
        self.task.save()
        Step.objects.create(user=self.a, task=self.task, title="讀規格", minutes=30)
        AvailabilityRule.objects.create(user=self.a, weekday=future.weekday(), start=time(19), end=time(21))
        self.client.force_login(self.a)
        self.assertEqual(self.client.get(reverse("schedule_preview")).status_code, 200)
        self.assertEqual(self.client.post(reverse("schedule_accept")).status_code, 302)
        self.assertEqual(PlanVersion.objects.filter(user=self.a, active=True).count(), 1)
        self.assertEqual(self.client.post(reverse("schedule_accept")).status_code, 302)
        self.assertEqual(PlanVersion.objects.filter(user=self.a).count(), 1)

    def test_manual_move_rejects_busy_conflict_and_preserves_lock(self):
        local_day = timezone.localdate() + timedelta(days=1)
        start = timezone.make_aware(datetime.combine(local_day, time(19)))
        self.task.deadline = start + timedelta(days=2)
        self.task.save()
        step = Step.objects.create(user=self.a, task=self.task, title="讀規格", minutes=30)
        AvailabilityRule.objects.create(user=self.a, weekday=local_day.weekday(), start=time(19), end=time(21))
        plan = PlanVersion.objects.create(user=self.a, active=True)
        item = ScheduleItem.objects.create(plan=plan, step=step, start=start, end=start+timedelta(minutes=30))
        BusyBlock.objects.create(user=self.a, title="打工", start=start+timedelta(minutes=30), end=start+timedelta(hours=1))
        self.client.force_login(self.a)
        url = reverse("schedule_item_edit", args=[item.pk])
        blocked = self.client.post(url, {"start_0": local_day.isoformat(), "start_1": "19:30"})
        self.assertContains(blocked, "已有忙碌行程")
        item.refresh_from_db()
        self.assertEqual(item.start, start)
        allowed = self.client.post(url, {"start_0": local_day.isoformat(), "start_1": "20:00", "locked": "on"})
        self.assertEqual(allowed.status_code, 302)
        item.refresh_from_db()
        self.assertTrue(item.locked)
        self.assertEqual(timezone.localtime(item.start).hour, 20)
        preview, _ = build_preview(self.a)
        self.assertTrue(any(x["locked"] and x["start"] == item.start for x in preview))

    def test_manual_add_only_uses_free_time(self):
        local_day = timezone.localdate() + timedelta(days=1)
        start = timezone.make_aware(datetime.combine(local_day, time(19)))
        self.task.deadline = start + timedelta(days=2)
        self.task.save()
        step = Step.objects.create(user=self.a, task=self.task, title="讀規格", minutes=60)
        AvailabilityRule.objects.create(user=self.a, weekday=local_day.weekday(), start=time(19), end=time(21))
        PlanVersion.objects.create(user=self.a, active=True)
        self.client.force_login(self.a)
        url = reverse("schedule_item_add")
        data = {"step": step.pk, "start_0": local_day.isoformat(), "start_1": "19:00"}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(ScheduleItem.objects.count(), 1)
        self.assertContains(self.client.post(url, data), "與其他讀書安排重疊")
        self.assertEqual(ScheduleItem.objects.count(), 1)
        self.assertContains(self.client.get(reverse("schedule_current")), "讀規格")

    def test_calendar_shows_only_own_events_and_edit_links(self):
        start = timezone.now() + timedelta(days=1)
        step = Step.objects.create(user=self.a, task=self.task, title="讀規格", minutes=30)
        plan = PlanVersion.objects.create(user=self.a, active=True)
        item = ScheduleItem.objects.create(plan=plan, step=step, start=start, end=start + timedelta(minutes=30))
        own_block = BusyBlock.objects.create(user=self.a, title="打工", start=start + timedelta(hours=1), end=start + timedelta(hours=2))
        BusyBlock.objects.create(user=self.b, title="別人的私人行程", start=start, end=start + timedelta(hours=1))
        self.client.force_login(self.a)
        response = self.client.get(reverse("schedule_current"))
        self.assertContains(response, reverse("schedule_item_edit", args=[item.pk]))
        self.assertContains(response, reverse("edit_busy", args=[own_block.pk]))
        titles = [event["title"] for event in response.context["events"]]
        self.assertIn("忙碌｜打工", titles)
        self.assertNotIn("忙碌｜別人的私人行程", titles)
        self.assertContains(response, "fullcalendar.global.js")
        self.assertContains(response, "fullcalendar-monarch.global.js")
        self.assertContains(response, "fullcalendar-monarch.css")

    def test_selected_calendar_time_prefills_new_forms(self):
        PlanVersion.objects.create(user=self.a, active=True)
        self.client.force_login(self.a)
        busy = self.client.get(reverse("add_busy"), {"start": "2026-12-24T18:00", "end": "2026-12-24T20:30"})
        self.assertEqual(timezone.localtime(busy.context["form"].initial["start"]).hour, 18)
        self.assertEqual(timezone.localtime(busy.context["form"].initial["end"]).hour, 20)
        self.assertContains(busy, 'value="2026-12-24"', count=2)
        self.assertContains(busy, 'value="18:00"')
        study = self.client.get(reverse("schedule_item_add"), {"start": "2026-12-24T19:30"})
        self.assertEqual(timezone.localtime(study.context["form"].initial["start"]).minute, 30)
        self.assertContains(study, 'value="19:30"')

    def test_ai_draft_requires_confirmation_and_saves_dependencies(self):
        self.client.force_login(self.a)
        url = reverse("ai_step_draft", args=[self.task.pk])
        draft = [
            {"title": "讀規格", "detail": "列出需求", "result_check": "需求表", "minutes": 30, "depends_on": 0},
            {"title": "寫程式", "detail": "完成功能", "result_check": "程式檔", "minutes": 60, "depends_on": 1},
        ]
        with patch("planner.views.generate_step_draft", return_value=draft):
            self.assertEqual(self.client.post(url, {"action": "generate"}).status_code, 302)
        self.assertEqual(Step.objects.filter(task=self.task).count(), 0)
        self.assertContains(self.client.get(url), "讀規格")
        data = {"action": "save", "draft-TOTAL_FORMS": "2", "draft-INITIAL_FORMS": "2", "draft-MIN_NUM_FORMS": "0", "draft-MAX_NUM_FORMS": "8"}
        for index, row in enumerate(draft):
            for field, value in row.items():
                data[f"draft-{index}-{field}"] = value or []
        self.assertEqual(self.client.post(url, data).status_code, 302)
        steps = list(Step.objects.filter(task=self.task))
        self.assertEqual(len(steps), 2)
        self.assertEqual(list(steps[1].depends_on.all()), [steps[0]])
        self.assertEqual(self.client.post(url, data).status_code, 200)
        self.assertEqual(Step.objects.filter(task=self.task).count(), 2)

    def test_ai_draft_rejects_invalid_dependency_and_foreign_task(self):
        with self.assertRaises(DraftError):
            validate_draft({"steps": [{"title": "A", "minutes": 30, "depends_on": 1}]})
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(reverse("ai_step_draft", args=[self.task.pk])).status_code, 404)

    def test_local_ai_uses_selected_model_and_validates_response(self):
        draft = {"steps": [{"title": "讀規格", "detail": "整理要求", "result_check": "需求表", "minutes": 45, "depends_on": 0}]}
        response = BytesIO(json.dumps({"response": json.dumps(draft)}).encode())
        with patch.dict("os.environ", {"OLLAMA_MODEL": "gemma4:e2b"}), patch("planner.local_ai.request.urlopen", return_value=response) as call:
            steps = generate_step_draft(self.task)
        self.assertEqual(steps[0]["minutes"], 45)
        sent = json.loads(call.call_args.args[0].data)
        self.assertEqual(sent["model"], "gemma4:e2b")
        self.assertFalse(sent["stream"])

    def test_duplicate_course_name_shows_error(self):
        self.client.force_login(self.a)
        response = self.client.post(reverse("add_course"), {"name": "程式設計", "color": "#112233"})
        self.assertContains(response, "同名的課程")
        self.client.force_login(self.b)
        self.assertEqual(self.client.post(reverse("add_course"), {"name": "程式設計", "color": "#112233"}).status_code, 302)

    def test_add_study_link_accepts_date_only(self):
        PlanVersion.objects.create(user=self.a, active=True)
        self.client.force_login(self.a)
        self.assertContains(self.client.get(reverse("schedule_item_add"), {"date": "2026-12-24"}), 'value="19:00"')
        self.assertEqual(self.client.get(reverse("schedule_item_add"), {"date": "bad"}).status_code, 200)

    def test_calendar_events_carry_course_color(self):
        self.course.color = "#ffe06b"
        self.course.save()
        start = timezone.now() + timedelta(days=1)
        step = Step.objects.create(user=self.a, task=self.task, title="讀規格", minutes=30)
        plan = PlanVersion.objects.create(user=self.a, active=True)
        ScheduleItem.objects.create(plan=plan, step=step, start=start, end=start + timedelta(minutes=30))
        self.client.force_login(self.a)
        event = self.client.get(reverse("schedule_current")).context["events"][0]
        self.assertEqual((event["color"], event["contrastColor"]), ("#ffe06b", "#16241f"))

    def test_dashboard_shows_today_and_only_own_data(self):
        now = timezone.now()
        step = Step.objects.create(user=self.a, task=self.task, title="讀規格", minutes=60)
        Step.objects.create(user=self.a, task=self.task, title="查資料", minutes=30, status="done")
        AvailabilityRule.objects.create(user=self.a, weekday=0, start=time(19), end=time(21))
        plan = PlanVersion.objects.create(user=self.a, active=True)
        for offset in (0, 30):
            ScheduleItem.objects.create(plan=plan, step=step, start=now + timedelta(minutes=offset), end=now + timedelta(minutes=offset + 30))
        self.client.force_login(self.a)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["remaining"], 60)
        self.assertEqual(response.context["open_rows"][0]["percent"], 50)
        self.assertContains(response, "讀規格")
        self.client.force_login(self.b)
        self.assertNotContains(self.client.get(reverse("dashboard")), "作業三")

    def test_display_helpers(self):
        now = timezone.make_aware(datetime(2026, 12, 8, 18, 0))
        self.task.deadline = now + timedelta(hours=5)
        self.assertEqual(deadline_status(self.task, now), ("今天截止", "soon"))
        self.task.deadline = now - timedelta(minutes=1)
        self.assertEqual(deadline_status(self.task, now)[1], "late")
        self.assertEqual(readable_text("#17604c"), "#ffffff")
        step = Step(pk=1)
        slots = [{"step": step, "start": now + timedelta(minutes=m), "end": now + timedelta(minutes=m + 30), "locked": False} for m in (0, 30, 90)]
        self.assertEqual([b["minutes"] for b in merge_slots(slots)], [60, 30])

    def test_local_ai_prompt_uses_taiwan_deadline(self):
        self.task.deadline = datetime(2026, 12, 24, 15, 59, tzinfo=dt_timezone.utc)
        self.task.save()
        self.task.refresh_from_db()
        draft = {"steps": [{"title": "讀規格", "detail": "", "result_check": "", "minutes": 45, "depends_on": 0}]}
        response = BytesIO(json.dumps({"response": json.dumps(draft)}).encode())
        with patch("planner.local_ai.request.urlopen", return_value=response) as call:
            generate_step_draft(self.task)
        self.assertIn("2026-12-24 23:59", json.loads(call.call_args.args[0].data)["prompt"])
