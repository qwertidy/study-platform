"""What could be changed when the work does not fit, each checked by planning again with the change.

No AI is involved. A change is made inside a transaction that is rolled back, so the figures shown to the
student come from the same scheduler that will run after the student agrees.
"""
from datetime import datetime, time, timedelta
from django.db import transaction
from django.utils import timezone
from .busy import busy_periods, study_windows
from .models import ExtraAvailability, Step, Task
from .scheduling import SLOT, STORED, build_preview, slot_minutes
from .templatetags.planner_ui import duration

# Work that no change of time can place, or that can simply wait for a later plan.
OTHER_REASONS = {"期限已過", "超出 14 天", "前置步驟已暫停"}
MAX_BLOCKS = 5
MAX_CUT = 0.3  # share of the work of one task that may be suggested to leave out
MORE_DAYS = (1, 2, 3, 5, 7)


class OptionGone(Exception):
    """The data has changed since the option was calculated."""


def solvable(missing):
    return [row for row in missing if row["reason"] not in OTHER_REASONS]


def shortage(missing):
    return sum(row["minutes"] for row in solvable(missing))


def apply_change(user, kind, data):
    """Carry out one option. Used for the trial as well as for the real change. Call inside a transaction."""
    if kind == "extra":
        for start, end in data:
            start, end = datetime.fromisoformat(start), datetime.fromisoformat(end)
            if end <= timezone.now():
                raise OptionGone
            ExtraAvailability.objects.get_or_create(user=user, start=start, end=end)
    elif kind == "split":
        if not Step.objects.filter(user=user, pk=data, splittable=False).update(splittable=True):
            raise OptionGone
    elif kind == "shorten":
        for pk, before, after in data:
            step = Step.objects.filter(user=user, pk=pk).first()
            if not step or step.left != before:
                raise OptionGone
            if step.remaining_minutes is None:
                step.minutes, step.original_minutes = after, None
            else:
                step.remaining_minutes = after
            step.save(update_fields=["minutes", "original_minutes", "remaining_minutes"])
    elif kind == "pause":
        if not Task.objects.current().filter(user=user, pk=data, completed=False, paused=False).update(paused=True):
            raise OptionGone
    elif kind == "extend":  # only tried out: the student changes a deadline on the task itself
        Task.objects.filter(user=user, pk=data[0]).update(deadline=datetime.fromisoformat(data[1]))


def try_change(user, kind, data, now, override):
    """What would still be missing after the change. Nothing is stored."""
    with transaction.atomic():
        apply_change(user, kind, data)
        missing = build_preview(user, now=now, override=override)[1]
        transaction.set_rollback(True)
    return missing


def clock(start, end):
    start, end = timezone.localtime(start), timezone.localtime(end)
    return f"{start.month}/{start.day}（{'一二三四五六日'[start.weekday()]}）{start:%H:%M}–{end:%H:%M}"


def day(moment):
    moment = timezone.localtime(moment)
    return f"{moment.month}/{moment.day} {moment:%H:%M}"


def open_gaps(user, now, until, skip_today):
    """(start, end, follows study time, precedes study time) outside the study time: evenings, and daytime at weekends.

    Daytime on weekdays is left out, because classes may not have been entered.
    """
    study = study_windows(user, now, until)
    busy = [(block.start, block.end) for block in busy_periods(user, now, until)] + study
    windows = {moment for pair in study for moment in pair}
    first = now + timedelta(minutes=30)
    date, found = timezone.localdate(now), []
    if skip_today:
        date += timedelta(days=1)
    while date <= timezone.localdate(until):
        opens = timezone.make_aware(datetime.combine(date, time(9 if date.weekday() > 4 else 18)))
        closes = min(until, timezone.make_aware(datetime.combine(date, time(22, 30))))
        cursor, start = opens, None
        while cursor < closes:
            free = cursor >= first and cursor + SLOT <= closes and not any(a < cursor + SLOT and cursor < b for a, b in busy)
            if free and start is None:
                start = cursor
            if start is not None and (not free or cursor + SLOT >= closes):
                end = cursor + SLOT if free else cursor
                found.append((start, end, start in windows, end in windows))
                start = None
            cursor += SLOT
        date += timedelta(days=1)
    return found


def extra_blocks(user, rows, now, skip_today, hours):
    """Study time to add before the deadlines, next to the usual study time where possible."""
    need = timedelta(minutes=sum(row["minutes"] for row in rows))
    deadlines = [row["step"].task.deadline for row in rows]
    # A step that cannot be split needs one block that is long enough.
    longest = max([timedelta(hours=hours), *(timedelta(minutes=row["minutes"]) for row in rows if not row["step"].splittable)])
    gaps = open_gaps(user, now, max(deadlines), skip_today)
    gaps.sort(key=lambda gap: (gap[1] > min(deadlines), not (gap[2] or gap[3]), gap[0]))
    blocks, days = [], set()
    for start, end, after_study, before_study in gaps:
        date = timezone.localdate(start)
        if need <= timedelta() or len(blocks) == MAX_BLOCKS:
            break
        if date in days:
            continue
        length = min(end - start, need, longest)
        blocks.append((end - length, end) if before_study and not after_study else (start, start + length))
        days.add(date)
        need -= length
    return sorted(blocks)


