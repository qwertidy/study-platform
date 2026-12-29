"""Progress records, re-planning, today's changes and deadline reminders."""
from datetime import datetime, time, timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from .models import AvailabilityRule, Course, DailyOverride, PlannerPreference, PlanVersion, ScheduleItem, Step, StudyLog, Task
from .presentation import annotate_blocks, merge_slots
from .scheduling import build_preview

# Tuesday evening; 19:00-21:00 is available every day.
DAY = datetime(2026, 12, 8)


def at(hour, minute=0, day=0):
    return timezone.make_aware(DAY + timedelta(days=day, hours=hour, minutes=minute))


class ProgressTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.a = User.objects.create(username="a")
        self.b = User.objects.create(username="b")
        self.course = Course.objects.create(user=self.a, name="資料結構")
        self.task = Task.objects.create(user=self.a, course=self.course, title="期中考", deadline=at(23, day=6))
        self.step = Step.objects.create(user=self.a, task=self.task, title="複習樹", minutes=90)
        for weekday in range(7):
            AvailabilityRule.objects.create(user=self.a, weekday=weekday, start=time(19), end=time(21))
        self.freeze(at(18))
        self.client.force_login(self.a)

    def freeze(self, moment):
        patcher = patch("django.utils.timezone.now", return_value=moment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def accept(self, query=""):
        page = self.client.get(reverse("schedule_preview") + query)
        self.client.post(reverse("schedule_accept"))
        return page

    def starts(self, **filters):
        items = ScheduleItem.objects.filter(plan__user=self.a, plan__active=True, **filters)
        return [timezone.localtime(i.start).strftime("%d %H:%M") for i in items]

    def log(self, item, **data):
        return self.client.post(reverse("log_schedule_item", args=[item.pk]), {"minutes": 60, "remaining": 45, "note": "", **data})

    def test_falling_behind_reserves_rounded_remaining_time(self):
        """Slide 8: 90 planned, 60 studied, 45 still needed -> reserve 60 and show 45."""
        self.accept()
        self.assertEqual(self.starts(), ["08 19:00", "08 19:30", "08 20:00"])
        self.freeze(at(20))
        first = ScheduleItem.objects.first()
        ScheduleItem.objects.filter(start=at(20)).delete()
        self.assertContains(self.client.get(reverse("log_schedule_item", args=[first.pk])), "原訂 12/8（週二）19:00–20:00")
        self.assertRedirects(self.log(first), reverse("schedule_preview"))
        self.step.refresh_from_db()
        self.assertEqual((self.step.status, self.step.left, self.step.minutes), ("doing", 45, 90))
        page = self.client.get(reverse("schedule_preview"))
        self.assertEqual(page.context["planned_minutes"], 60)
        self.assertContains(page, "還需 45 分鐘")
        self.client.post(reverse("schedule_accept"))
        self.assertEqual(self.starts(), ["08 19:00", "08 19:30", "08 20:00", "08 20:30"])
        self.assertEqual(self.starts(log__isnull=False), ["08 19:00", "08 19:30"])

    def test_recording_twice_keeps_one_log(self):
        self.accept()
        self.freeze(at(21, 30))
        item = ScheduleItem.objects.first()
        self.log(item)
        self.log(item)
        self.assertEqual(StudyLog.objects.count(), 1)

    def test_future_slot_cannot_be_recorded(self):
        self.accept()
        self.log(ScheduleItem.objects.first())
        self.assertFalse(StudyLog.objects.exists())

    def test_unfinished_step_needs_remaining_time(self):
        self.accept()
        self.freeze(at(21))
        item = ScheduleItem.objects.first()
        self.assertContains(self.log(item, remaining=""), "請估計還需要幾分鐘")
        self.assertFalse(StudyLog.objects.exists())
        self.log(item, remaining="", finished="on")
        self.step.refresh_from_db()
        self.assertEqual((self.step.status, self.step.left), ("done", 0))

    def test_replan_keeps_recorded_locked_and_running_slots(self):
        self.step.minutes = 240
        self.step.save()
        self.accept()
        ScheduleItem.objects.filter(start=at(20, day=1)).update(locked=True)
        self.freeze(at(19, 40))
        StudyLog.objects.create(user=self.a, step=self.step, minutes=30)
        ScheduleItem.objects.filter(start=at(19)).update(log=StudyLog.objects.get())
        self.accept()
        kept = {i.start: i for i in ScheduleItem.objects.filter(plan__active=True)}
        self.assertIsNotNone(kept[at(19)].log_id)
        self.assertIn(at(19, 30), kept)
        self.assertTrue(kept[at(20, day=1)].locked)

    def test_missed_slot_moves_and_is_listed_as_a_change(self):
        self.accept()
        self.freeze(at(22))
        page = self.client.get(reverse("schedule_preview"))
        self.assertEqual([row["kind"] for row in page.context["changes"]], ["移動"])
        self.assertEqual(page.context["unlogged"], 3)
        self.assertContains(self.client.get(reverse("dashboard")), "還沒登記")

    def test_repeated_accept_and_abandoned_preview(self):
        self.accept()
        self.client.post(reverse("schedule_accept"))
        self.assertEqual(PlanVersion.objects.count(), 1)
        self.client.get(reverse("schedule_preview"))
        self.assertEqual(PlanVersion.objects.count(), 1)

    def test_stale_preview_is_rejected_after_another_version(self):
        self.client.get(reverse("schedule_preview"))
        PlanVersion.objects.create(user=self.a, active=True)
        self.client.post(reverse("schedule_accept"))
        self.assertEqual(PlanVersion.objects.count(), 1)

    def test_no_study_today_moves_work_only_after_accepting(self):
        self.accept()
        url = reverse("today_time")
        self.assertRedirects(self.client.post(url, {"minutes": "0"}), reverse("schedule_preview") + "?today=1")
        self.assertFalse(DailyOverride.objects.exists())
        self.assertEqual(self.starts()[0], "08 19:00")
        self.client.get(reverse("schedule_preview"))  # an ordinary preview drops the unsaved choice
        self.client.post(reverse("schedule_accept"))
        self.assertFalse(DailyOverride.objects.exists())
        self.client.post(url, {"minutes": "0"})
        self.accept("?today=1")
        self.assertEqual(DailyOverride.objects.get().available_minutes, 0)
        self.assertEqual(self.starts(), ["09 19:00", "09 19:30", "09 20:00"])
        self.client.post(url, {"minutes": "clear"})
        self.accept("?today=1")
        self.assertFalse(DailyOverride.objects.exists())
        self.assertEqual(self.starts()[0], "08 19:00")

    def test_today_limit_counts_locked_time_and_does_not_refill(self):
        override = DailyOverride(user=self.a, date=DAY.date(), available_minutes=60, set_at=at(18))
        slots, _ = build_preview(self.a, override=override)
        self.assertEqual([timezone.localtime(s["start"]).day for s in slots], [8, 8, 9])
        plan = PlanVersion.objects.create(user=self.a, active=True)
        ScheduleItem.objects.create(plan=plan, step=self.step, start=at(20, 30), end=at(21), locked=True)
        slots, _ = build_preview(self.a, override=override)
        self.assertEqual([timezone.localtime(s["start"]).strftime("%d %H:%M") for s in slots], ["08 19:00", "08 20:30", "09 19:00"])
        log = StudyLog.objects.create(user=self.a, step=self.step, minutes=60)
        ScheduleItem.objects.all().delete()
        for start in (at(19), at(19, 30)):
            ScheduleItem.objects.create(plan=plan, step=self.step, start=start, end=start + timedelta(minutes=30), log=log)
        slots, _ = build_preview(self.a, now=at(20), override=override)
        self.assertTrue(all(timezone.localtime(s["start"]).day == 9 for s in slots if not s["log"]))

    def test_deadline_reminder_uses_preference(self):
        self.task.deadline = at(21)
        self.task.save()
        slots, _ = build_preview(self.a)
        self.assertTrue(annotate_blocks(merge_slots(slots), set(), 24)[0]["tight"])
        self.assertFalse(annotate_blocks(merge_slots(slots), set(), 0)[0]["tight"])
        self.assertContains(self.client.get(reverse("schedule_preview")), "緊接期限")
        self.client.post(reverse("planner_preference"), {"buffer_hours": 0, "daily_minutes": 180, "session_minutes": 90})
        self.assertEqual(PlannerPreference.objects.get().buffer_hours, 0)
        self.assertNotContains(self.client.get(reverse("schedule_preview")), "緊接期限")

    def test_quick_complete_and_reopen(self):
        url = reverse("toggle_step", args=[self.task.pk, self.step.pk])
        self.client.post(url)
        self.step.refresh_from_db()
        self.assertEqual((self.step.status, self.step.left), ("done", 0))
        self.client.post(url)
        self.step.refresh_from_db()
        self.assertEqual((self.step.status, self.step.left), ("todo", 90))

    def test_edit_and_delete_log(self):
        self.accept()
        self.freeze(at(21))
        self.log(ScheduleItem.objects.first(), finished="on")
        log = StudyLog.objects.get()
        self.client.post(reverse("edit_log", args=[log.pk]), {"minutes": 50, "remaining": 20, "note": "修正"})
        self.step.refresh_from_db()
        log.refresh_from_db()
        self.assertEqual((log.minutes, self.step.left, self.step.status), (50, 20, "doing"))
        self.client.post(reverse("delete_log", args=[log.pk]))
        self.assertEqual(ScheduleItem.objects.filter(log__isnull=False).count(), 0)

    def test_recorded_slot_cannot_be_moved_or_removed(self):
        self.accept()
        self.freeze(at(21))
        item = ScheduleItem.objects.first()
        self.log(item)
        self.assertEqual(self.client.get(reverse("schedule_item_edit", args=[item.pk])).status_code, 302)
        self.client.post(reverse("schedule_item_delete", args=[item.pk]))
        self.assertTrue(ScheduleItem.objects.filter(pk=item.pk).exists())
        event = self.client.get(reverse("schedule_current")).context["events"][0]
        self.assertTrue(event["title"].startswith("✓"))

    def test_other_user_cannot_touch_progress(self):
        self.accept()
        self.freeze(at(21))
        item = ScheduleItem.objects.first()
        self.log(item)
        log = StudyLog.objects.get()
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(reverse("edit_log", args=[log.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("log_schedule_item", args=[item.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("log_step", args=[self.task.pk, self.step.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("delete_log", args=[log.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("toggle_step", args=[self.task.pk, self.step.pk])).status_code, 404)

    def test_study_outside_the_calendar_can_be_recorded(self):
        self.client.post(reverse("log_step", args=[self.task.pk, self.step.pk]), {"minutes": 30, "remaining": 60, "note": ""})
        self.step.refresh_from_db()
        self.assertEqual(self.step.left, 60)
        self.assertContains(self.client.get(reverse("task_detail", args=[self.task.pk])), "已讀 30 分鐘")
