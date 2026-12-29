"""Everything the study calendar shows, in the form FullCalendar reads."""
from datetime import timedelta
from django.urls import reverse
from django.utils import timezone
from .models import AvailabilityRule, BusyBlock, ExtraAvailability, RecurringBusyBlock, Task
from .presentation import merge_slots, plan_slots, readable_text, soften

BUSY_COLOR = "#5f6b66"
FREE_COLOR = "#4fb98a"  # FullCalendar draws background events mostly transparent


def local(value):
    return timezone.localtime(value).strftime("%Y-%m-%dT%H:%M:%S")


def painted(color):
    return {"color": color, "contrastColor": readable_text(color)}


def weekly(weekday, start, end):
    return {"daysOfWeek": [(weekday + 1) % 7], "startTime": start.strftime("%H:%M"), "endTime": end.strftime("%H:%M")}  # FullCalendar counts from Sunday


def study_events(items):
    for block in merge_slots(plan_slots(items)):
        course = block["step"].task.course
        yield {
            "title": f"{'✓ ' if block['log'] else '🔒 ' if block['locked'] else ''}{course.name}｜{block['step'].title}",
            "start": local(block["start"]), "end": local(block["end"]), "course": course.pk,
            "url": reverse("edit_log", args=[block["log"].pk]) if block["log"] else reverse("schedule_item_edit", args=[block["first_id"]]),
            **({} if block["log"] or block["locked"] else {"editable": True, "move": reverse("drag_item", args=[block["first_id"]])}),
            **painted(soften(course.color) if block["log"] else course.color),
        }


def recurring_events(rule):
    """The weekly series, cut around dates that were cancelled or moved."""
    base = {"title": f"忙碌｜{rule.title}", "url": reverse("edit_recurring", args=[rule.pk]), **painted(BUSY_COLOR)}
    begin = rule.start_date
    for item in rule.exceptions.all():
        if begin < item.date:
            yield {**base, **weekly(rule.weekday, rule.start, rule.end), "startRecur": begin.isoformat(), "endRecur": item.date.isoformat()}
        if item.start:
            yield {**base, "start": f"{item.date}T{item.start:%H:%M:%S}", "end": f"{item.date}T{item.end:%H:%M:%S}"}
        begin = item.date + timedelta(days=1)
    if not rule.until or begin <= rule.until:
        yield {**base, **weekly(rule.weekday, rule.start, rule.end), "startRecur": begin.isoformat(), **({"endRecur": (rule.until + timedelta(days=1)).isoformat()} if rule.until else {})}


def free_events(rules):
    """Weekly study time; the ordinary rules are left out during special periods."""
    periods = sorted({(rule.start_date, rule.until) for rule in rules if rule.start_date})
    gaps, begin = [], None
    for first, last in periods:
        if begin is None or begin < first:
            gaps.append((begin, first))
        begin = max(begin or last, last + timedelta(days=1))
    gaps.append((begin, None))
    for rule in rules:
        for begin, end in [(rule.start_date, rule.until + timedelta(days=1))] if rule.start_date else gaps:
            yield {**weekly(rule.weekday, rule.start, rule.end), **({"startRecur": begin.isoformat()} if begin else {}), **({"endRecur": end.isoformat()} if end else {})}


def calendar_events(user, items):
    events = list(study_events(items))
    events += [{"title": f"忙碌｜{block.title}", "start": local(block.start), "end": local(block.end), "url": reverse("edit_busy", args=[block.pk]), **painted(BUSY_COLOR)} for block in BusyBlock.objects.filter(user=user)]
    for rule in RecurringBusyBlock.objects.filter(user=user).prefetch_related("exceptions"):
        events += recurring_events(rule)
    events += [{
        "title": f"截止 {timezone.localtime(task.deadline):%H:%M}｜{task.title}", "start": timezone.localdate(task.deadline).isoformat(), "allDay": True,
        "course": task.course_id, "url": reverse("task_detail", args=[task.pk]), **painted(task.course.color),
    } for task in Task.objects.current().filter(user=user, completed=False, paused=False, deadline__isnull=False).select_related("course")]
    free = {"display": "background", "color": FREE_COLOR}
    events += [{**free, **event} for event in free_events(list(AvailabilityRule.objects.filter(user=user)))]
    events += [{**free, "start": local(extra.start), "end": local(extra.end)} for extra in ExtraAvailability.objects.filter(user=user)]
    return events
