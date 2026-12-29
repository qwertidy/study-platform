"""A student's own data as one JSON file, and back into an empty account.

Uploaded files (lectures, notice pictures) and what was derived from them are not included.
"""
import json
import re
from datetime import date, datetime, time
from django.core.exceptions import ValidationError
from django.db import DatabaseError, models, transaction
from django.utils import timezone
from .models import AvailabilityRule, BusyBlock, Course, ExtraAvailability, PlannerPreference, PlanVersion, RecurringBusyBlock, RecurringBusyException, ScheduleItem, Step, StudyLog, Task
from .scheduling import active_plan

FORMAT, VERSION = "study-platform", 1
MAX_ROWS = 20000

COURSE = ["name", "code", "semester", "color", "note", "archived_at"]
TASK = ["kind", "title", "instructions", "deadline", "importance", "completed", "paused", "archived_at", "created_at"]
STEP = ["title", "detail", "result_check", "minutes", "order", "original_minutes", "remaining_minutes", "status", "splittable", "archived_at"]
LOG = ["minutes", "note", "created_at"]
ITEM = ["start", "end", "locked"]
TIMES = {
    "availability": (AvailabilityRule, ["weekday", "start", "end", "start_date", "until"]),
    "busy": (BusyBlock, ["title", "start", "end"]),
    "extra": (ExtraAvailability, ["start", "end"]),
}
RECURRING = ["title", "weekday", "start", "end", "start_date", "until"]
EXCEPTION = ["date", "start", "end"]
PREFERENCE = ["buffer_hours", "session_minutes", "daily_minutes"]


class BackupError(Exception):
    pass


def plain(item, fields):
    values = {name: getattr(item, name) for name in fields}
    return {name: value.isoformat() if isinstance(value, (datetime, date, time)) else value for name, value in values.items()}


def export(user):
    """Everything as plain lists. "id" values only connect the rows of this file."""
    steps = Step.everything.filter(user=user).prefetch_related("depends_on").order_by("pk")
    plan = active_plan(user)
    preference = PlannerPreference.objects.filter(user=user).first()
    return {
        "format": FORMAT, "version": VERSION, "exported_at": timezone.localtime().isoformat(),
        "courses": [{"id": c.pk, **plain(c, COURSE)} for c in Course.objects.filter(user=user).order_by("pk")],
        "tasks": [{"id": t.pk, "course": t.course_id, **plain(t, TASK)} for t in Task.objects.filter(user=user).order_by("pk")],
        "steps": [{"id": s.pk, "task": s.task_id, "depends_on": [d.pk for d in s.depends_on.all()], **plain(s, STEP)} for s in steps],
        "logs": [{"id": log.pk, "step": log.step_id, **plain(log, LOG)} for log in StudyLog.objects.filter(user=user).order_by("pk")],
        "schedule": [{"step": i.step_id, "log": i.log_id, **plain(i, ITEM)} for i in plan.items.all()] if plan else [],
        "recurring": [{**plain(r, RECURRING), "exceptions": [plain(e, EXCEPTION) for e in r.exceptions.all()]} for r in RecurringBusyBlock.objects.filter(user=user).prefetch_related("exceptions")],
        **{name: [plain(row, fields) for row in model.objects.filter(user=user)] for name, (model, fields) in TIMES.items()},
        "preference": plain(preference, PREFERENCE) if preference else None,
    }


def is_empty(user):
    """Restoring never mixes with, or replaces, data that is already there."""
    return not any(model.objects.filter(user=user).exists() for model in (Course, AvailabilityRule, BusyBlock, RecurringBusyBlock, ExtraAvailability))


def build(model, row, fields, **relations):
    """An unsaved object from one row, checked against its model."""
    values = {}
    for name in fields:
        field = model._meta.get_field(name)
        if name not in row:
            continue  # written by an older version: use the default
        value = field.to_python(row[name])
        if isinstance(field, models.DateTimeField) and value and timezone.is_naive(value):
            value = timezone.make_aware(value)
        if isinstance(value, str) and "\0" in value:
            raise BackupError("檔案含有無法使用的文字")
        values[name] = value
    item = model(**values, **relations)
    item.clean_fields(exclude=[*relations, "id", "user"])
    start, end = values.get("start"), values.get("end")
    if ("start" in fields and "end" in fields) and (bool(start) != bool(end) or start and end <= start):
        raise BackupError("檔案中有結束時間早於開始時間的資料")
    return item


