"""Small everyday actions: missed study time, step order, finishing a task, and the weekly review."""
from datetime import date, timedelta
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from .advice import write_review
from .local_ai import DraftError
from .models import AvailabilityRule, Step, Task
from .presentation import study_focus
from .review import review_facts, week_review
from .scheduling import keep_version


@login_required
def schedule_review(request):
    today = timezone.localdate()
    this_week = today - timedelta(days=today.weekday())
    try:
        chosen = date.fromisoformat(request.GET.get("week", ""))
        monday = min(chosen - timedelta(days=chosen.weekday()), this_week)
        monday - timedelta(days=30)  # dates near year 1 have no week before them
    except (ValueError, OverflowError):
        monday = this_week
    review = week_review(request.user, monday)
    facts, attention, ahead = review_facts(request.user, review, monday)
    written, error = None, ""
    if request.method == "POST" and review["total"]:
        try:
            written = write_review(facts)
        except DraftError as exc:
            error = str(exc)
    return render(request, "schedule_review.html", {
        "review": review, "attention": attention, "ahead": ahead, "written": written, "error": error, "monday": monday, "sunday": monday + timedelta(days=6),
        "previous_week": monday - timedelta(days=7), "next_week": monday + timedelta(days=7) if monday < this_week else None, "is_this_week": monday == this_week,
    })


@login_required
@require_POST
def skip_missed(request):
    """Take unrecorded past blocks out of the calendar. The work stays and can be planned again."""
    chosen = request.POST.get("item", "")
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        focus = study_focus(request.user)
        blocks = [block for block in focus["missed"] if chosen == "all" or str(block["first_id"]) == chosen]
        if blocks:
            keep_version(focus["plan"])
            for block in blocks:
                focus["plan"].items.filter(step=block["step"], log=None, start__gte=block["start"], end__lte=block["end"]).delete()
    if blocks:
        messages.success(request, f"已將 {len(blocks)} 段時間標記為沒讀。工作都還在，重新排程後會排到之後的空檔。")
    else:
        messages.error(request, "這段時間已經處理過")
    return redirect("dashboard")


@login_required
@require_POST
def move_step(request, task_pk, pk):
    with transaction.atomic():
        task = get_object_or_404(Task.objects.select_for_update(), pk=task_pk, user=request.user)
        steps = list(task.steps.all())
        position = next((index for index, step in enumerate(steps) if step.pk == pk), None)
        if position is None:
            return redirect("task_detail", pk=task_pk)
        target = position + (-1 if request.POST.get("direction") == "up" else 1)
        if 0 <= target < len(steps):
            steps[position], steps[target] = steps[target], steps[position]
        for number, step in enumerate(steps, 1):
            step.order = number
        Step.objects.bulk_update(steps, ["order"])
    return redirect("task_detail", pk=task_pk)


@login_required
@require_POST
def complete_task(request, pk):
    task = get_object_or_404(Task, pk=pk, user=request.user, archived_at=None)
    if task.steps.exclude(status="done").exists():
        messages.error(request, "還有步驟沒完成")
        return redirect("task_detail", pk=pk)
    task.completed = True
    task.save(update_fields=["completed"])
    messages.success(request, f"「{task.title}」已完成")
    return redirect("dashboard")


def save_availability(user, weekday, start, end, rule=None, dates=(None, None)):
    """Save one weekly period, joined with the ones it overlaps in the same date range. Returns how many were joined."""
    others = AvailabilityRule.objects.filter(user=user, weekday=weekday, start__lte=end, end__gte=start, start_date=dates[0], until=dates[1]).exclude(pk=rule.pk if rule else None)
    joined = list(others)
    rule = rule or AvailabilityRule(user=user)
    rule.weekday, rule.start, rule.end = weekday, min([start, *(o.start for o in joined)]), max([end, *(o.end for o in joined)])
    rule.start_date, rule.until = dates
    rule.save()
    AvailabilityRule.objects.filter(pk__in=[o.pk for o in joined]).delete()
    return len(joined)
