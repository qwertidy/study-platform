from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth import get_user_model, login
from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.db import transaction
from django.db.models import Sum
from django.forms import formset_factory
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.urls import reverse
import hashlib
import time
from datetime import datetime, timedelta
from . import preview_moves
from .drafts import as_list, edit_counts, log_draft, quality_summary, renumbered, save_steps
from .forms import CourseForm, TaskForm, StepForm, StepDraftForm, AvailabilityAddForm, AvailabilityForm, BusyBlockForm, ScheduleItemForm, ScheduleAddForm, StudyLogForm, PreferenceForm, RecurringBusyForm, TimeSentenceForm, TodayForm
from .busy import busy_periods
from .calendar_data import BUSY_COLOR, calendar_events
from .estimates import estimate_hint, original_estimate
from .local_ai import PROMPT_VERSION, REVISE_VERSION, DraftError, generate_step_draft, revise_step_draft
from .models import AIDraftLog, Course, Task, Step, AvailabilityRule, BusyBlock, DailyOverride, ExtraAvailability, PlannerPreference, PlanVersion, RecurringBusyBlock, ScheduleItem, StudyLog, StudyTimer
from .scheduling import STORED, active_plan, build_preview, keep_version, slot_minutes
from .schedule_rules import validate_move
from .plan_check import find_conflicts
from .presentation import annotate_blocks, compare_plans, group_by_day, merge_slots, study_focus, summarize_task, weekly_strip
from .options import solvable
from .overview import task_rows
from .reminders import deadline_alerts
from .templatetags.planner_ui import duration
from .time_sentence import step_limit
from .review import next_week
from .daily_views import save_availability

def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and settings.MAX_ACCOUNTS and get_user_model().objects.count() >= settings.MAX_ACCOUNTS:
        form.add_error(None, "帳號數量已達上限，暫時無法建立新帳號")
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        messages.info(request, "建議先到「我的帳號」建立備用碼，忘記密碼時才能重新設定。")
        return redirect("dashboard")
    return render(request, "register.html", {"form": form})

@login_required
def dashboard(request):
    tasks = Task.objects.current().filter(user=request.user).select_related("course").prefetch_related("steps")
    rows = task_rows(request.user, tasks)
    open_rows = [row for row in rows if not row["task"].completed]
    courses = list(Course.objects.filter(user=request.user, archived_at=None).order_by("name"))
    for course in courses:
        course.open_count = sum(row["task"].course_id == course.pk for row in open_rows)
    focus = study_focus(request.user)
    setup = [
        {"done": bool(courses), "label": "建立課程", "hint": "替每門課選一個顏色", "url": reverse("add_course")},
        {"done": bool(rows), "label": "新增課業", "hint": "填入老師的要求與期限", "url": reverse("add_task")},
        {"done": any(row["total"] for row in rows), "label": "拆成步驟", "hint": "估計每一步要花多久", "url": reverse("task_detail", args=[rows[0]["task"].pk]) if rows else None},
        {"done": AvailabilityRule.objects.filter(user=request.user).exists(), "label": "設定可讀書時間", "hint": "例如每週二晚上", "url": reverse("time_settings")},
        {"done": bool(focus["plan"]), "label": "接受讀書安排", "hint": "預覽後再儲存到週曆", "url": reverse("schedule_preview")},
    ]
    next_step = next((step for step in setup if not step["done"]), None)
    return render(request, "dashboard.html", {
        "courses": courses, "tasks": tasks, "open_rows": open_rows, "alerts": deadline_alerts(open_rows) if next_step is None else [],
        "stale": sum(bool(row["plan"] and row["plan"]["stale"]) for row in open_rows),
        "undated": [row["task"] for row in open_rows if not row["task"].deadline and not row["task"].paused],
        "done_rows": [row for row in rows if row["task"].completed],
        "remaining": sum(row["remaining"] for row in open_rows), "focus": focus,
        "today_form": TodayForm(), "today_override": DailyOverride.objects.filter(user=request.user, date=timezone.localdate()).first(),
        "capacity": {**next_week(request.user), "short": sum(row["plan"]["short"] for row in open_rows if row["plan"])} if next_step is None else None,
        "setup": setup, "next_step": next_step, "setup_done": next_step is None,
    })

@login_required
def add_course(request):
    form = CourseForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        course = form.save(commit=False)
        course.user = request.user
        course.save()
        messages.success(request, "課程已建立")
        return redirect("dashboard")
    return render(request, "form.html", {"form": form, "title": "新增課程", "intro": "同一門課的課業與讀書時段，會在週曆上使用相同顏色。"})

