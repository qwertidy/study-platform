"""One-off and weekly busy periods, in the single shape the scheduler and checks need."""
from datetime import datetime, timedelta
from typing import NamedTuple
from django.utils import timezone
from .models import AvailabilityRule, BusyBlock, ExtraAvailability, RecurringBusyBlock


class Period(NamedTuple):
    title: str
    start: datetime
    end: datetime


def occurrences(rule, start, end):
    """Dates of a weekly rule that overlap start..end."""
    date = max(rule.start_date, timezone.localdate(start))
    date += timedelta(days=(rule.weekday - date.weekday()) % 7)
    last = min(rule.until or timezone.localdate(end), timezone.localdate(end))
    changed = {item.date: item for item in rule.exceptions.all()}
    while date <= last:
        times = changed.get(date, rule)
        if times.start:  # an exception without times cancels this date
            period = Period(rule.title, timezone.make_aware(datetime.combine(date, times.start)), timezone.make_aware(datetime.combine(date, times.end)))
            if period.start < end and period.end > start:
                yield period
        date += timedelta(days=7)


def busy_periods(user, start, end):
    periods = [Period(b.title, b.start, b.end) for b in BusyBlock.objects.filter(user=user, start__lt=end, end__gt=start)]
    for rule in RecurringBusyBlock.objects.filter(user=user).prefetch_related("exceptions"):
        periods.extend(occurrences(rule, start, end))
    return periods


def rules_on(rules, date):
    """The weekly rules that count on a date. A special period, such as a holiday, replaces the ordinary rules."""
    special = [rule for rule in rules if rule.start_date and rule.start_date <= date <= rule.until]
    return [rule for rule in special or [rule for rule in rules if not rule.start_date] if rule.weekday == date.weekday()]


def study_windows(user, start, end):
    """Weekly and extra study time between two moments, as merged (start, end) pairs in time order."""
    windows = [(extra.start, extra.end) for extra in ExtraAvailability.objects.filter(user=user, start__lt=end, end__gt=start)]
    rules = list(AvailabilityRule.objects.filter(user=user))
    date = timezone.localdate(start)
    while date <= timezone.localdate(end):
        windows += [tuple(timezone.make_aware(datetime.combine(date, clock)) for clock in (rule.start, rule.end)) for rule in rules_on(rules, date)]
        date += timedelta(days=1)
    merged = []
    for opens, closes in sorted(windows):
        if merged and opens <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], closes))
        else:
            merged.append((opens, closes))
    return merged
