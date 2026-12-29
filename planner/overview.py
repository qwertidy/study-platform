"""Compare the accepted plan with the work that is left, and filter the task list."""
from datetime import timedelta
from django.db.models import Q
from django.utils import timezone
from .models import Task
from .plan_check import find_conflicts
from .presentation import plan_slots, summarize_task
from .scheduling import active_plan, slot_minutes

STATUSES = [("open", "未完成"), ("paused", "已暫停"), ("done", "已完成"), ("archived", "已封存"), ("all", "全部（不含封存）")]
DUES = [("", "不限期限"), ("late", "已逾期"), ("7", "7 天內"), ("30", "30 天內"), ("none", "期限待確認")]


def plan_state(task, steps, planned, conflicts):
    """How well the accepted plan covers one task."""
    if task.completed or task.archived_at:
        return None
    if task.paused:  # its study time stays in the calendar until the next plan is accepted
        return {"label": "需重新排程", "stale": True, "short": 0} if task.pk in conflicts else None
    if not steps:
        return {"label": "尚未拆解", "stale": False, "short": 0}
    # Work is placed in half hours, so round each step up before comparing.
    needed = {s.pk: 0 if s.status in ("done", "paused") else (s.left + 29) // 30 * 30 for s in steps}
    short = sum(max(0, minutes - planned.get(pk, 0)) for pk, minutes in needed.items())
    if task.pk in conflicts or any(planned.get(pk, 0) > minutes for pk, minutes in needed.items()):
        return {"label": "需重新排程", "stale": True, "short": short}
    if not task.deadline or not any(needed.values()):
        return None
    if short == sum(needed.values()):
        return {"label": "尚未排入", "stale": False, "short": short}
    return {"label": "部分已排" if short else "已排入", "stale": False, "short": short}


def task_rows(user, tasks, now=None):
    """Summaries for a list of tasks, each with the state of its plan."""
    now = now or timezone.now()
    plan = active_plan(user)
    slots = plan_slots(plan.items.filter(end__gt=now, log=None).select_related("step__task__course", "log").prefetch_related("step__depends_on")) if plan else []
    planned = {}
    for slot in slots:
        planned[slot["step"].pk] = planned.get(slot["step"].pk, 0) + slot_minutes(slot["start"], slot["end"])
    conflicts = {row["slot"]["step"].task_id for row in find_conflicts(user, slots, [], now)}
    rows = []
    for task in tasks:
        steps = list(task.steps.all())
        rows.append({**summarize_task(task, steps, now), "plan": plan_state(task, steps, planned, conflicts)})
    return rows


def filter_tasks(user, params):
    """Return (tasks, chosen values). Unknown values fall back to the default."""
    now = timezone.now()
    chosen = {
        "q": params.get("q", "").strip()[:100],
        "course": params.get("course", "") if params.get("course", "").isdigit() else "",
        "status": params.get("status") if params.get("status") in dict(STATUSES) else "open",
        "due": params.get("due") if params.get("due") in dict(DUES) else "",
    }
    tasks = Task.objects.filter(user=user).select_related("course").prefetch_related("steps")
    if chosen["status"] == "archived":
        tasks = tasks.filter(Q(archived_at__isnull=False) | Q(course__archived_at__isnull=False))
    elif chosen["course"]:
        tasks = tasks.filter(archived_at=None)  # choosing an archived course shows its tasks
    else:
        tasks = tasks.current()
    tasks = tasks.filter(**{"open": {"completed": False}, "paused": {"completed": False, "paused": True}, "done": {"completed": True}}.get(chosen["status"], {}))
    if chosen["course"]:
        tasks = tasks.filter(course_id=chosen["course"])
    if chosen["q"]:
        tasks = tasks.filter(title__icontains=chosen["q"])
    if chosen["due"] == "none":
        tasks = tasks.filter(deadline=None)
    elif chosen["due"] == "late":
        tasks = tasks.filter(deadline__lt=now)
    elif chosen["due"]:
        tasks = tasks.filter(deadline__gte=now, deadline__lte=now + timedelta(days=int(chosen["due"])))
    return tasks, chosen
