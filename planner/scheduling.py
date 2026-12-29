"""Preview a 14-day schedule using 30-minute slots."""
from datetime import timedelta
from django.utils import timezone
from .busy import busy_periods, study_windows
from .models import DailyOverride, PlannerPreference, PlanVersion, ScheduleItem, Step

SLOT = timedelta(minutes=30)
STORED = object()  # default: use the override saved in the database


def active_plan(user):
    return PlanVersion.objects.filter(user=user, active=True).order_by("-created_at").first()


def keep_version(plan):
    """Store the plan as it is now, before the student changes it by hand. Call inside a transaction."""
    PlanVersion.objects.select_for_update().get(pk=plan.pk)
    old = PlanVersion.objects.create(user=plan.user, active=False, source=plan.source)
    PlanVersion.objects.filter(pk=old.pk).update(created_at=plan.created_at)
    ScheduleItem.objects.bulk_create([ScheduleItem(plan=old, step=i.step, start=i.start, end=i.end, locked=i.locked, log=i.log) for i in plan.items.select_related("step", "log")])
    PlanVersion.objects.filter(pk=plan.pk).update(source="manual", created_at=timezone.now())


def slot_minutes(start, end):
    return max(0, int((end - start).total_seconds() // 60))


def kept_items(plan, now, end_date):
    """Slots a new version must not move: recorded, in progress, or locked in the future."""
    if not plan:
        return []
    items = [i for i in plan.items.select_related("step__task__course", "log") if i.log_id or (i.step.status != "done" and not i.step.task.completed and not i.step.archived_at and not i.step.task.archived_at)]
    kept, sitting = [], {}
    for item in items:
        running = not item.log_id and item.start < now < item.end
        # A step that cannot be split keeps the rest of the sitting that has already begun.
        follows = not item.step.splittable and not item.log_id and sitting.get(item.step_id) == item.start
        if running or follows:
            sitting[item.step_id] = item.end
        if item.log_id or running or follows or (item.locked and now <= item.start < end_date):
            kept.append(item)
    return kept


def free_slots(user, now, end_date):
    """Every open 30-minute start time in order, before any study work is placed."""
    blocks = busy_periods(user, now, end_date + timedelta(days=1))
    starts = []
    for cursor, closes in study_windows(user, now, now + timedelta(days=13)):
        while cursor + SLOT <= closes:
            if cursor >= now and not any(b.start < cursor + SLOT and cursor < b.end for b in blocks):
                starts.append(cursor)
            cursor += SLOT
    return starts


def build_preview(user, now=None, override=STORED):
    """Return (slots, missing). `override` is a DailyOverride (saved or not) or None."""
    now = now or timezone.now()
    today = timezone.localdate(now)
    end_date = now + timedelta(days=14)
    if override is STORED:
        override = DailyOverride.objects.filter(user=user, date=today).first()
    steps = list(Step.objects.filter(user=user, task__completed=False, task__archived_at=None, task__paused=False, task__deadline__isnull=False).exclude(status__in=["done", "paused"]).select_related("task", "task__course").prefetch_related("depends_on"))
    pending = {s.pk: (s.left + 29) // 30 for s in steps}
    step_by_id = {s.pk: s for s in steps}
    deps = {s.pk: [d.pk for d in s.depends_on.all() if d.status != "done"] for s in steps}
    blocked = blocked_steps(steps)

    result = []
    fixed_completion = {}
    for item in kept_items(active_plan(user), now, end_date):
        result.append({"id": item.pk, "step": item.step, "start": item.start, "end": item.end, "locked": item.locked, "log": item.log})
        # Recorded time is already reflected in the step's remaining minutes.
        if not item.log_id and item.step_id in pending:
            pending[item.step_id] = max(0, pending[item.step_id] - slot_minutes(item.start, item.end) // 30)
            fixed_completion[item.step_id] = max(fixed_completion.get(item.step_id, item.end), item.end)

    due = effective_deadlines(steps, deps, result, now)
    budget = None
    if override and override.date == today:
        used = sum(slot_minutes(max(x["start"], override.set_at), x["end"]) for x in result if timezone.localdate(x["start"]) == today)
        budget = max(0, override.available_minutes - used) // 30
    openings = [c for c in free_slots(user, now, end_date) if not any(x["start"] < c + SLOT and c < x["end"] for x in result)]

    preference = PlannerPreference.objects.filter(user=user).first() or PlannerPreference()
    ready = [s for s in steps if s.pk not in blocked]
    # A locked part of a step that cannot be split leaves no valid place for the rest.
    stuck = {x["step"].pk for x in result if x["locked"] and not x["log"] and not x["step"].splittable}
    ready = [s for s in ready if s.pk not in stuck]
    board = (ready, deps, due, openings, result, pending, fixed_completion, budget, today)
    reserved = reserve_blocks(ready, deps, due, openings, pending, board)
    placed, left = place(*board, reserved=reserved)
    score = plan_score(placed, left)
    # Daily and session limits are preferences: use them only if no work is lost or pushed towards its deadline.
    for daily, limit, rest in limit_choices(preference, openings):
        candidate = place(*board, reserved=reserved, daily=daily, limit=limit, rest=rest)
        if plan_score(*candidate) <= score:
            placed, left = candidate
            break
    missing = []
    for sid, count in left.items():
        if count:
            step = step_by_id[sid]
            if sid in blocked:
                why = {"reason": "前置步驟已暫停", "detail": f"「{'、'.join(blocked[sid])}」暫停中，恢復後才能安排這一步。"}
            elif sid in stuck:
                why = {"reason": "鎖定衝突", "detail": "這一步不可拆分，但已鎖定的時段不夠做完。請先解除鎖定，再重新排程。"}
            else:
                why = explain(step, ready, pending, left, deps, due, step_by_id, openings, budget, now, end_date)
            missing.append({"step": step, "minutes": count * 30, **why})
    return sorted(result + placed, key=lambda x: x["start"]), missing


def blocked_steps(steps):
    """{step id: titles of the paused steps it is waiting for}, directly or through other steps."""
    blocked = {s.pk: [d.title for d in s.depends_on.all() if d.status == "paused"] for s in steps}
    blocked = {pk: titles for pk, titles in blocked.items() if titles}
    changed = True
    while changed:
        changed = False
        for step in steps:
            reasons = [title for d in step.depends_on.all() for title in blocked.get(d.pk, [])]
            if step.pk not in blocked and reasons:
                blocked[step.pk] = list(dict.fromkeys(reasons))
                changed = True
    return blocked


def limit_choices(preference, openings):
    """(daily slots, session slots, rest) to try, strictest first.

    When the daily limit does not leave enough room, it is raised an hour at a time instead of dropped.
    """
    sessions = [(preference.session_minutes // 30, True), (preference.session_minutes // 30, False)] if preference.session_minutes else []
    if preference.daily_minutes:
        per_day = {}
        for cursor in openings:
            date = timezone.localdate(cursor)
            per_day[date] = per_day.get(date, 0) + 1
        for daily in range(preference.daily_minutes // 30, max(per_day.values(), default=0), 2):
            yield from ((daily, *session) for session in [*sessions, (None, False)])
    yield from ((None, *session) for session in sessions)


def runs(openings):
    """Openings grouped into unbroken stretches."""
    found = []
    for cursor in openings:
        if found and found[-1][-1] + SLOT == cursor:
            found[-1].append(cursor)
        else:
            found.append([cursor])
    return found


def reserve_blocks(steps, deps, due, openings, pending, board):
    """Start times to hold for steps that cannot be split, when filling in time order leaves them out."""
    reserved = {}
    whole = sorted((s for s in steps if not s.splittable and pending[s.pk] > 1), key=lambda s: (due[s.pk], s.pk))
    if not whole:
        return reserved
    score = plan_score(*place(*board))
    for step in whole:
        size = pending[step.pk]
        if not place(*board, reserved=reserved)[1][step.pk]:
            continue
        starts = {start for run in runs(openings) if len(run) >= size for start in (run[0], run[len(run) - size])}
        for start in sorted(starts):
            if start + size * SLOT > due[step.pk]:
                continue
            attempt = {**reserved, step.pk: start}
            result = plan_score(*place(*board, reserved=attempt))
            if result < score:
                reserved, score = attempt, result
    return reserved


def effective_deadlines(steps, deps, fixed, now, due=None):
    """When each step must be finished: its deadline, or earlier if a step that needs it is locked in place."""
    due = dict(due) if due else {s.pk: s.task.deadline for s in steps}
    limits = {}
    for item in fixed:
        if item["locked"] and not item["log"] and item["start"] >= now:
            limits[item["step"].pk] = min(limits.get(item["step"].pk, item["start"]), item["start"])
    queue = list(limits.items())
    while queue:
        pk, limit = queue.pop()
        for dep in deps.get(pk, []):
            if dep in due and limit < due[dep]:
                due[dep] = limit
                queue.append((dep, limit))
    return due


def plan_score(placed, left):
    """Lower is better: unplaced slots first, then slots in the last day before a deadline."""
    late = sum(x["end"] > x["step"].task.deadline - timedelta(hours=24) for x in placed)
    return sum(left.values()), late


def place(steps, deps, due, openings, fixed, pending, fixed_completion, budget, today, reserved=None, daily=None, limit=None, rest=False):
    """Fill the openings in time order, earliest deadline first.

    With `limit`, one step gets at most that many slots in a row. `rest` leaves a gap
    when no other step can take the next slot; otherwise the same step carries on.
    `daily` caps the slots of one day. `reserved` maps a step that cannot be split to
    a start time that is held for it. Steps that cannot be split are placed whole.
    """
    pending = dict(pending)
    placed = []
    before = {x["end"]: x["step"].pk for x in fixed if not x["log"]}
    after = {x["start"]: (x["step"].pk, x["end"]) for x in fixed if not x["log"]}
    starts = {x["end"]: x["start"] for x in fixed}
    per_day = {}
    for x in fixed:
        date = timezone.localdate(x["start"])
        per_day[date] = per_day.get(date, 0) + slot_minutes(x["start"], x["end"]) // 30
    if budget is not None:
        per_day.pop(today, None)  # today's own choice replaces the daily limit
    free = set(openings)
    held = {}
    by_id = {s.pk: s for s in steps}
    for pk, start in (reserved or {}).items():
        slots = [start + n * SLOT for n in range(pending[pk])]
        # Prerequisites have to finish before the held time.
        due = effective_deadlines(steps, deps, [{"step": by_id[pk], "start": start, "locked": True, "log": None}], start, due)
        held.update(dict.fromkeys(slots, pk))

    def run_length(pk, cursor):
        """Slots of this step that would touch if it were placed at cursor."""
        count, at = 1, cursor
        while before.get(at) == pk:
            count, at = count + 1, starts[at]
        at = cursor + SLOT
        while after.get(at, (None, None))[0] == pk:
            count, at = count + 1, after[at][1]
        return count

    def size(step):
        return 1 if step.splittable else pending[step.pk]

    def fits(step, cursor):
        """Whether the step, or all of it when it cannot be split, may start at cursor."""
        count, date = size(step), timezone.localdate(cursor)
        if cursor + count * SLOT > due[step.pk] or not all(pending[dep] == 0 and fixed_completion.get(dep, cursor) <= cursor for dep in deps[step.pk]):
            return False
        if any(at not in free or held.get(at, step.pk) != step.pk for at in (cursor + n * SLOT for n in range(count))):
            return False
        if date == today and budget is not None:
            return count <= budget
        # A block longer than the daily limit may still have a day of its own.
        used = per_day.get(date, 0)
        return daily is None or used + count <= daily or (count > daily and not used)

    for cursor in openings:
        if cursor not in free:
            continue
        holder = held.get(cursor)
        if holder and not fits(by_id[holder], cursor):
            held = {at: pk for at, pk in held.items() if pk != holder}  # its prerequisites did not finish in time
        candidates = [by_id[holder]] if held.get(cursor) else [s for s in steps if pending[s.pk] > 0 and s.pk not in held.values() and fits(s, cursor)]
        if limit:
            allowed = [s for s in candidates if not s.splittable or run_length(s.pk, cursor) <= limit]
            if allowed or rest:
                candidates = allowed
        if not candidates:
            continue
        # Earliest deadline first also leaves the largest possible margin before each deadline.
        chosen = min(candidates, key=lambda s: (due[s.pk], -s.task.importance, -pending[s.pk], s.pk))
        if limit and chosen.splittable and run_length(chosen.pk, cursor) == 1:
            # Finish a 30-minute start with a second slot of the same step where possible.
            current = [s for s in candidates if before.get(cursor) == s.pk and run_length(s.pk, cursor) == 2]
            chosen = current[0] if current else chosen
        count, date = size(chosen), timezone.localdate(cursor)
        for at in (cursor + n * SLOT for n in range(count)):
            placed.append({"step": chosen, "start": at, "end": at + SLOT, "locked": False, "log": None})
            before[at + SLOT], starts[at + SLOT] = chosen.pk, at
            free.discard(at)
        pending[chosen.pk] -= count
        per_day[date] = per_day.get(date, 0) + count
        if budget is not None and date == today:
            budget -= count
    return placed, pending


def explain(step, steps, pending, left, deps, due, step_by_id, openings, budget, now, end_date):
    """Say why a step did not fit. Only claim a shortage when the numbers prove it."""
    deadline = step.task.deadline
    if deadline <= now:
        return {"reason": "期限已過", "detail": "請先調整課業期限，才能重新安排。"}
    if deadline > end_date:
        return {"reason": "超出 14 天", "detail": "未來 14 天的空檔已排滿，期限還沒到，之後重新排程時會再安排。"}
    if due[step.pk] < deadline:
        return {"reason": "鎖定衝突", "detail": f"後續步驟已鎖定在 {timezone.localtime(due[step.pk]):%m/%d %H:%M}，這一步在那之前排不完。"}
    today = timezone.localdate(now)
    usable = [c for c in openings if c + SLOT <= deadline]
    if not step.splittable:
        lengths = [len(run) if budget is None or timezone.localdate(run[0]) != today else min(len(run), budget) for run in runs(usable)]
        longest = max(lengths, default=0)
        if longest < pending[step.pk]:
            return {"reason": "沒有夠長的空檔", "detail": f"這一步不可拆分，需要連續 {pending[step.pk] * 30} 分鐘；期限前最長的空檔是 {longest * 30} 分鐘。"}
    if budget is not None:
        todays = sum(timezone.localdate(c) == today for c in usable)
        capacity = len(usable) - todays + min(todays, budget)
    else:
        capacity = len(usable)
    needed = sum(pending[s.pk] for s in steps if s.task.deadline <= deadline)
    if needed > capacity:
        return {"reason": "空檔不足", "short": (needed - capacity) * 30, "free": capacity * 30, "needed": needed * 30, "detail": ""}
    waiting = [step_by_id[dep].title for dep in deps[step.pk] if left.get(dep)]
    if waiting:
        return {"reason": "等待前置步驟", "detail": f"「{'、'.join(waiting)}」還沒排完，這一步無法開始。"}
    if not step.splittable:
        return {"reason": "沒有夠長的空檔", "detail": "夠長的空檔已排給其他工作或前置步驟。可以增加可用時間，或允許拆分這一步。"}
    return {"reason": "原因待檢查", "detail": "總空檔足夠，但時段的先後順序或鎖定安排讓它排不進去。"}