def save(item, row):
    """Save, and bring back the original creation time where the file has one."""
    created = getattr(item, "created_at", None) if "created_at" in row else None
    item.save()
    if created:
        type(item)._base_manager.filter(pk=item.pk).update(created_at=created)
    return item


def restore(user, raw):
    """Put a file made by export() into an empty account. Returns the number of tasks. All or nothing."""
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise BackupError("這不是本網站匯出的備份檔") from exc
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise BackupError("這不是本網站匯出的備份檔")
    if data.get("version") != VERSION:
        raise BackupError("備份檔的版本不同，無法還原")
    if sum(len(rows) for rows in data.values() if isinstance(rows, list)) > MAX_ROWS:
        raise BackupError("備份檔的資料太多，無法還原")
    try:
        with transaction.atomic():
            return fill(user, data)
    except (ValidationError, DatabaseError, KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
        raise BackupError("備份檔的內容不完整或已被修改，沒有還原任何資料") from exc


def fill(user, data):
    courses, tasks, steps, logs = {}, {}, {}, {}
    for row in data["courses"]:
        course = build(Course, row, COURSE, user=user)
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", course.color):
            raise BackupError("檔案中的課程顏色無法使用")
        courses[row["id"]] = save(course, row)
    for row in data["tasks"]:
        tasks[row["id"]] = save(build(Task, row, TASK, user=user, course=courses[row["course"]]), row)
    for row in data["steps"]:
        step = build(Step, row, STEP, user=user, task=tasks[row["task"]])
        if not 1 <= step.minutes <= 1440 or (step.remaining_minutes or 0) > 1440:
            raise BackupError("檔案中的步驟時間無法使用")
        steps[row["id"]] = save(step, row)
    link_steps(data["steps"], steps)
    for row in data["logs"]:
        logs[row["id"]] = save(build(StudyLog, row, LOG, user=user, step=steps[row["step"]]), row)
    if data["schedule"]:
        plan = PlanVersion.objects.create(user=user, active=True, source="manual")
        ScheduleItem.objects.bulk_create([build(ScheduleItem, row, ITEM, plan=plan, step=steps[row["step"]], log=logs[row["log"]] if row["log"] is not None else None) for row in data["schedule"]])
    for name, (model, fields) in TIMES.items():
        for row in data[name]:
            item = build(model, row, fields, user=user)
            if model is AvailabilityRule and (bool(item.start_date) != bool(item.until) or item.until and item.until < item.start_date):
                raise BackupError("檔案中的可用時間期間不完整")
            item.save()
    for row in data["recurring"]:
        rule = save(build(RecurringBusyBlock, row, RECURRING, user=user), row)
        for change in row["exceptions"]:
            build(RecurringBusyException, change, EXCEPTION, rule=rule).save()
    if data["preference"]:
        PlannerPreference.objects.filter(user=user).delete()
        build(PlannerPreference, data["preference"], PREFERENCE, user=user).save()
    return len(tasks)


def link_steps(rows, steps):
    """Connect prerequisites. They must stay within one task and may not form a circle."""
    waiting = {row["id"]: set(row["depends_on"]) for row in rows}
    for number, needed in waiting.items():
        if any(steps[other].task_id != steps[number].task_id for other in needed):
            raise BackupError("檔案中的前置步驟無法使用")
        steps[number].depends_on.set([steps[other] for other in needed])
    while waiting:
        ready = {number for number, needed in waiting.items() if not needed & waiting.keys()}
        if not ready:
            raise BackupError("檔案中的前置步驟互相等待")
        waiting = {number: needed for number, needed in waiting.items() if number not in ready}
