"""Changes the student makes to a suggested plan before accepting it. Kept in the session only."""
from datetime import datetime, timedelta
from django.utils import timezone
from .models import DailyOverride
from .plan_check import find_conflicts
from .presentation import merge_slots
from .scheduling import STORED, slot_minutes

KEY = "preview_moves"


def apply_move(items, step_id, start, new_start):
    """Items with one block (back-to-back slots of a step) shifted, or None if that block is not there."""
    block = next((b for b in merge_slots(items) if b["step"].pk == step_id and b["start"] == start and not b["locked"] and not b["log"]), None)
    if not block:
        return None
    shift = new_start - start
    return sorted(
        ({**i, "start": i["start"] + shift, "end": i["end"] + shift} if i["step"].pk == step_id and start <= i["start"] < block["end"] else i for i in items),
        key=lambda i: i["start"])


def apply_moves(items, moves):
    """All stored moves in order, or None when the suggested plan is no longer the one they were made for."""
    for step_id, start, new_start in moves:
        items = apply_move(items, step_id, datetime.fromisoformat(start), datetime.fromisoformat(new_start))
        if items is None:
            return None
    return items


def move_error(user, before, after, step_id, new_start, missing, override, now):
    """Why the moved block may not be there, or an empty string."""
    if new_start < now:
        return "不能安排到過去"
    if new_start > now + timedelta(days=14):
        return "只能安排在未來 14 天內"
    known = {(row["slot"]["step"].pk, row["message"]) for row in find_conflicts(user, before, missing, now)}
    fresh = [row for row in find_conflicts(user, after, missing, now) if (row["slot"]["step"].pk, row["message"]) not in known]
    if fresh:
        own = next((row for row in fresh if row["slot"]["step"].pk == step_id), None)
        return own["message"] if own else f"「{fresh[0]['slot']['step'].title}」會{fresh[0]['message']}"
    today = timezone.localdate(now)
    if override is STORED:
        override = DailyOverride.objects.filter(user=user, date=today).first()
    if override and timezone.localdate(new_start) == today:
        def used(items):
            return sum(slot_minutes(max(i["start"], override.set_at), i["end"]) for i in items if timezone.localdate(i["start"]) == today)
        if used(after) > max(override.available_minutes, used(before)):
            return "超過你設定的今天可用時間"
    return ""