@login_required
def course_detail(request, pk):
    course = get_object_or_404(Course, pk=pk, user=request.user)
    form = CourseForm(request.POST or None, instance=course, user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "課程已更新")
        return redirect("course_detail", pk=course.pk)
    name = Course.objects.values_list("name", flat=True).get(pk=course.pk)  # an invalid form changes the instance
    rows = task_rows(request.user, course.tasks.filter(archived_at=None).select_related("course").prefetch_related("steps"))
    return render(request, "course_detail.html", {
        "course": course, "name": name, "form": form,
        "open_rows": [row for row in rows if not row["task"].completed],
        "done_rows": [row for row in rows if row["task"].completed],
        "task_count": course.tasks.count(), "active_count": course.tasks.filter(completed=False, paused=False, archived_at=None).count(),
        "step_count": Step.everything.filter(task__course=course).count(),
        "documents": course.documents.all(),
        "slot_count": ScheduleItem.objects.filter(plan__active=True, step__task__course=course).count(),
    })

@login_required
@require_POST
def delete_course(request, pk):
    get_object_or_404(Course, pk=pk, user=request.user).delete()
    messages.success(request, "課程已刪除")
    return redirect("dashboard")

@login_required
def task_form(request, pk=None):
    task = get_object_or_404(Task, pk=pk, user=request.user) if pk else None
    initial = {"course": request.GET.get("course")} if not task and request.GET.get("course", "").isdigit() else None
    form = TaskForm(request.POST or None, instance=task, user=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.user = request.user
        item.save()
        messages.success(request, "課業已儲存")
        return redirect("task_detail", pk=item.pk)
    return render(request, "form.html", {"form": form, "title": "編輯課業" if task else "新增課業", "task": task, "needs_course": not form.fields["course"].queryset.exists()})

@login_required
def task_detail(request, pk):
    task = get_object_or_404(Task.objects.select_related("course"), pk=pk, user=request.user)
    steps = list(task.steps.prefetch_related("depends_on", "logs", "sources__document", "quizzes"))
    for step in steps:
        step.logged = sum(log.minutes for log in step.logs.all())
    other_tasks = Task.objects.filter(user=request.user).exclude(pk=task.pk).current().select_related("course")[:10]
    return render(request, "task_detail.html", {"task": task, "steps": steps, "summary": summarize_task(task, steps), "all_done": not task.archived_at and all_steps_done(task), "row": task_rows(request.user, [task])[0],
        "archived_steps": Step.everything.filter(task=task, archived_at__isnull=False).annotate(logged=Sum("logs__minutes")), "other_tasks": other_tasks, "notices": task.notices.exclude(image=""), "slots": upcoming_slots(task)})


def upcoming_slots(task):
    """Study slots of this task in the accepted plan that have not ended; touching pieces of a step are joined."""
    slots = []
    for item in ScheduleItem.objects.filter(plan__user=task.user, plan__active=True, step__task=task, log=None, end__gt=timezone.now()).select_related("step"):
        if slots and slots[-1]["step"] == item.step and slots[-1]["end"] == item.start:
            slots[-1]["end"] = item.end
        else:
            slots.append({"step": item.step, "start": item.start, "end": item.end})
    return slots


RETRY_WITHIN = 40  # seconds; two slow answers would run into the time limit of the tunnel

def task_fingerprint(task):
    """Changes whenever something the draft was based on changes."""
    parts = [task.course.name, task.title, task.kind, task.instructions, task.deadline.isoformat() if task.deadline else ""]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]

def draft_total(steps):
    return f"{len(steps)} 步共 {duration(sum(step['minutes'] for step in steps))}"

def run_draft(request, make, version=PROMPT_VERSION):
    """(steps, log) from the model, or None after telling the student what went wrong."""
    for attempt in range(2):
        started = time.monotonic()
        try:
            steps = make()
            return steps, log_draft(time.monotonic() - started, "ok", len(steps), version)
        except DraftError as exc:
            seconds = time.monotonic() - started
            log_draft(seconds, exc.reason, version=version)
            # One more try helps with a malformed answer, not with a model that is off or slow.
            if attempt or exc.reason != "format" or seconds > RETRY_WITHIN:
                messages.error(request, str(exc))
                return None

def read_draft(formset):
    """(rows to keep, all rows by number) of the edited draft, or None when something has to be corrected."""
    if not formset.is_valid():
        return None
    rows = [{**form.cleaned_data, "number": number} for number, form in enumerate(formset.forms, 1) if form.cleaned_data and not form.cleaned_data.get("DELETE")]
    valid = True
    for row in rows:
        if any(dep >= row["number"] for dep in row["depends_on"]):
            formset.forms[row["number"] - 1].add_error("depends_on", "只能選前面的步驟")
            valid = False
    return (rows, {number: form.cleaned_data for number, form in enumerate(formset.forms, 1)}) if valid else None

