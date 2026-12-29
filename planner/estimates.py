"""Compare finished steps with their estimates to suggest realistic times."""
from statistics import median
from django.db.models import Sum
from .models import Step

MIN_SAMPLES = 5


def estimate_hint(user, kind):
    """Return {"ratio", "count"} for one kind of task, or None when there is nothing useful to say."""
    steps = Step.everything.filter(user=user, task__kind=kind, status="done").annotate(actual=Sum("logs__minutes")).filter(actual__gt=0)
    ratios = [step.actual / (step.original_minutes or step.minutes) for step in steps]
    if len(ratios) < MIN_SAMPLES:
        return None
    ratio = round(min(2, max(0.5, median(ratios))), 2)
    return {"ratio": ratio, "count": len(ratios)} if abs(ratio - 1) >= 0.1 else None


def suggest(minutes, ratio):
    """Suggested minutes, rounded to 5. The page script uses the same formula."""
    return min(1440, max(5, int(minutes * ratio / 5 + 0.5) * 5))


def original_estimate(minutes, raw, hint):
    """The user's own estimate, kept only when they applied the suggestion for it."""
    return raw if raw and hint and suggest(raw, hint["ratio"]) == minutes else None
