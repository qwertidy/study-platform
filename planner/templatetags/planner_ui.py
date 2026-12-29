from django import template
from planner.models import StudyTimer
from planner.presentation import readable_text

register = template.Library()


@register.filter
def duration(minutes):
    """90 -> 1 小時 30 分"""
    hours, rest = divmod(int(minutes or 0), 60)
    if not hours:
        return f"{rest} 分鐘"
    return f"{hours} 小時" + (f" {rest} 分" if rest else "")


@register.filter
def week(text):
    """星期二 -> 週二, so dates fit on one line."""
    return text.replace("星期", "週")


@register.filter
def on_color(color):
    return readable_text(color)


@register.filter
def is_checkbox(field):
    return getattr(field.field.widget, "input_type", None) == "checkbox" and not hasattr(field.field, "queryset")


@register.filter
def is_group(field):
    """Fields made of several inputs need a fieldset, because one label cannot name them all."""
    return field.field.widget.use_fieldset


@register.simple_tag(takes_context=True)
def current_timer(context):
    """The timer shown in the page header."""
    user = context.get("user")
    return StudyTimer.objects.filter(user=user).first() if user and user.is_authenticated else None