@login_required
def ai_step_draft(request, pk):
    """Show, generate, revise or save a draft. A draft made before the task was edited needs a second look."""
    task = get_object_or_404(Task.objects.select_related("course"), pk=pk, user=request.user)
    session_key = f"step_draft_{task.pk}"
    hint = estimate_hint(request.user, task.kind)
    draft = request.session.get(session_key)
    action = request.POST.get("action")
    wish = request.POST.get("wish", "").strip()[:300]
    current = task_fingerprint(task)
    outdated = bool(draft) and draft.get("task", current) != current
    if action == "generate":
        if made := run_draft(request, lambda: generate_step_draft(task)):
            request.session[session_key] = {"steps": made[0], "log": made[1].pk, "task": current}
            messages.success(request, "已產生草案；請核對內容再儲存")
            return redirect("ai_step_draft", pk=task.pk)
    if action == "undo" and draft and draft.get("previous"):
        request.session[session_key] = draft["previous"]
        messages.success(request, "已恢復成修改前的草案")
        return redirect("ai_step_draft", pk=task.pk)
    DraftFormSet = formset_factory(StepDraftForm, extra=0, max_num=12, validate_max=True, can_delete=True)
    formset = None
    replaceable = task.steps.filter(status="todo", logs__isnull=True)
    if draft:
        initial = [{**row, "depends_on": as_list(row["depends_on"])} for row in draft["steps"]]
        formset = DraftFormSet(request.POST if action in ("save", "revise") else None, initial=initial, prefix="draft")
        edited = read_draft(formset) if action in ("save", "revise") else None
        if action == "revise":
            if not wish:
                messages.error(request, "請先寫出想怎麼修改")
            elif not edited:
                messages.error(request, "請先修正草案中標示的欄位，再讓 AI 修改")
            elif not edited[0]:
                messages.error(request, "至少要保留一個步驟")
            else:
                before = renumbered(*edited)
                if made := run_draft(request, lambda: revise_step_draft(task, before, wish), REVISE_VERSION):
                    # The page as it was, with the student's own changes. Its counts would no longer describe the model.
                    previous = {"steps": before, "log": draft["log"], "task": draft.get("task", current), "touched": True}
                    request.session[session_key] = {"steps": made[0], "log": made[1].pk, "task": current if not outdated else draft["task"], "previous": previous, "wish": wish}
                    messages.success(request, f"已依「{wish}」修改：原本 {draft_total(before)}，現在 {draft_total(made[0])}。請核對後再儲存。")
                    limit = step_limit(wish)
                    if limit and (long := [str(n) for n, step in enumerate(made[0], 1) if step["minutes"] > limit]):
                        messages.warning(request, f"第 {'、'.join(long)} 步仍超過 {duration(limit)}，請自行調整或再修改一次。")
                    return redirect("ai_step_draft", pk=task.pk)
        if action == "save":
            has_steps = task.steps.exists()
            mode = request.POST.get("mode") if has_steps else "append"
            valid = bool(edited)
            if outdated and request.POST.get("seen") != current:
                messages.error(request, "課業內容在產生草案後改過，請先確認草案是否仍然適用")
                valid = False
            if mode not in ("append", "replace"):
                messages.error(request, "這項課業已有步驟，請選擇要取代還是加在後面")
                valid = False
            if valid and not edited[0]:
                messages.error(request, "至少要保留一個步驟")
                valid = False
            if valid:
                rows, all_rows = edited
                with transaction.atomic():
                    if mode == "replace":
                        Step.objects.filter(pk__in=list(replaceable.values_list("pk", flat=True))).delete()
                    save_steps(task, rows, all_rows, hint)
                    AIDraftLog.objects.filter(pk=draft["log"]).update(saved=True, **({} if draft.get("touched") else edit_counts(draft["steps"], all_rows)))
                request.session.pop(session_key, None)
                messages.success(request, "AI 草案已儲存為課業步驟")
                return redirect("task_detail", pk=task.pk)
    return render(request, "ai_step_draft.html", {
        "task": task, "formset": formset, "outdated": outdated, "current": current, "hint": hint, "mode": request.POST.get("mode"), "wish": wish,
        "can_undo": bool(draft and draft.get("previous")), "has_steps": task.steps.exists(), "replaceable": replaceable.count(),
    })

@login_required
def ai_quality(request):
    if not request.user.is_staff:
        raise Http404
    return render(request, "ai_quality.html", {"rows": quality_summary()})

