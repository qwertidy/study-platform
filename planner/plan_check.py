"""Check a finished plan against every hard rule, independently of how it was built."""
from datetime import datetime, timedelta
from django.utils import timezone
from .busy import busy_periods, rules_on
from .models import AvailabilityRule, ExtraAvailability


def available_periods(user, start, end):
    """Study windows as merged (start, end) pairs: weekly rules plus time added for one date."""
    extras = list(ExtraAvailability.objects.filter(user=user))
    periods = []
    date, last = timezone.localdate(start), timezone.localdate(end)
    rules = list(AvailabilityRule.objects.filter(user=user))
    while date <= last:
        weekly = [tuple(timezone.make_aware(datetime.combine(date, clock)) for clock in (r.start, r.end)) for r in rules_on(rules, date)]
        for opens, closes in sorted(weekly + [(e.start, e.end) for e in extras if timezone.localdate(e.start) == date]):
            if periods and opens <= periods[-1][1]:
                periods[-1][1] = max(periods[-1][1], closes)
            else:
                periods.append([opens, closes])
        date += timedelta(days=1)
    return periods


def find_conflicts(user, slots, missing, now):
    """Return [{"slot", "message"}] for upcoming slots that break a rule.

    Newly placed slots should never appear here. Locked ones can, after a deadline,
    an availability window or a busy period has changed.
    """
    coming = sorted((s for s in slots if not s["log"] and s["start"] >= now), key=lambda s: s["start"])
    if not coming:
        return []
    end = max(s["end"] for s in coming)
    windows = available_periods(user, now, end)
    busy = busy_periods(user, now, end)
    unfinished = {row["step"].pk for row in missing}
    finish = {}
    for slot in slots:
        if not slot["log"]:
            finish[slot["step"].pk] = max(finish.get(slot["step"].pk, slot["end"]), slot["end"])
    runs = {}  # upcoming (first start, last end, minutes) of steps that must be done in one go
    for slot in slots:
        if not slot["log"] and not slot["step"].splittable:
            first, last, length = runs.get(slot["step"].pk, (slot["start"], slot["end"], timedelta()))
            runs[slot["step"].pk] = (min(first, slot["start"]), max(last, slot["end"]), length + slot["end"] - slot["start"])
    found = []
    for slot in coming:
        step, start, stop = slot["step"], slot["start"], slot["end"]
        block = next((b for b in busy if b.start < stop and start < b.end), None)
        waiting = [d.title for d in step.depends_on.all() if d.status != "done" and (d.pk in unfinished or d.pk not in finish or finish[d.pk] > start)]
        if step.status == "paused" or step.task.paused:
            message = "步驟或課業已暫停"
        elif not step.task.deadline:
            message = "課業的期限還沒確認"
        elif stop > step.task.deadline:
            message = f"超過課業期限（{timezone.localtime(step.task.deadline):%m/%d %H:%M}）"
        elif block:
            message = f"和忙碌行程「{block.title}」重疊"
        elif not any(opens <= start and stop <= closes for opens, closes in windows):
            message = "不在可用時間內"
        elif any(other is not slot and other["start"] < stop and start < other["end"] for other in slots):
            message = "和其他讀書安排重疊"
        elif waiting:
            message = f"前置步驟「{'、'.join(waiting)}」無法在這之前排完"
        elif step.pk in runs and runs[step.pk][1] - runs[step.pk][0] != runs[step.pk][2]:
            message = "這個步驟不可拆分，但時段沒有連在一起"
        elif step.pk in runs and step.pk in unfinished:
            message = "這個步驟不可拆分，這段時間不夠做完"
        else:
            continue
        last = found[-1] if found else None
        if last and last["slot"]["step"].pk == step.pk and last["message"] == message and last["slot"]["end"] == start:
            last["slot"] = {**last["slot"], "end": stop}
        else:
            found.append({"slot": slot, "message": message})
    return found
