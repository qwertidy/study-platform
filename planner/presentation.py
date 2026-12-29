"""Shape planner data for templates. Nothing here writes to the database."""
from datetime import timedelta
from django.utils import timezone
from .models import AvailabilityRule
from .scheduling import active_plan

DAY_START, DAY_END = 6 * 60, 24 * 60  # the weekly strip shows 06:00 to 24:00


def readable_text(color):
    """Pick dark or white text, whichever contrasts more with a #rrggbb background."""
    try:
        channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    except (ValueError, IndexError):
        return "#ffffff"
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    luminance = 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    return "#ffffff" if 1.05 / (luminance + 0.05) >= (luminance + 0.05) / 0.066 else "#16241f"


def deadline_status(task, now=None):
    now = now or timezone.now()
    if task.archived_at:
        return "已封存", ""
    if task.completed:
        return "已完成", "done"
    if task.paused:
        return "已暫停", ""
    if not task.deadline:
        return "期限待確認", "late"
    days = (timezone.localdate(task.deadline) - timezone.localdate(now)).days
    if task.deadline < now:
        return "已逾期", "late"
    if days == 0:
        return "今天截止", "soon"
    if days == 1:
        return "明天截止", "soon"
    return f"還有 {days} 天", "soon" if days <= 3 else "ok"


def summarize_task(task, steps, now=None):
    done = sum(step.status == "done" for step in steps)
    label, urgency = deadline_status(task, now)
    return {
        "task": task,
        "done": done,
        "total": len(steps),
        "percent": round(done * 100 / len(steps)) if steps else 0,
        "remaining": 0 if task.completed else sum(step.left for step in steps),
        "due_label": label,
        "urgency": urgency,
    }


def merge_slots(items):
    """Join back-to-back slots of one step, so 19:00-19:30 and 19:30-20:00 read as one block."""
    blocks = []
    for item in items:
        last = blocks[-1] if blocks else None
        if last and last["step"].pk == item["step"].pk and last["end"] == item["start"] and last["locked"] == item["locked"] and last["log"] == item.get("log"):
            last["end"] = item["end"]
        else:
            blocks.append({key: item.get(key) for key in ("step", "start", "end", "locked", "log")} | {"first_id": item.get("id")})
    for block in blocks:
        block["minutes"] = int((block["end"] - block["start"]).total_seconds() // 60)
    return blocks


def plan_slots(plan_items):
    return [{"step": i.step, "start": i.start, "end": i.end, "locked": i.locked, "log": i.log, "id": i.pk} for i in plan_items]


def group_by_day(blocks):
    days = []
    for block in blocks:
        date = timezone.localdate(block["start"])
        if not days or days[-1]["date"] != date:
            days.append({"date": date, "blocks": [], "minutes": 0})
        days[-1]["blocks"].append(block)
        days[-1]["minutes"] += block["minutes"]
    return days


def study_focus(user, now=None):
    """Today's blocks, earlier blocks with no progress recorded, and the next upcoming block."""
    now = now or timezone.now()
    today = timezone.localdate(now)
    plan = active_plan(user)
    if not plan:
        return {"plan": None, "blocks": [], "missed": [], "next": None, "minutes": 0}
    items = plan.items.filter(step__task__completed=False, step__task__paused=False).select_related("step__task__course", "log")
    items = [item for item in items if item.log_id or item.step.status not in ("done", "paused")]
    blocks = merge_slots(plan_slots(items))
    for block in blocks:
        block["started"] = block["start"] <= now
    todays = [b for b in blocks if timezone.localdate(b["start"]) == today]
    upcoming = [b for b in blocks if b["start"] > now and not b["log"]]
    return {
        "plan": plan, "blocks": todays,
        "missed": [b for b in blocks if b["end"] <= now and not b["log"]],
        "next": upcoming[0] if upcoming else None,
        "minutes": sum(b["minutes"] for b in todays if not b["log"]),
    }


def compare_plans(old_items, new_slots, now):
    """List what accepting new_slots would change, one row per step.

    Unrecorded past slots count as "before", so missed work shows where it moved to.
    """
    new_keys = {(s["step"].pk, s["start"], s["end"]) for s in new_slots}
    old = [s for s in plan_slots(old_items) if not s["log"] and not (s["end"] <= now and s["step"].status == "done")]
    old_keys = {(s["step"].pk, s["start"], s["end"]) for s in plan_slots(old_items)}
    before = merge_slots([s for s in old if (s["step"].pk, s["start"], s["end"]) not in new_keys])
    after = merge_slots([s for s in new_slots if (s["step"].pk, s["start"], s["end"]) not in old_keys])
    rows = {}
    for side, blocks in (("before", before), ("after", after)):
        for block in blocks:
            row = rows.setdefault(block["step"].pk, {"step": block["step"], "before": [], "after": []})
            row[side].append(block)
    for row in rows.values():
        row["kind"] = "移動" if row["before"] and row["after"] else "新增" if row["after"] else "移除"
    return list(rows.values()), {key[:2] for key in new_keys - old_keys}


def annotate_blocks(blocks, new_starts, buffer_hours):
    """Mark new blocks, blocks close to the deadline, and rounded-up estimates."""
    seen = set()
    for block in blocks:
        step = block["step"]
        block["is_new"] = any(pk == step.pk and block["start"] <= start < block["end"] for pk, start in new_starts)
        block["tight"] = bool(buffer_hours and step.task.deadline) and block["end"] > step.task.deadline - timedelta(hours=buffer_hours)
        if step.pk not in seen and step.left % 30:
            block["estimate"] = step.left
        seen.add(step.pk)
    return blocks


def soften(color):
    """Blend a #rrggbb colour towards white, for finished calendar entries."""
    try:
        return "#" + "".join(f"{round(int(color[i:i + 2], 16) * 0.3 + 255 * 0.7):02x}" for i in (1, 3, 5))
    except (ValueError, IndexError):
        return "#dddddd"


def weekly_strip(rules):
    """One row per weekday, with each available period positioned as a percentage of the visible day."""
    span = DAY_END - DAY_START
    rows = [{"label": label, "rules": [], "minutes": 0} for _, label in AvailabilityRule.WEEKDAYS]
    for rule in rules:
        start = rule.start.hour * 60 + rule.start.minute
        end = rule.end.hour * 60 + rule.end.minute
        left, right = max(start, DAY_START), min(max(end, DAY_START), DAY_END)
        rows[rule.weekday]["rules"].append({"rule": rule, "left": round((left - DAY_START) * 100 / span, 2), "width": round(max(right - left, 0) * 100 / span, 2)})
        rows[rule.weekday]["minutes"] += end - start
    return rows