@login_required
def step_form(request, task_pk, pk=None):
    task = get_object_or_404(Task, pk=task_pk, user=request.user)
    step = get_object_or_404(Step, pk=pk, task=task, user=request.user) if pk else None
    hint = estimate_hint(request.user, task.kind)
    before = (step.minutes, step.original_minutes) if step else (None, None)
    form = StepForm(request.POST or None, instance=step, task=task)
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.task = task
        item.user = request.user
        if item.minutes != before[0]:
            item.original_minutes = original_estimate(item.minutes, form.cleaned_data["raw_minutes"], hint)
        item.save()
        form.save_m2m()
        messages.success(request, "步驟已儲存")
        return redirect("task_detail", pk=task.pk)
    return render(request, "form.html", {"form": form, "title": "編輯步驟" if step else "新增步驟", "task": task, "hint": None if before[1] else hint})

@login_required
def time_settings(request):
    rules = AvailabilityRule.objects.filter(user=request.user)
    ordinary = [rule for rule in rules if not rule.start_date]
    week = weekly_strip(ordinary)
    periods = [{"start": first, "until": last, "current": first <= timezone.localdate() <= last, "rules": [r for r in rules if (r.start_date, r.until) == (first, last)]} for first, last in sorted({(r.start_date, r.until) for r in rules if r.start_date})]
    blocks = BusyBlock.objects.filter(user=request.user)
    now = timezone.now()
    preference = PlannerPreference.objects.filter(user=request.user).first()
    return render(request, "time_settings.html", {
        "sentence_form": TimeSentenceForm(), "preference_form": PreferenceForm(instance=preference),
        "recurring": RecurringBusyBlock.objects.filter(user=request.user).prefetch_related("exceptions"),
        "extras": ExtraAvailability.objects.filter(user=request.user, end__gte=now),
        "rules": ordinary, "periods": periods, "week": week, "week_minutes": sum(day["minutes"] for day in week),
        "blocks": blocks.filter(end__gte=now), "past_blocks": blocks.filter(end__lt=now).order_by("-start"),
    })

@login_required
def availability_form(request, pk=None):
    rule = get_object_or_404(AvailabilityRule, pk=pk, user=request.user) if pk else None
    form = AvailabilityForm(request.POST or None, initial={name: getattr(rule, name) for name in ("weekday", "start", "end", "start_date", "until")}) if rule else AvailabilityAddForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        with transaction.atomic():
            joined = sum(save_availability(request.user, weekday, data["start"], data["end"], rule, (data["start_date"], data["until"])) for weekday in ([data["weekday"]] if rule else data["weekdays"]))
        messages.success(request, "每週可用時間已儲存" + (f"，並和重疊或相連的 {joined} 個時段合併" if joined else ""))
        return redirect("time_settings")
    return render(request, "time_form.html", {"form": form, "title": "編輯可用時間" if rule else "新增每週可用時間"})

def warn_overlaps(request):
    """Point out accepted study time that now collides with a busy period."""
    now = timezone.now()
    plan = active_plan(request.user)
    if not plan:
        return
    items = [i for i in plan.items.filter(log__isnull=True, end__gt=now)]
    if not items:
        return
    periods = busy_periods(request.user, now, max(i.end for i in items))
    minutes = sum(slot_minutes(i.start, i.end) for i in items if any(p.start < i.end and i.start < p.end for p in periods))
    if minutes:
        messages.warning(request, f"有 {minutes} 分鐘的讀書安排和忙碌行程重疊，請重新排程；鎖定的時段需先解除鎖定。")

@login_required
def recurring_form(request, pk=None):
    rule = get_object_or_404(RecurringBusyBlock, pk=pk, user=request.user) if pk else None
    form = RecurringBusyForm(request.POST or None, instance=rule)
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.user = request.user
        item.save()
        messages.success(request, "每週固定行程已儲存")
        warn_overlaps(request)
        return redirect("time_settings")
    return render(request, "time_form.html", {"form": form, "title": "編輯每週固定行程" if rule else "新增每週固定行程"})

@login_required
@require_POST
def delete_recurring(request, pk):
    get_object_or_404(RecurringBusyBlock, pk=pk, user=request.user).delete()
    messages.success(request, "每週固定行程已刪除")
    return redirect("time_settings")

@login_required
def busy_form(request, pk=None):
    block = get_object_or_404(BusyBlock, pk=pk, user=request.user) if pk else None
    initial = {}
    if request.method == "GET" and not block:
        start = calendar_query_time(request.GET.get("start"))
        end = calendar_query_time(request.GET.get("end"))
        if start:
            initial["start"] = start
            initial["end"] = end if end and end > start else start + timedelta(minutes=30)
    form = BusyBlockForm(request.POST or None, instance=block, initial=initial)
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.user = request.user
        item.save()
        messages.success(request, "忙碌行程已儲存")
        warn_overlaps(request)
        return redirect("time_settings")
    return render(request, "time_form.html", {"form": form, "title": "編輯忙碌行程" if block else "新增單次忙碌行程"})

