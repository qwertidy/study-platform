"""Copy a task with its steps to later weeks, such as a weekly assignment."""
import re
from datetime import timedelta
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.forms import formset_factory
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from .forms import date_time_widget
from .models import Step, Task
from .notices import to_number

DIGITS = "零一二三四五六七八九"


def chinese(number):
    tens, ones = divmod(number, 10)
    return ("" if tens == 1 else DIGITS[tens] if tens else "") + ("十" if tens else "") + (DIGITS[ones] if ones else "")


def next_title(title, step):
    """作業三 -> 作業四, HW3 -> HW4. Returns None when the title has no number to count."""
    match = re.search(r"((?:作業|習題|練習|小考|實驗|第)\s*)([一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九])(?![一二三四五六七八九十])", title)
    if match:
        number = to_number(match[2]) + step
        return title[:match.start(2)] + chinese(number) + title[match.end():] if number < 100 else None
    matches = list(re.finditer(r"(?<![\d./:])\d{1,2}(?![\d./:%月日年])", title))
    if matches:
        match = matches[-1]
        return title[:match.start()] + str(int(match[0]) + step) + title[match.end():]
    return None


def suggestions(task, weeks, every):
    rows = []
    for count in range(1, weeks + 1):
        deadline = task.deadline + timedelta(weeks=count * every) if task.deadline else None
        suffix = f"（{timezone.localtime(deadline):%m/%d}）" if deadline else f"（{count + 1}）"
        rows.append({"title": next_title(task.title, count) or task.title[:200 - len(suffix)] + suffix, "deadline": deadline})
    return rows


class CopyChoiceForm(forms.Form):
    weeks = forms.IntegerField(label="再新增幾次", min_value=1, max_value=16, initial=4)
    every = forms.TypedChoiceField(label="間隔", choices=[(1, "每週"), (2, "每兩週")], coerce=int, initial=1)


class CopyRowForm(forms.Form):
    title = forms.CharField(label="名稱", max_length=200)
    deadline = forms.SplitDateTimeField(label="截止日期與時間", widget=date_time_widget(), required=False)


CopyRows = formset_factory(CopyRowForm, extra=0, max_num=16, validate_max=True, min_num=1, validate_min=True)


def copy_steps(task, target):
    copies = {}
    steps = list(task.steps.prefetch_related("depends_on"))
    for step in steps:
        copies[step.pk] = Step.objects.create(user=task.user, task=target, title=step.title, detail=step.detail, result_check=step.result_check, minutes=step.minutes, order=step.order, splittable=step.splittable)
    for step in steps:
        copies[step.pk].depends_on.set([copies[other.pk] for other in step.depends_on.all() if other.pk in copies])


@login_required
def copy_task(request, pk):
    task = get_object_or_404(Task.objects.select_related("course"), pk=pk, user=request.user, archived_at=None)
    choice = CopyChoiceForm(request.GET if "weeks" in request.GET else None)
    rows = None
    if request.method == "POST":
        rows = CopyRows(request.POST)
        if rows.is_valid():
            wanted = [form.cleaned_data for form in rows]
            with transaction.atomic():
                get_user_model().objects.select_for_update().get(pk=request.user.pk)
                # Pressing save twice must not create everything twice.
                again = [row for row in wanted if Task.objects.filter(course=task.course, title=row["title"], deadline=row["deadline"], archived_at=None).exists()]
                if not again:
                    for row in wanted:
                        copy = Task.objects.create(user=request.user, course=task.course, kind=task.kind, title=row["title"], instructions=task.instructions, deadline=row["deadline"], importance=task.importance)
                        copy_steps(task, copy)
            if not again:
                messages.success(request, f"已新增 {len(wanted)} 項課業。重新排程後會排入週曆。")
                return redirect("course_detail", pk=task.course_id)
            messages.error(request, f"「{again[0]['title']}」已經有相同名稱與期限的課業，所以沒有新增")
    elif choice.is_valid():
        rows = CopyRows(initial=suggestions(task, choice.cleaned_data["weeks"], choice.cleaned_data["every"]))
    return render(request, "task_copy.html", {"task": task, "choice": choice, "rows": rows, "step_count": task.steps.count()})
