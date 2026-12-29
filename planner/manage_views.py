"""Task list, archive and pause, one-off time changes, and earlier plan versions."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from .forms import ExtraTimeForm, RecurringExceptionForm
from .models import Course, ExtraAvailability, PlanVersion, RecurringBusyBlock, RecurringBusyException, ScheduleItem, Step, Task
from .overview import DUES, STATUSES, filter_tasks, task_rows


@login_required
def task_list(request):
    tasks, chosen = filter_tasks(request.user, request.GET)
    page = Paginator(tasks, 30).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "task_list.html", {
        "rows": task_rows(request.user, page), "page": page, "chosen": chosen, "statuses": STATUSES, "dues": DUES, "query": query.urlencode(),
        "courses": Course.objects.filter(user=request.user).order_by("archived_at", "name"),
        "filtered": bool(chosen["q"] or chosen["course"] or chosen["due"] or chosen["status"] != "open"),
    })


def drop_planned(**steps):
    """Take unrecorded study time out of the current plan."""
    ScheduleItem.objects.filter(plan__active=True, log=None, **steps).delete()


@login_required
@require_POST
def pause_task(request, pk):
    task = get_object_or_404(Task, pk=pk, user=request.user)
    task.paused = not task.paused
    task.save(update_fields=["paused"])
    messages.success(request, "課業已暫停。重新排程後，不會再安排它的時段。" if task.paused else "課業已恢復，重新排程後會再安排時段。")
    return redirect("task_detail", pk=pk)


@login_required
@require_POST
def pause_step(request, task_pk, pk):
    step = get_object_or_404(Step, pk=pk, task_id=task_pk, user=request.user)
    if step.status == "paused":
        step.status = "doing" if step.logs.exists() else "todo"
        messages.success(request, "步驟已恢復，重新排程後會再安排時段。")
    elif step.status != "done":
        step.status = "paused"
        messages.success(request, "步驟已暫停。需要它先完成的步驟，也不會再安排。")
    step.save(update_fields=["status"])
    return redirect("task_detail", pk=task_pk)


@login_required
@require_POST
def delete_step(request, task_pk, pk):
    step = get_object_or_404(Step, pk=pk, task_id=task_pk, user=request.user)
    with transaction.atomic():
        if step.logs.exists():
            step.archived_at = timezone.now()
            step.save(update_fields=["archived_at"])
            step.depends_on.clear()
            step.next_steps.clear()
            drop_planned(step=step)
            messages.success(request, "這個步驟有進度紀錄，已移到「已封存的步驟」，紀錄會保留。")
        else:
            step.delete()
            messages.success(request, "步驟已刪除")
    return redirect("task_detail", pk=task_pk)


@login_required
@require_POST
def restore_step(request, task_pk, pk):
    step = get_object_or_404(Step.everything, pk=pk, task_id=task_pk, user=request.user, archived_at__isnull=False)
    step.archived_at = None
    step.save(update_fields=["archived_at"])
    messages.success(request, "步驟已恢復。前置步驟需要重新選擇。")
    return redirect("task_detail", pk=task_pk)


@login_required
@require_POST
def delete_task(request, pk):
    """Archive a task that has progress records; deleting it from the archive is final."""
    task = get_object_or_404(Task, pk=pk, user=request.user)
    with transaction.atomic():
        if not task.archived_at and Step.everything.filter(task=task, logs__isnull=False).exists():
            task.archived_at = timezone.now()
            task.save(update_fields=["archived_at"])
            drop_planned(step__task=task)
            messages.success(request, "這筆課業有進度紀錄，已移到封存，可從課業清單找回。")
            return redirect("dashboard")
        task.delete()
    messages.success(request, "課業已刪除")
    return redirect("dashboard")


@login_required
@require_POST
def restore_task(request, pk):
    task = get_object_or_404(Task, pk=pk, user=request.user, archived_at__isnull=False)
    task.archived_at = None
    task.save(update_fields=["archived_at"])
    messages.success(request, "課業已恢復")
    return redirect("task_detail", pk=pk)


@login_required
@require_POST
def archive_course(request, pk):
    course = get_object_or_404(Course, pk=pk, user=request.user)
    with transaction.atomic():
        course.archived_at = None if course.archived_at else timezone.now()
        course.save(update_fields=["archived_at"])
        paused = course.tasks.filter(completed=False, paused=False, archived_at=None).update(paused=True) if course.archived_at and "pause" in request.POST else 0
    if course.archived_at:
        messages.success(request, "課程已封存" + (f"，並暫停 {paused} 項未完成的課業。" if paused else "。"))
        return redirect("dashboard")
    messages.success(request, "課程已恢復。暫停的課業需要逐項恢復。")
    return redirect("course_detail", pk=pk)


@login_required
def exception_form(request, rule_pk):
    """Cancel or move one date of a weekly busy period."""
    from .views import warn_overlaps
    rule = get_object_or_404(RecurringBusyBlock, pk=rule_pk, user=request.user)
    form = RecurringExceptionForm(request.POST or None, rule=rule)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "單次調整已儲存，其他週不受影響")
        warn_overlaps(request)
        return redirect("time_settings")
    return render(request, "time_form.html", {"form": form, "title": f"調整一次「{rule.title}」", "intro": f"每{rule.get_weekday_display()} {rule.start:%H:%M}–{rule.end:%H:%M}。只會改變你選的那一天。"})


@login_required
@require_POST
def delete_exception(request, pk):
    from .views import warn_overlaps
    get_object_or_404(RecurringBusyException, pk=pk, rule__user=request.user).delete()
    messages.success(request, "已恢復成每週的時間")
    warn_overlaps(request)
    return redirect("time_settings")


@login_required
def extra_time_form(request):
    form = ExtraTimeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        ExtraAvailability.objects.create(user=request.user, start=form.cleaned_data["start_at"], end=form.cleaned_data["end_at"])
        messages.success(request, "已增加這一天的可讀書時間，重新排程後會使用")
        return redirect("time_settings")
    return render(request, "time_form.html", {"form": form, "title": "增加一次可讀書時間", "intro": "只影響這一天，每週的可用時間不變。"})


@login_required
@require_POST
def delete_extra_time(request, pk):
    get_object_or_404(ExtraAvailability, pk=pk, user=request.user).delete()
    messages.success(request, "已移除這次增加的時間")
    return redirect("time_settings")


@login_required
def schedule_versions(request):
    plans = PlanVersion.objects.filter(user=request.user).annotate(slots=Count("items"), recorded=Count("items", filter=Q(items__log__isnull=False))).order_by("-active", "-created_at", "-pk")
    return render(request, "schedule_versions.html", {"page": Paginator(plans, 30).get_page(request.GET.get("page"))})