@login_required
@require_POST
def planner_preference(request):
    preference = PlannerPreference.objects.filter(user=request.user).first() or PlannerPreference(user=request.user)
    form = PreferenceForm(request.POST, instance=preference)
    if form.is_valid():
        form.save()
        messages.success(request, "排程偏好已更新")
    return redirect("time_settings")

@login_required
@require_POST
def delete_availability(request, pk):
    get_object_or_404(AvailabilityRule, pk=pk, user=request.user).delete()
    return redirect("time_settings")

@login_required
@require_POST
def delete_busy(request, pk):
    get_object_or_404(BusyBlock, pk=pk, user=request.user).delete()
    return redirect("time_settings")

PREVIEW_LIFETIME = timedelta(minutes=30)


def schedule_signature(items):
    return [[item["step"].pk, item["start"].isoformat(), item["end"].isoformat(), item.get("locked", False), item["log"].pk if item.get("log") else None] for item in items]


def calendar_query_time(value):
    """Read a wall-clock time selected in the calendar as Taiwan local time."""
    parsed = parse_datetime(value or "")
    if not parsed:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_default_timezone())
    return timezone.localtime(parsed)


def sitting(item, queryset):
    """The back-to-back slots in queryset that include item, in time order."""
    slots = list(queryset.order_by("start"))
    first = last = slots.index(item)
    while first and slots[first - 1].end == slots[first].start:
        first -= 1
    while last + 1 < len(slots) and slots[last + 1].start == slots[last].end:
        last += 1
    return slots[first:last + 1]


def pending_override(request):
    """Today's unsaved study-time choice. It is stored only when the preview is accepted."""
    raw = request.session.get("today_override")
    if not raw or raw["date"] != timezone.localdate().isoformat():
        return STORED
    if raw["minutes"] is None:
        return None
    return DailyOverride(user=request.user, date=timezone.localdate(), available_minutes=raw["minutes"], set_at=datetime.fromisoformat(raw["set_at"]))

@login_required
@require_POST
def today_time(request):
    form = TodayForm(request.POST)
    if not form.is_valid():
        messages.error(request, "請選擇今天還能讀多久")
        return redirect("dashboard")
    choice = form.cleaned_data["minutes"]
    request.session["today_override"] = {"date": timezone.localdate().isoformat(), "minutes": None if choice == "clear" else int(choice), "set_at": timezone.now().isoformat()}
    return redirect(reverse("schedule_preview") + "?today=1")

@login_required
def schedule_preview(request):
    now = timezone.now()
    if "today" not in request.GET:
        request.session.pop("today_override", None)
    override = pending_override(request)
    plan = active_plan(request.user)
    old_items = list(plan.items.select_related("step__task__course", "log")) if plan else []
    items, missing = build_preview(request.user, now=now, override=override)
    if "adjusted" not in request.GET:
        request.session.pop(preview_moves.KEY, None)
    moves = request.session.get(preview_moves.KEY, [])
    moved = preview_moves.apply_moves(items, moves)
    if moved is None:
        moves = []
        request.session.pop(preview_moves.KEY)
        messages.error(request, "條件已變更，剛才的手動改期已取消，請重新確認")
    else:
        items = moved
    request.session["schedule_preview"] = {"items": schedule_signature(items), "plan": plan.pk if plan else None, "at": now.isoformat()}
    conflicts = find_conflicts(request.user, items, missing, now)
    changes, new_starts = compare_plans(old_items, items, now) if plan else ([], set())
    upcoming = [item for item in items if not item["log"]]
    preference = PlannerPreference.objects.filter(user=request.user).first() or PlannerPreference()
    blocks = annotate_blocks(merge_slots(upcoming), new_starts, preference.buffer_hours)
    moved_to = {(step, datetime.fromisoformat(start)) for step, _, start in moves}
    for block in blocks:
        block["moved"] = any(block["step"].pk == step and block["start"] <= start < block["end"] for step, start in moved_to)
        block["movable"] = not block["locked"] and block["start"] >= now
    today = timezone.localdate(now)
    if override is STORED:
        shown_override = DailyOverride.objects.filter(user=request.user, date=today).first()
    else:
        shown_override = override
    locked_today = sum(slot_minutes(item["start"], item["end"]) for item in upcoming if item["locked"] and timezone.localdate(item["start"]) == today)
    return render(request, "schedule_preview.html", {
        "items": upcoming, "moves": moves, "missing": missing, "solvable": bool(solvable(missing)), "conflicts": conflicts, "plan": plan, "changes": changes,
        "days": group_by_day(blocks),
        "over_limit": bool(preference.session_minutes) and any(block["minutes"] > preference.session_minutes and not block["locked"] and block["step"].splittable for block in blocks),
        "daily_limit": preference.daily_minutes, "busy_days": sum(day["minutes"] > preference.daily_minutes for day in group_by_day(blocks)) if preference.daily_minutes else 0,
        "undated": Task.objects.current().filter(user=request.user, completed=False, paused=False, deadline=None),
        "paused_count": Task.objects.current().filter(user=request.user, completed=False, paused=True).count(),
        "planned_minutes": sum(slot_minutes(item["start"], item["end"]) for item in upcoming),
        "missing_minutes": sum(item["minutes"] for item in missing),
        "unlogged": sum(not item.log_id and item.end <= now and item.step.status != "done" for item in old_items),
        "override": shown_override, "override_pending": override is not STORED,
        "locked_over": bool(shown_override and locked_today > shown_override.available_minutes),
        "can_accept": not conflicts and bool(changes or override is not STORED or (upcoming and not plan)),
    })

