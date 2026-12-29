"""Rebuild the fictional demo account. Runs only with the demo settings."""
import os
from datetime import time, timedelta
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from planner.models import AvailabilityRule, Course, PlanVersion, RecurringBusyBlock, ScheduleItem, Step, StudyLog, Task
from planner.scheduling import build_preview

COURSES = {"資料結構": "#3769d6", "程式設計": "#c2571a", "英文": "#7a3fb0", "微積分": "#b02a5b", "作業系統": "#1f7a6d", "C語言程式設計": "#8a6d1b"}
# course, title, kind, days until the deadline (None: not confirmed), importance, requirements, steps (title, minutes, splittable)
TASKS = [
    ("程式設計", "成績統計程式", "assignment", 3, 3, "以 Python 讀取 CSV，計算平均與排名，並附上測試案例。", [("讀取 CSV 並檢查資料", 60, True), ("計算平均與排名", 90, True), ("撰寫測試案例", 60, True)]),
    ("資料結構", "資料結構期中考", "exam", 6, 3, "範圍：第 1 章至第 5 章，不含 4.3 節。", [("複習二元樹的走訪", 90, True), ("複習二元搜尋樹的刪除", 60, True), ("完整模擬考", 120, False), ("整理錯題", 60, True)]),
    ("微積分", "第三次小考", "exam", 8, 2, "範圍：6.1 至 6.4 節習題。", [("複習積分技巧", 90, True), ("練習習題", 90, True)]),
    ("作業系統", "排程演算法報告", "report", 11, 2, "比較 FCFS、SJF 與 RR，至少引用兩份資料，篇幅 6 至 8 頁。", []),
    ("英文", "期末口頭報告", "report", None, 2, "每組 4 人，報告 8 分鐘。日期另行公告。", [("擬定大綱", 60, True)]),
]
FINISHED = [("程式設計", "迴圈練習", 60, 80), ("程式設計", "函式練習", 60, 75), ("資料結構", "鏈結串列作業", 90, 120), ("微積分", "習題六", 60, 85), ("作業系統", "行程觀察紀錄", 45, 60)]

class Command(BaseCommand):
    help = __doc__

    def handle(self, **options):
        if not getattr(settings, "PUBLIC_DEMO", False):
            raise CommandError("This command replaces the demo account. Run it with config.demo_settings only.")
        User = get_user_model()
        with transaction.atomic():
            User.objects.filter(username="demo").delete()
            user = User.objects.create_user("demo", password=os.environ["DEMO_PASSWORD"])
            courses = {name: Course.objects.create(user=user, name=name, color=color, semester="115-1") for name, color in COURSES.items()}
            self.add_work(user, courses)

    def add_work(self, user, courses):
        now = timezone.localtime()
        for weekday in range(7):
            for start, end in ([(time(18), time(22))] if weekday < 5 else [(time(9), time(12)), (time(14), time(17))]):
                AvailabilityRule.objects.create(user=user, weekday=weekday, start=start, end=end)
        RecurringBusyBlock.objects.create(user=user, title="社團", weekday=(now.weekday() + 2) % 7, start=time(18), end=time(20), start_date=now.date())
        for course, title, planned, spent in FINISHED:
            task = Task.objects.create(user=user, course=courses[course], title=title, kind="assignment", deadline=now - timedelta(days=5), completed=True)
            step = Step.objects.create(user=user, task=task, title=title, minutes=planned, remaining_minutes=0, status="done")
            StudyLog.objects.create(user=user, step=step, minutes=spent)
        for course, title, kind, days, importance, instructions, steps in TASKS:
            deadline = None if days is None else (now + timedelta(days=days)).replace(hour=23, minute=0, second=0, microsecond=0)
            task = Task.objects.create(user=user, course=courses[course], title=title, kind=kind, deadline=deadline, importance=importance, instructions=instructions)
            previous = None
            for order, (name, minutes, splittable) in enumerate(steps, 1):
                step = Step.objects.create(user=user, task=task, title=name, minutes=minutes, splittable=splittable, order=order)
                if previous:
                    step.depends_on.add(previous)
                previous = step
        # The plan was accepted yesterday morning. One sitting is recorded, the rest of that day was missed.
        accepted = (now - timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
        slots, _ = build_preview(user, now=accepted)
        plan = PlanVersion.objects.create(user=user, active=True)
        PlanVersion.objects.filter(pk=plan.pk).update(created_at=accepted)
        first = slots[0]["step"]
        log = StudyLog.objects.create(user=user, step=first, minutes=70, note="CSV 有空白欄位，已處理")
        Step.objects.filter(pk=first.pk).update(status="done", remaining_minutes=0)
        ScheduleItem.objects.bulk_create([ScheduleItem(plan=plan, step=slot["step"], start=slot["start"], end=slot["end"], log=log if slot["step"] == first else None) for slot in slots])
