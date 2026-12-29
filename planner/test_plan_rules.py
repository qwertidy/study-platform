"""Hard scheduling rules, numbered as in the team's planning document (S01 to S18) where they apply."""
from datetime import time, timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from .forms import StepForm
from .models import AvailabilityRule, BusyBlock, Course, PlanVersion, ScheduleItem, Step, StudyLog, Task
from .plan_check import find_conflicts
from .scheduling import build_preview
from .test_daily_use import at


class PlanRuleTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create(username="a")
        self.course = Course.objects.create(user=self.user, name="程式設計")
        for weekday in (1, 2, 3, 4, 5, 6):
            AvailabilityRule.objects.create(user=self.user, weekday=weekday, start=time(19), end=time(21))
        self.plan = PlanVersion.objects.create(user=self.user, active=True)
        patcher = patch("django.utils.timezone.now", return_value=at(18))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.user)

    def task(self, deadline, *minutes, chain=True):
        task = Task.objects.create(user=self.user, course=self.course, title="作業", deadline=deadline)
        steps = []
        for number, length in enumerate(minutes, 1):
            step = Step.objects.create(user=self.user, task=task, title=f"第{number}步", minutes=length, order=number)
            if steps and chain:
                step.depends_on.add(steps[-1])
            steps.append(step)
        return steps

    def item(self, step, start, minutes=30, locked=True, **extra):
        return ScheduleItem.objects.create(plan=self.plan, step=step, start=start, end=start + timedelta(minutes=minutes), locked=locked, **extra)

    def build(self):
        slots, missing = build_preview(self.user)
        return slots, missing, [row["message"] for row in find_conflicts(self.user, slots, missing, timezone.now())]

    def test_s01_s16_s17_example_week_fits_and_is_repeatable(self):
        self.task(at(23, 59, 2), 60, 60, 60)
        self.task(at(8, day=3), 60, 60, 60)
        self.task(at(9, day=6), 120, 120, 60)
        slots, missing, conflicts = self.build()
        self.assertEqual((len(slots) * 30, missing, conflicts), (660, [], []))
        self.assertEqual([(s["step"], s["start"]) for s in slots], [(s["step"], s["start"]) for s in self.build()[0]])

    def test_s02_s05_shortage_blocks_the_next_step(self):
        first, second = self.task(at(23, day=1), 420, 60)
        slots, missing, conflicts = self.build()
        self.assertEqual((len(slots) * 30, sum(row["minutes"] for row in missing), conflicts), (240, 240, []))
        self.assertNotIn(second, [slot["step"] for slot in slots])

    def test_s06_cycle_is_rejected(self):
        first, second = self.task(at(23, day=3), 30, 30)
        form = StepForm({"title": "x", "minutes": 30, "order": 1, "status": "todo", "depends_on": [second.pk]}, instance=first, task=first.task)
        self.assertFalse(form.is_valid())

    def test_s07_s08_s09_busy_time_and_rounding(self):
        self.task(at(23), 45)
        BusyBlock.objects.create(user=self.user, title="上課", start=at(19), end=at(20))
        slots, missing, conflicts = self.build()
        self.assertEqual(([slot["start"] for slot in slots], missing, conflicts), ([at(20), at(20, 30)], [], []))

    def test_s10_finished_step_is_not_kept_by_a_lock(self):
        step, = self.task(at(23, day=3), 60)
        log = StudyLog.objects.create(user=self.user, step=step, minutes=30)
        self.item(step, at(17), log=log)
        self.item(step, at(19))
        Step.objects.update(status="done")
        self.assertEqual([slot["start"] for slot in self.build()[0]], [at(17)])

    def test_s11_valid_lock_stays(self):
        step, = self.task(at(23, day=3), 60)
        self.item(step, at(20, day=1))
        slots, missing, conflicts = self.build()
        self.assertEqual(([slot["start"] for slot in slots if slot["locked"]], missing, conflicts), ([at(20, day=1)], [], []))

    def test_s12_locks_that_no_longer_fit_block_acceptance(self):
        step, = self.task(at(23, day=3), 30)
        item = self.item(step, at(19, day=1))
        preview, accept = reverse("schedule_preview"), reverse("schedule_accept")
        BusyBlock.objects.create(user=self.user, title="打工", start=at(19, day=1), end=at(20, day=1))
        self.assertEqual(self.build()[2], ["和忙碌行程「打工」重疊"])
        BusyBlock.objects.all().delete()
        AvailabilityRule.objects.filter(weekday=2).delete()
        self.assertEqual(self.build()[2], ["不在可用時間內"])
        Task.objects.update(deadline=at(20))
        page = self.client.get(preview)
        self.assertContains(page, "超過課業期限")
        self.assertContains(page, reverse("schedule_item_edit", args=[item.pk]))
        self.assertNotContains(page, "接受這份安排")
        self.client.post(accept)
        self.assertEqual(PlanVersion.objects.count(), 1)
        ScheduleItem.objects.update(locked=False)
        self.assertContains(self.client.get(preview), "接受這份安排")
        self.client.post(accept)
        self.assertEqual(PlanVersion.objects.count(), 2)

    def test_adjacent_windows_count_as_one(self):
        AvailabilityRule.objects.create(user=self.user, weekday=1, start=time(21), end=time(22))
        step, = self.task(at(23, day=3), 60)
        self.item(step, at(20, 30), minutes=60)
        self.assertEqual(self.build()[2], [])

    def test_s18_steps_finish_before_a_locked_follower(self):
        first, second, third = self.task(at(23, day=5), 60, 30, 30)
        self.task(at(23, day=2), 60)  # an earlier deadline must not push the chain past the lock
        self.item(third, at(20, 30))
        slots, missing, conflicts = self.build()
        self.assertEqual((missing, conflicts), ([], []))
        self.assertEqual([slot["step"].title for slot in slots][:4], ["第1步", "第1步", "第2步", "第3步"])

    def test_s18_reports_when_that_is_impossible(self):
        first, second = self.task(at(23, day=5), 60, 30)
        self.item(second, at(19))
        slots, missing, conflicts = self.build()
        self.assertEqual([row["reason"] for row in missing], ["鎖定衝突"])
        self.assertEqual(conflicts, ["前置步驟「第1步」無法在這之前排完"])