def preview_address(request):
    """The preview page with the unsaved choices of this session."""
    query = [name for name, key in (("today=1", "today_override"), ("adjusted=1", preview_moves.KEY)) if request.session.get(key)]
    return reverse("schedule_preview") + ("?" + "&".join(query) if query else "")


@login_required
@require_POST
def move_preview(request):
    """Shift one block of the suggested plan. Nothing is stored in the calendar yet."""
    moves = request.session.get(preview_moves.KEY, [])
    if request.POST.get("action") == "reset":
        request.session.pop(preview_moves.KEY, None)
        messages.success(request, "已恢復系統的建議")
        return redirect(preview_address(request))
    step, start = request.POST.get("step", ""), calendar_query_time(request.POST.get("start"))
    target = calendar_query_time(f"{request.POST.get('date', '')}T{request.POST.get('time', '')}")
    if not step.isdigit() or not start or not target:
        messages.error(request, "請填寫新的日期和時間")
        return redirect(preview_address(request))
    now, override = timezone.now(), pending_override(request)
    suggested, missing = build_preview(request.user, now=now, override=override)
    before = preview_moves.apply_moves(suggested, moves)
    after = preview_moves.apply_move(before, int(step), start, target) if before is not None else None
    if after is None:
        messages.error(request, "找不到這個時段，請重新確認目前的安排")
    elif error := preview_moves.move_error(request.user, before, after, int(step), target, missing, override, now):
        messages.error(request, f"沒有改期：{error}")
    elif target != start:
        request.session[preview_moves.KEY] = [*moves, [int(step), start.isoformat(), target.isoformat()]]
        messages.success(request, "已調整這份候選安排，接受後才會存到週曆")
    return redirect(preview_address(request))


@login_required
@require_POST
def schedule_accept(request):
    expected = request.session.get("schedule_preview")
    if not expected:
        messages.error(request, "請先預覽排程")
        return redirect("schedule_preview")
    expected = dict(expected)
    created = expected.pop("at", None)
    override = pending_override(request)
    preview_url = preview_address(request)
    if "today_override" in request.session and override is STORED:
        request.session.pop("today_override")
        messages.error(request, "日期已變更，請重新預覽")
        return redirect(preview_address(request))
    if not created or timezone.now() - datetime.fromisoformat(created) > PREVIEW_LIFETIME:
        messages.error(request, "這份預覽已超過 30 分鐘，請確認更新後的安排")
        return redirect(preview_url)
    items, missing = build_preview(request.user, override=override)
    moves = request.session.get(preview_moves.KEY, [])
    items = preview_moves.apply_moves(items, moves)
    if items is None:
        messages.error(request, "排程內容已變更，請重新預覽後確認")
        return redirect(preview_url)
    if find_conflicts(request.user, items, missing, timezone.now()):
        messages.error(request, "有時段不符合目前的條件，請先處理再接受")
        return redirect(preview_url)
    with transaction.atomic():
        # Locking the user row makes a repeated submit wait, then fail the version check below.
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        plan = active_plan(request.user)
        current = {"items": schedule_signature(items), "plan": plan.pk if plan else None}
        if current != expected:
            messages.error(request, "排程內容已變更，請重新預覽後確認")
            return redirect(preview_url)
        PlanVersion.objects.filter(user=request.user, active=True).update(active=False)
        version = PlanVersion.objects.create(user=request.user, active=True, source="manual" if moves else "auto")
        ScheduleItem.objects.bulk_create([ScheduleItem(plan=version, step=item["step"], start=item["start"], end=item["end"], locked=item["locked"], log=item["log"]) for item in items])
        if override is None:
            DailyOverride.objects.filter(user=request.user, date=timezone.localdate()).delete()
        elif override is not STORED:
            DailyOverride.objects.update_or_create(user=request.user, date=override.date, defaults={"available_minutes": override.available_minutes, "set_at": override.set_at})
    request.session.pop("schedule_preview", None)
    request.session.pop("today_override", None)
    request.session.pop(preview_moves.KEY, None)
    messages.success(request, "已儲存新版讀書安排")
    return redirect("schedule_current")

