"""What was studied in one week, and how much room the next seven days have."""
from datetime import timedelta
from django.utils import timezone
from .busy import busy_periods, study_windows
from .models import DailyOverride, StudyLog, Task
from .scheduling import active_plan, slot_minutes
from .templatetags.planner_ui import duration


def study_date(log):
    """The day of the calendar block, or the day of recording for work done off-schedule."""
    starts = [item.start for item in log.items.all()]
    return timezone.localdate(min(starts) if starts else log.created_at)


def week_review(user, monday):
    before = monday - timedelta(days=7)
    logs = StudyLog.objects.filter(user=user, created_at__date__gte=before).select_related("step__task__course").prefetch_related("items")
    dated = sorted(((study_date(log), log) for log in logs), key=lambda pair: (pair[0], pair[1].created_at))
    week = [(date, log) for date, log in dated if monday <= date < monday + timedelta(days=7)]
    total = sum(log.minutes for _, log in week)
    days = []
    for offset in range(7):
        date = monday + timedelta(days=offset)
        days.append({"date": date, "minutes": sum(log.minutes for day, log in week if day == date)})
    longest = max(day["minutes"] for day in days)
    for day in days:
        day["percent"] = round(day["minutes"] * 100 / longest) if longest else 0
    courses = {}
    for _, log in week:
        row = courses.setdefault(log.step.task.course_id, {"course": log.step.task.course, "minutes": 0})
        row["minutes"] += log.minutes
    for row in courses.values():
        row["percent"] = round(row["minutes"] * 100 / total) if total else 0
    return {
        "total": total, "previous": sum(log.minutes for date, log in dated if before <= date < monday),
        "days": days, "courses": sorted(courses.values(), key=lambda row: -row["minutes"]),
        "logs": [{"date": date, "log": log} for date, log in week],
    }


def review_facts(user, review, monday, now=None):
    """Lines about one week for the student and the model, and what needs attention now (this week only)."""
    now = now or timezone.now()
    lines = [f"這一週：{monday.month}/{monday.day} 到 {(monday + timedelta(days=6)).month}/{(monday + timedelta(days=6)).day}", f"共讀 {duration(review['total'])}" + (f"，前一週讀了 {duration(review['previous'])}" if review["previous"] else "")]
    difference = review["total"] - review["previous"]
    if review["previous"] and difference:
        lines.append(f"比前一週{'多' if difference > 0 else '少'} {duration(abs(difference))}")
    studied = [day for day in review["days"] if day["minutes"]]
    lines.append(f"有紀錄的天數：{len(studied)} 天")
    if len(studied) > 1:
        most = max(studied, key=lambda day: day["minutes"])
        lines.append(f"讀最多的一天：週{'一二三四五六日'[most['date'].weekday()]}，{duration(most['minutes'])}")
    lines += [f"{row['course'].name}：讀了 {duration(row['minutes'])}" for row in review["courses"][:6]]
    finished = list(dict.fromkeys(row["log"].step for row in review["logs"] if row["log"].step.status == "done"))
    if finished:
        lines.append(f"讀過而且已完成的步驟：{'、'.join(step.title for step in finished[:6])}{f'等 {len(finished)} 個' if len(finished) > 6 else ''}")
    if monday != timezone.localdate(now) - timedelta(days=timezone.localdate(now).weekday()):
        return lines, [], None
    attention = []
    for row in behind(user, now):
        lines.append(f"需要注意：{row['task'].title}，{row['message']}")
        attention.append(row)
    return lines, attention, next_week(user, now)


def behind(user, now):
    """Open tasks that are late, or due within 14 days and not fully planned."""
    from .overview import task_rows
    tasks = Task.objects.current().filter(user=user, completed=False, paused=False, deadline__lte=now + timedelta(days=14)).select_related("course").prefetch_related("steps").order_by("deadline")
    rows = []
    for row in task_rows(user, tasks, now):
        task, plan = row["task"], row["plan"]
        due = timezone.localtime(task.deadline)
        date = f"{due.month}/{due.day} 截止"
        if task.deadline <= now:
            message = f"{date}，已經過期"
        elif plan and plan["label"] == "尚未拆解":
            message = f"{date}，還沒拆成步驟"
        elif plan and plan["short"]:
            message = f"{date}，還有 {duration(plan['short'])}沒排入週曆"
        elif plan and plan["stale"]:
            message = f"{date}，需要重新排程"
        else:
            continue
        rows.append({"task": task, "message": message})
    return rows[:5]


def free_minutes(user, start, end):
    """Study time between two moments that no busy period covers."""
    busy = sorted((period.start, period.end) for period in busy_periods(user, start, end))
    total = 0
    for opens, closes in study_windows(user, start, end):
        at, closes = max(opens, start), min(closes, end)
        for busy_start, busy_end in busy:
            if busy_end <= at or busy_start >= closes:
                continue
            total += slot_minutes(at, busy_start)
            at = max(at, busy_end)
        total += slot_minutes(at, closes)
    return total


def next_week(user, now=None):
    """Study time and planned time of the next seven days, in minutes."""
    now = now or timezone.now()
    end = now + timedelta(days=7)
    midnight = min(end, timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))
    today = free_minutes(user, now, midnight)
    override = DailyOverride.objects.filter(user=user, date=timezone.localdate(now)).first()
    if override:
        today = min(today, override.available_minutes)
    plan = active_plan(user)
    items = plan.items.filter(log=None, end__gt=now, start__lt=end, step__task__completed=False, step__task__paused=False).exclude(step__status__in=["done", "paused"]) if plan else []
    return {"free": today + free_minutes(user, midnight, end), "planned": sum(slot_minutes(max(item.start, now), min(item.end, end)) for item in items)}