def cuts(user, rows):
    """[[step, minutes now, minutes after]] that leave out the missing part of each task, when it is small enough."""
    changes = []
    for task in {row["step"].task_id for row in rows}:
        cut = sum(row["minutes"] for row in rows if row["step"].task_id == task)
        steps = [step for step in Step.objects.filter(user=user, task=task).exclude(status__in=["done", "paused"]) if step.left]
        sizes = {step.pk: (step.left + 29) // 30 * 30 for step in steps}
        if cut > sum(sizes.values()) * MAX_CUT:
            continue
        while cut > 0:
            largest = max(sizes, key=lambda pk: sizes[pk])
            if sizes[largest] <= 30:
                break
            sizes[largest] -= 30
            cut -= 30
        if cut <= 0:
            changes += [[step.pk, step.left, sizes[step.pk]] for step in steps if sizes[step.pk] < step.left]
    return changes


def find_options(user, now=None, override=STORED):
    """{"short": minutes, "rows": missing steps, "options": [...]}; the options that solve most come first."""
    now = now or timezone.now()
    missing = build_preview(user, now=now, override=override)[1]
    rows, short = solvable(missing), shortage(missing)
    if not rows:
        return {"short": 0, "rows": [], "options": []}
    options = []

    def left_after(kind, data):
        return shortage(try_change(user, kind, data, now, override))

    def offer(kind, data, title, lines, cost, left=None, task=None):
        left = left_after(kind, data) if left is None else left
        if left < short:
            options.append({"kind": kind, "data": data, "title": title, "lines": lines, "cost": cost, "left": left, "task": task})

    def data_of(chosen):
        return [[start.isoformat(), end.isoformat()] for start, end in chosen]

    limited = override not in (None, STORED) or has_choice_today(user, now, override)
    blocks, left = [], short
    for hours in (2, 3, 4):  # longer days only when shorter ones are not enough
        longer = extra_blocks(user, rows, now, limited, hours)
        if left and longer and (rest := left_after("extra", data_of(longer))) < left:
            blocks, left = longer, rest
    if blocks:
        for block in list(reversed(blocks)):  # one longer evening may already be enough
            fewer = [other for other in blocks if other != block]
            if fewer and (rest := left_after("extra", data_of(fewer))) <= left:
                blocks, left = fewer, rest
        total = sum(slot_minutes(*block) for block in blocks)
        offer("extra", data_of(blocks), f"增加 {duration(total)}的讀書時間", [clock(*block) for block in blocks], "只影響列出的日期。請先確認這些時間真的有空。", left)

    for step in {row["step"].pk: row["step"] for row in rows if not row["step"].splittable}.values():
        offer("split", step.pk, f"允許拆分「{step.title}」", [f"{duration(step.left)}可以分成幾段完成"], "不適合模擬考這類需要一次做完的工作。")

    changes = cuts(user, rows)
    if changes:
        names = {step.pk: step for step in Step.objects.filter(pk__in=[change[0] for change in changes]).select_related("task")}
        offer("shorten", changes, "縮短部分步驟的時間", [f"「{names[pk].task.title}」的「{names[pk].title}」從 {duration(before)}改為 {duration(after)}" for pk, before, after in changes], "需要減少做的內容，或做得比較簡單。")

    short_tasks = {row["step"].task_id: row["step"].task for row in rows}
    lowest = min(task.importance for task in short_tasks.values())
    others = Task.objects.current().filter(user=user, completed=False, paused=False, deadline__gt=now, importance__lte=lowest).exclude(pk__in=short_tasks).select_related("course").prefetch_related("steps")
    others = sorted((task for task in others if any(step.left for step in task.steps.all())), key=lambda task: (task.importance, sum(step.left for step in task.steps.all())))[:6]
    tried = [(left_after("pause", task.pk), number, task) for number, task in enumerate(others)]
    if tried:
        left, _, task = min(tried, key=lambda entry: entry[:2])
        offer("pause", task.pk, f"先暫停「{task.title}」", [f"{task.course.name}，{day(task.deadline)} 截止，重要程度{task.get_importance_display()}"], "暫停後不會安排這項課業，期限不變，之後要記得恢復。", left)

    for task in sorted((task for task in short_tasks.values() if task.kind != "exam"), key=lambda task: task.deadline)[:2]:
        for days in MORE_DAYS:
            later = task.deadline + timedelta(days=days)
            after = try_change(user, "extend", [task.pk, later.isoformat()], now, override)
            if not any(row["step"].task_id == task.pk for row in after):  # also not merely moved beyond the 14 days
                offer("extend", [task.pk, later.isoformat()], f"「{task.title}」延後 {days} 天", [f"{day(task.deadline)} 改到 {day(later)}"], "只有老師同意延期時才適用。", shortage(after), task.pk)
                break
    order = ["extra", "split", "shorten", "pause", "extend"]
    options.sort(key=lambda option: (option["left"], order.index(option["kind"])))
    return {"short": short, "rows": rows, "options": options}


def has_choice_today(user, now, override):
    """Whether the student has said how long to study today; more time today would be ignored."""
    return override is STORED and user.dailyoverride_set.filter(date=timezone.localdate(now)).exists()