@login_required
def log_progress(request, task_pk=None, pk=None, item_pk=None, log_pk=None):
    """Record progress for a scheduled block, for a step studied off-schedule, or edit a record."""
    now = timezone.now()
    log, items = None, []
    if log_pk:
        log = get_object_or_404(StudyLog.objects.select_related("step__task__course"), pk=log_pk, user=request.user)
        step = log.step
    elif item_pk:
        item = get_object_or_404(ScheduleItem.objects.select_related("step__task__course"), pk=item_pk, plan__user=request.user, plan__active=True)
        step = item.step
        if item.log_id:
            return redirect("edit_log", log_pk=item.log_id)
        if item.start > now:
            messages.error(request, "這段時間還沒開始，開始後才能登記進度")
            return redirect("schedule_item_edit", pk=item.pk)
        # Back-to-back slots of the same step are one sitting, so record them together.
        items = sitting(item, item.plan.items.filter(step=step, log__isnull=True, start__lte=now))
    else:
        step = get_object_or_404(Step.objects.select_related("task__course"), pk=pk, task_id=task_pk, user=request.user)
    timer = StudyTimer.objects.filter(user=request.user, step=step).first() if "timer" in request.GET and not log else None
    if log:
        initial = {"finished": step.status == "done", "remaining": step.left or None}
    else:
        minutes = timer.minutes if timer else sum(slot_minutes(i.start, i.end) for i in items) or 30
        initial = {"minutes": minutes, "remaining": max(step.left - minutes, 0) or None}
    form = StudyLogForm(request.POST or None, instance=log, initial=initial)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            if items and ScheduleItem.objects.filter(pk__in=[i.pk for i in items], log__isnull=False).exists():
                messages.error(request, "這段時間已經登記過進度")
                return redirect("dashboard")
            entry = form.save(commit=False)
            entry.user, entry.step = request.user, step
            entry.save()
            ScheduleItem.objects.filter(pk__in=[i.pk for i in items]).update(log=entry)
            if timer:
                timer.delete()
            step.remaining_minutes = form.cleaned_data["remaining"]
            step.status = "done" if form.cleaned_data["finished"] else "doing"
            step.save(update_fields=["remaining_minutes", "status"])
        return finish_log(request, step)
    return render(request, "log_form.html", {"form": form, "step": step, "log": log, "timer": timer, "sitting": {"start": items[0].start, "end": items[-1].end} if items else None})

def all_steps_done(task):
    return not task.completed and task.steps.exists() and not task.steps.exclude(status="done").exists()

def finish_log(request, step):
    """After recording, offer a new plan only when the remaining work no longer matches the calendar."""
    plan = active_plan(request.user)
    if plan:
        planned = sum(slot_minutes(i.start, i.end) for i in plan.items.filter(step=step, log__isnull=True, end__gt=timezone.now()))
        needed = (step.left + 29) // 30 * 30
        if planned != needed:
            messages.success(request, f"進度已登記。這個步驟還需 {step.left} 分鐘，週曆上已排 {planned} 分鐘，請確認重排結果。" if needed else "進度已登記，步驟已完成。多出來的時段可以重新安排。")
            return redirect("schedule_preview")
    messages.success(request, "進度已登記")
    return redirect("task_detail", pk=step.task_id) if all_steps_done(step.task) else redirect("dashboard")

@login_required
@require_POST
def delete_log(request, log_pk):
    log = get_object_or_404(StudyLog.objects.select_related("step"), pk=log_pk, user=request.user)
    step = log.step
    log.delete()
    messages.success(request, "紀錄已刪除，請重新確認剩餘分鐘與狀態")
    if step.archived_at:
        return redirect("task_detail", pk=step.task_id)
    return redirect("edit_step", task_pk=step.task_id, pk=step.pk)

@login_required
@require_POST
def toggle_step(request, task_pk, pk):
    step = get_object_or_404(Step, pk=pk, task_id=task_pk, user=request.user)
    if step.status == "done":
        step.status = "doing" if step.logs.exists() else "todo"
        if step.remaining_minutes == 0:
            step.remaining_minutes = 30
            messages.success(request, "步驟已重新開啟，先預留 30 分鐘，可在編輯步驟調整")
        else:
            messages.success(request, "步驟已重新開啟")
    else:
        step.status = "done"
        messages.success(request, "步驟已完成")
    step.save(update_fields=["status", "remaining_minutes"])
    return redirect("task_detail", pk=task_pk)

