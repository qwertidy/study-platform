"""Bring an earlier version of the study plan back, as far as today's conditions allow."""
from .plan_check import find_conflicts
from .scheduling import active_plan, slot_minutes


def needed_minutes(step):
    return (step.left + 29) // 30 * 30


def usable_slots(user, old, now):
    """(items, dropped): the restored plan, and [{"slot", "message"}] for what no longer fits.

    Everything recorded or already begun comes from the current plan; only the future changes.
    """
    plan = active_plan(user)
    current = plan.items.select_related("step__task__course", "log") if plan else []
    kept = [as_slot(item) for item in current if item.log_id or item.start <= now]
    planned = {}
    for slot in kept:
        if not slot["log"] and slot["end"] > now:
            planned[slot["step"].pk] = planned.get(slot["step"].pk, 0) + slot_minutes(slot["start"], slot["end"])
    wanted, dropped = [], []
    for item in old.items.filter(log=None, start__gt=now).select_related("step__task__course").prefetch_related("step__depends_on").order_by("start"):
        slot, step = as_slot(item), item.step
        length = slot_minutes(item.start, item.end)
        if step.status == "done" or step.task.completed or step.archived_at or step.task.archived_at:
            dropped.append({"slot": slot, "message": "步驟或課業已完成或封存"})
        elif planned.get(step.pk, 0) + length > needed_minutes(step):
            dropped.append({"slot": slot, "message": "剩餘時間變少，不再需要這一段"})
        else:
            planned[step.pk] = planned.get(step.pk, 0) + length
            wanted.append(slot)
    while True:  # leaving one slot out can leave a later step without its prerequisite
        steps = {slot["step"].pk: slot["step"] for slot in wanted}
        for step in list(steps.values()):
            steps.update({other.pk: other for other in step.depends_on.all() if other.status != "done"})
        missing = [{"step": step} for step in steps.values() if planned.get(step.pk, 0) < needed_minutes(step)]
        conflicts = find_conflicts(user, kept + wanted, missing, now)
        before = len(wanted)
        for conflict in conflicts:
            out = [s for s in wanted if s["step"].pk == conflict["slot"]["step"].pk and conflict["slot"]["start"] <= s["start"] < conflict["slot"]["end"]]
            wanted = [s for s in wanted if s not in out]
            for slot in out:
                planned[slot["step"].pk] -= slot_minutes(slot["start"], slot["end"])
            dropped += [conflict] if out else []
        if len(wanted) == before:
            break
    return sorted(kept + wanted, key=lambda s: s["start"]), sorted(dropped, key=lambda d: d["slot"]["start"])


def as_slot(item):
    return {"step": item.step, "start": item.start, "end": item.end, "locked": item.locked, "log": item.log}
