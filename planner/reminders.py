"""Deadlines that need attention on the home page, and what the browser may announce right now."""
from datetime import timedelta
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from .models import Task
from .presentation import merge_slots, plan_slots
from .scheduling import active_plan

SOON = timedelta(days=7)
BEFORE_STUDY = timedelta(minutes=10)
STAGES = [(timedelta(hours=3), "3 小時內截止"), (timedelta(hours=24), "24 小時內截止")]


def deadline_alerts(rows, now=None):
    """Task rows due within a week, or overdue, whose work is not fully planned. Nearest first."""
    now = now or timezone.now()
    alerts = []
    for row in rows:
        task, plan = row["task"], row["plan"] or {}
        if task.completed or task.paused or not task.deadline or task.deadline > now + SOON:
            continue
        if task.deadline < now:
            kind = "late"
        elif not row["total"]:
            kind = "steps"
        elif plan.get("short"):
            kind = "short"
        elif not row["remaining"]:
            kind = "finish"
        else:
            continue
        alerts.append({**row, "alert": kind, "short": plan.get("short", 0)})
    return sorted(alerts, key=lambda row: row["task"].deadline)


def due_now(user, now=None):
    """Announcements that apply at this moment. The browser shows each id once."""
    now = now or timezone.now()
    found = []
    plan = active_plan(user)
    if plan:
        items = plan.items.filter(log=None, start__lt=now + timedelta(days=1), end__gt=now - BEFORE_STUDY, step__archived_at=None, step__task__completed=False, step__task__paused=False, step__task__archived_at=None).exclude(step__status__in=["done", "paused"]).select_related("step__task__course", "log")
        for block in merge_slots(plan_slots(items)):
            if block["start"] - BEFORE_STUDY <= now < block["start"] + BEFORE_STUDY:
                start, end = timezone.localtime(block["start"]), timezone.localtime(block["end"])
                found.append({"id": f"study-{block['step'].pk}-{start:%Y%m%d%H%M}", "title": f"{start:%H:%M} 讀書：{block['step'].title}", "body": f"{block['step'].task.course.name}，到 {end:%H:%M}", "url": reverse("dashboard")})
    for task in Task.objects.current().filter(user=user, completed=False, paused=False, deadline__gt=now, deadline__lte=now + STAGES[-1][0]).select_related("course"):
        stage, wording = next((stage, wording) for stage, wording in STAGES if task.deadline <= now + stage)
        found.append({"id": f"deadline-{task.pk}-{task.deadline:%Y%m%d%H%M}-{stage.total_seconds():.0f}", "title": f"{wording}：{task.title}", "body": f"{task.course.name}，{timezone.localtime(task.deadline):%m/%d %H:%M} 截止", "url": reverse("task_detail", args=[task.pk])})
    return found


@login_required
def reminders(request):
    response = JsonResponse({"items": due_now(request.user)})
    response["Cache-Control"] = "private, no-store"
    return response