@login_required
def schedule_current(request):
    plan = PlanVersion.objects.filter(user=request.user, active=True).order_by("-created_at").first()
    items = list(plan.items.select_related("step", "step__task", "step__task__course", "log")) if plan else []
    first = timezone.localdate()
    days = []
    for offset in range(14):
        date = first + timedelta(days=offset)
        days.append({"date": date, "items": [item for item in items if timezone.localtime(item.start).date() == date]})
    events = calendar_events(request.user, items)
    legend = sorted({item.step.task.course for item in items} | {task.course for task in Task.objects.current().filter(user=request.user, completed=False, paused=False, deadline__isnull=False).select_related("course")}, key=lambda course: course.name)
    return render(request, "schedule_current.html", {"plan": plan, "items": items, "days": days, "events": events, "legend": legend, "busy_color": BUSY_COLOR})

def editable_slots(item, single):
    if single:
        return [item]
    return sitting(item, item.plan.items.filter(step=item.step, log__isnull=True, locked=item.locked))

def move_slots(slots, new_start, locked):
    """Shift slots that belong together, keeping the plan as it was in the history."""
    shift = new_start - slots[0].start
    with transaction.atomic():
        keep_version(slots[0].plan)
        for slot in slots:
            slot.start += shift
            slot.end += shift
            slot.locked = locked
            slot.save(update_fields=["start", "end", "locked"])

@login_required
def schedule_item_edit(request, pk):
    item = get_object_or_404(ScheduleItem.objects.select_related("step", "step__task", "plan"), pk=pk, plan__user=request.user, plan__active=True)
    if item.log_id:
        return redirect("edit_log", log_pk=item.log_id)
    single = "single" in request.GET and item.step.splittable
    slots = editable_slots(item, single)
    start, end, locked = slots[0].start, slots[-1].end, item.locked
    form = ScheduleItemForm(request.POST or None, instance=ScheduleItem(start=start, end=end, locked=locked))
    if request.method == "POST" and form.is_valid():
        new_start = form.cleaned_data["start"]
        if new_start != start:
            error = validate_move(slots[0], new_start, slots)
            if error:
                form.add_error("start", error)
        if not form.errors and (new_start != start or form.cleaned_data["locked"] != locked):
            move_slots(slots, new_start, form.cleaned_data["locked"])
        if not form.errors:
            messages.success(request, "讀書安排已更新")
            return redirect("schedule_current")
    return render(request, "schedule_item_form.html", {"item": item, "sources": item.step.sources.select_related("document"), "form": form, "can_log": start <= timezone.now(), "slots": slots, "single": single, "start": start, "end": end})

@login_required
@require_POST
def schedule_item_delete(request, pk):
    item = get_object_or_404(ScheduleItem, pk=pk, plan__user=request.user, plan__active=True)
    if item.log_id:
        messages.error(request, "這段時間已登記進度，不能移除")
    elif item.locked:
        messages.error(request, "請先解除鎖定，再移除安排")
    else:
        slots = editable_slots(item, "single" in request.POST and item.step.splittable)
        with transaction.atomic():
            keep_version(item.plan)
            ScheduleItem.objects.filter(pk__in=[slot.pk for slot in slots]).delete()
        messages.success(request, "這次安排已移除；步驟仍保留在課業中")
    return redirect("schedule_current")

@login_required
def schedule_item_add(request):
    plan = PlanVersion.objects.filter(user=request.user, active=True).order_by("-created_at").first()
    if not plan:
        messages.error(request, "請先預覽並接受一份讀書安排")
        return redirect("schedule_preview")
    initial = {}
    if request.method == "GET":
        start = calendar_query_time(request.GET.get("start"))
        if start:
            initial["start"] = start
        elif request.GET.get("date"):
            start = calendar_query_time(request.GET["date"] + "T19:00")
            if start:
                initial["start"] = start
    form = ScheduleAddForm(request.POST or None, user=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        step = form.cleaned_data["step"]
        start = form.cleaned_data["start"]
        scheduled = sum((item.end - item.start).total_seconds() for item in plan.items.filter(step=step, log__isnull=True, end__gt=timezone.now())) / 60
        # A step that cannot be split goes in as one block.
        length = 30 if step.splittable else (step.left + 29) // 30 * 30
        if scheduled + length > step.left + 29:
            form.add_error("step", "這個步驟的剩餘時間已排滿")
        else:
            item = ScheduleItem(plan=plan, step=step, start=start, end=start + timedelta(minutes=length))
            error = validate_move(item, start)
            if error:
                form.add_error("start", error)
            else:
                with transaction.atomic():
                    keep_version(plan)
                    ScheduleItem.objects.bulk_create([ScheduleItem(plan=plan, step=step, start=start + timedelta(minutes=offset), end=start + timedelta(minutes=offset + 30)) for offset in range(0, length, 30)])
                messages.success(request, f"已手動安排 {length} 分鐘")
                return redirect("schedule_current")
    return render(request, "schedule_add_form.html", {"form": form})
