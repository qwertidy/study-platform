"""Changes made directly on the calendar, and earlier versions of the plan."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from .forms import ExportForm
from .ics import build
from .models import PlanVersion, ScheduleItem, Task
from .presentation import group_by_day, merge_slots, plan_slots
from .restore import usable_slots
from .schedule_rules import validate_move
from .scheduling import active_plan
from .views import calendar_query_time, editable_slots, move_slots


@login_required
@require_POST
def drag_item(request, pk):
    """A block dropped somewhere else on the calendar. Follows the same rules as the form."""
    item = get_object_or_404(ScheduleItem.objects.select_related("step__task", "plan"), pk=pk, plan__user=request.user, plan__active=True)
    start = calendar_query_time(request.POST.get("start"))
    if not start:
        return JsonResponse({"error": "無法讀取新的時間"}, status=400)
    if item.log_id:
        return JsonResponse({"error": "這段時間已登記進度，不能改期"}, status=409)
    slots = editable_slots(item, False)
    error = validate_move(slots[0], start, slots)
    if error:
        return JsonResponse({"error": error}, status=409)
    move_slots(slots, start, item.locked)
    messages.success(request, "讀書安排已改期。先前的安排保留在歷史版本。")
    return JsonResponse({"ok": True})


@login_required
def export_calendar(request):
    """Download the coming study blocks and deadlines as they are now."""
    form = ExportForm(request.POST) if request.method == "POST" else ExportForm()
    if request.method == "POST" and form.is_valid():
        now, plan = timezone.now(), active_plan(request.user)
        items = plan.items.filter(log=None, start__gt=now, step__task__completed=False).exclude(step__status="done").select_related("step__task__course") if plan and form.cleaned_data["study"] else []
        tasks = Task.objects.current().filter(user=request.user, completed=False, deadline__gt=now).select_related("course") if form.cleaned_data["deadlines"] else []
        if items or tasks:
            response = HttpResponse(build(merge_slots(plan_slots(items)), tasks, now), content_type="text/calendar; charset=utf-8")
            response["Content-Disposition"] = 'attachment; filename="study-plan.ics"'
            response["Cache-Control"] = "private, no-store"
            return response
        form.add_error(None, "目前沒有可以匯出的安排或截止時間")
    return render(request, "schedule_export.html", {"form": form})


@login_required
def schedule_version(request, pk):
    plan = get_object_or_404(PlanVersion, pk=pk, user=request.user)
    context = {"plan": plan, "days": group_by_day(merge_slots(plan_slots(plan.items.select_related("step__task__course", "log"))))}
    if not plan.active:
        now = timezone.now()
        items, dropped = usable_slots(request.user, plan, now)
        context |= {"usable": merge_slots([item for item in items if not item["log"] and item["start"] > now]), "dropped": dropped}
    return render(request, "schedule_version.html", context)


@login_required
@require_POST
def restore_version(request, pk):
    old = get_object_or_404(PlanVersion, pk=pk, user=request.user, active=False)
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        now = timezone.now()
        items, dropped = usable_slots(request.user, old, now)
        if not any(not item["log"] and item["start"] > now for item in items):
            messages.error(request, "這個版本沒有可以恢復的時段")
            return redirect("schedule_version", pk=pk)
        PlanVersion.objects.filter(user=request.user, active=True).update(active=False)
        plan = PlanVersion.objects.create(user=request.user, active=True, source="manual")
        ScheduleItem.objects.bulk_create([ScheduleItem(plan=plan, **item) for item in items])
    messages.success(request, "已恢復這個版本" + ("，不符合目前條件的時段沒有恢復，可以重新排程補上。" if dropped else "。"))
    return redirect("schedule_current")
