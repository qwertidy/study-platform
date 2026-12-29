"""Save an edited AI step draft and measure how useful drafts are."""
from statistics import median
from .estimates import original_estimate
from .local_ai import PROMPT_VERSION, model_name
from .models import AIDraftLog, Step


def as_list(value):
    """The model names one earlier step, 0 for none. A student can choose several."""
    return list(value) if isinstance(value, list) else [value] if value else []


def renumbered(rows, all_rows):
    """Draft rows as edited on the page, numbered again without the deleted ones."""
    numbers = {row["number"]: index for index, row in enumerate(rows, 1)}
    return [{**{name: row[name] for name in ("title", "detail", "result_check", "minutes")}, "depends_on": sorted(numbers[n] for n in kept_dependencies(row, all_rows) if n in numbers)} for row in rows]


def log_draft(seconds, outcome, steps=0, version=PROMPT_VERSION):
    return AIDraftLog.objects.create(model=model_name()[:80], prompt_version=version, seconds=round(seconds, 1), outcome=outcome, steps=steps)


def kept_dependencies(row, all_rows):
    """Dependencies of a row; a deleted step hands over the steps it was waiting for."""
    found, queue, seen = set(), list(row["depends_on"]), set()
    while queue:
        number = queue.pop()
        other = all_rows.get(number)
        if number in seen or not other:
            continue
        seen.add(number)
        if other.get("DELETE"):
            queue.extend(dep for dep in other.get("depends_on") or [] if dep < number)
        else:
            found.add(number)
    return found


def save_steps(task, rows, all_rows, hint):
    order = task.steps.order_by("-order").values_list("order", flat=True).first() or 0
    saved = {}
    for index, row in enumerate(rows, 1):
        step = Step.objects.create(
            user=task.user, task=task, title=row["title"], detail=row["detail"], result_check=row["result_check"],
            minutes=row["minutes"], original_minutes=original_estimate(row["minutes"], row.get("raw_minutes"), hint), order=order + index,
        )
        saved[row["number"]] = step
        step.depends_on.set([saved[number] for number in kept_dependencies(row, all_rows) if number in saved])


def edit_counts(draft, all_rows):
    """Compare what was saved with what the model proposed."""
    counts = dict.fromkeys(("kept", "edited", "deleted", "added"), 0)
    for number, row in all_rows.items():
        gone = not row or row.get("DELETE")
        if number > len(draft):
            counts["added"] += not gone
        elif gone:
            counts["deleted"] += 1
        else:
            old = draft[number - 1]
            same = all((row[name] or "").split() == old[name].split() for name in ("title", "detail", "result_check"))
            same = same and row["minutes"] == old["minutes"] and kept_dependencies(row, all_rows) == kept_dependencies({"depends_on": as_list(old["depends_on"])}, all_rows)
            counts["kept" if same else "edited"] += 1
    return counts


def quality_summary():
    groups = {}
    for log in AIDraftLog.objects.all():
        groups.setdefault((log.model, log.prompt_version), []).append(log)
    rows = []
    for (model, version), logs in groups.items():
        good = [log for log in logs if log.outcome == "ok"]
        saved = [log for log in good if log.saved]
        proposed = sum(log.kept + log.edited + log.deleted for log in saved)
        rows.append({
            "model": model, "version": version, "runs": len(logs), "ok": len(good),
            "connection": sum(log.outcome == "connection" for log in logs), "format": sum(log.outcome == "format" for log in logs),
            "success": round(len(good) * 100 / len(logs)), "seconds": round(median(log.seconds for log in good), 1) if good else None,
            "saved": len(saved), "adopted": round(len(saved) * 100 / len(good)) if good else None, "proposed": proposed,
            **{name: round(sum(getattr(log, name) for log in saved) * 100 / proposed) if proposed else None for name in ("kept", "edited", "deleted")},
            "added": sum(log.added for log in saved),
        })
    return rows
