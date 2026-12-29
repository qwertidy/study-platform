"""Study blocks and deadlines as an iCalendar file (RFC 5545) for phones and other calendars."""
from datetime import timedelta, timezone as utc


def escape(text):
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def fold(line):
    """Lines may hold 75 bytes; the rest continues on the next line after a space."""
    parts, part = [], ""
    for char in line:
        if len((part + char).encode()) > (75 if not parts else 74):
            parts.append(part)
            part = ""
        part += char
    return "\r\n ".join([*parts, part])


def moment(value):
    return value.astimezone(utc.utc).strftime("%Y%m%dT%H%M%SZ")


def event(uid, now, start, end, title, detail):
    return ["BEGIN:VEVENT", f"UID:{uid}@study-platform", f"DTSTAMP:{moment(now)}", f"DTSTART:{moment(start)}", f"DTEND:{moment(end)}", f"SUMMARY:{escape(title)}", f"DESCRIPTION:{escape(detail)}", "END:VEVENT"]


def build(blocks, tasks, now):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//study-platform//planner//ZH", "CALSCALE:GREGORIAN"]
    for block in blocks:
        step = block["step"]
        lines += event(f"study-{step.pk}-{moment(block['start'])}", now, block["start"], block["end"], f"{step.task.course.name}｜{step.title}", step.task.title)
    for task in tasks:
        lines += event(f"deadline-{task.pk}", now, task.deadline - timedelta(minutes=30), task.deadline, f"截止｜{task.title}", task.course.name)
    return "\r\n".join(map(fold, [*lines, "END:VCALENDAR"])) + "\r\n"
