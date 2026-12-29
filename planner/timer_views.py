"""A study timer kept on the server, so it goes on when the page is closed."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from .models import ScheduleItem, Step, StudyTimer


def own_timer(user):
    return StudyTimer.objects.select_related("step__task__course", "item__plan").filter(user=user).first()


@login_required
def timer(request):
    return render(request, "timer.html", {"timer": own_timer(request.user)})


@login_required
@require_POST
def start_timer(request, task_pk=None, pk=None, item_pk=None):
    """Start for a step, or for a scheduled block that has begun."""
    item = None
    if item_pk:
        item = get_object_or_404(ScheduleItem.objects.select_related("step__task"), pk=item_pk, plan__user=request.user, plan__active=True, log=None)
        step = item.step
        if item.start > timezone.now():
            item = None  # studying early counts for the step, not for the later block
    else:
        step = get_object_or_404(Step.objects.select_related("task"), pk=pk, task_id=task_pk, user=request.user)
    if step.status == "done" or step.archived_at or step.task.archived_at:
        raise Http404
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        running = own_timer(request.user)
        if running:
            messages.error(request, f"「{running.step.title}」還在計時，請先結束或放棄")
        else:
            StudyTimer.objects.create(user=request.user, step=step, item=item, running_since=timezone.now())
    return redirect("timer")


@login_required
@require_POST
def change_timer(request):
    """Pause, resume, finish or discard the running timer."""
    action, now = request.POST.get("action"), timezone.now()
    with transaction.atomic():
        found = StudyTimer.objects.select_for_update().filter(user=request.user).first()
        if not found:
            messages.error(request, "目前沒有計時")
            return redirect("dashboard")
        if action == "discard":
            found.delete()
            messages.success(request, "已放棄這次計時，沒有登記進度")
            return redirect("dashboard")
        if action in ("pause", "finish") and found.running_since:
            found.seconds, found.running_since = found.elapsed(now), None
        elif action == "resume" and not found.running_since:
            found.running_since = now
        found.save()
    if action != "finish":
        return redirect("timer")
    if found.step.archived_at:
        messages.error(request, "這個步驟已封存，恢復後才能登記進度")
        return redirect("timer")
    item = found.item
    if item and item.plan.active and not item.log_id:
        url = reverse("log_schedule_item", args=[item.pk])
    else:
        url = reverse("log_step", args=[found.step.task_id, found.step_id])
    return redirect(f"{url}?timer=1")
