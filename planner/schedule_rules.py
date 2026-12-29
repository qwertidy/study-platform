"""Validate manual calendar edits against the active plan."""
from datetime import timedelta
from django.utils import timezone
from .busy import busy_periods, study_windows

def validate_move(item, new_start, sitting=None):
    """Check a new start time. `sitting` lists back-to-back slots that move together with item."""
    moving = sitting or [item]
    moving_ids = [slot.pk for slot in moving]
    new_end = new_start + (moving[-1].end - item.start)
    if item.log_id:
        return "這段時間已登記進度，不能改期"
    if item.locked:
        return "請先解除鎖定，才能改期"
    if new_start < timezone.now():
        return "不能安排到過去"
    if item.step.status == "paused" or item.step.task.paused:
        return "這個步驟或課業已暫停，請先恢復"
    if not item.step.task.deadline:
        return "課業的期限還沒確認，請先填寫期限"
    if new_end > item.step.task.deadline:
        return "這段時間超過課業期限"
    local_start, local_end = timezone.localtime(new_start), timezone.localtime(new_end)
    if local_start.date() != local_end.date():
        return "安排必須在同一天完成"
    if not any(opens <= new_start and new_end <= closes for opens, closes in study_windows(item.plan.user, new_start, new_end)):
        return "這段時間不在可用時間內"
    if busy_periods(item.plan.user, new_start, new_end):
        return "這段時間已有忙碌行程"
    if item.plan.items.exclude(pk__in=moving_ids).filter(start__lt=new_end, end__gt=new_start).exists():
        return "這段時間與其他讀書安排重疊"
    for dependency in item.step.depends_on.all():
        if dependency.status == "done":
            continue
        dependency_items = item.plan.items.filter(step=dependency, log__isnull=True)
        if not dependency_items.exists() or dependency_items.order_by("-end").first().end > new_start:
            return "必須先完成前置步驟"
    later_items = item.plan.items.filter(step__depends_on=item.step, log__isnull=True).exclude(pk__in=moving_ids)
    if later_items.filter(start__lt=new_end).exists():
        return "此步驟必須排在後續步驟之前"
    return None
