"""One notice that announces several tasks: suggest one row per date, and let the student choose."""
import re
from datetime import date, time, timedelta
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.forms import formset_factory
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from .forms import date_time_widget
from .models import Course, NoticeImport, Task
from .notices import CLOCK, COURSE_LABEL, DATE, DAY, MONTH, NUMBER, OTHER, PERIOD, RELATIVE, WEEKDAYS, WORK, guess_kind, line_dates, normalise, posting_date, read_time, relative_dates

MAX_ROWS = 10
CALENDAR_DATE = re.compile(rf"(?:(?:20\d\d|1[1-4]\d)\s*[年/.\-]\s*)?{MONTH}\s*[月/.\-]\s*{DAY}(?!\d)\s*日?(?:\s*\(?\s*(?:星期|週|周)?[{WEEKDAYS}]\s*\))?(?:\s*(?:星期|週|周)[{WEEKDAYS}])?")
NOISE = re.compile(
    rf"(?:{PERIOD.pattern})?\s*(?:{CLOCK.pattern.replace('?P<h>', '').replace('?P<min>', '').replace('?P<h2>', '').replace('?P<min2>', '').replace('?P<half>', '')}|(?:{NUMBER})\s*[點時]半?)"
    r"|(?:繳交|截止|報告|考試)?(?:截止|期限|日期|時間)(?:日期|時間|日)?|(?:之|以)?前?(?:繳交|截止|上傳|繳件)|(?:之|以)前|deadline|\bdue\b(?:\s*date)?|全天", re.I)
EDGE = r"[\s:：,，.。;；、\-–~()（）\[\]【】*•]+"


def bare_title(segment):
    """The wording of a line without its date, time and labels."""
    text = NOISE.sub(" ", RELATIVE.sub(" ", CALENDAR_DATE.sub(" ", segment)))
    text = re.sub(rf"^{EDGE}|{EDGE}$", "", text)
    text = re.sub(rf"^(?:第?\d{{1,2}}[.)、]\s*|前?(?:要|需|請)?(?:繳交|交|考)(?=\S{{2}}))|{EDGE}前?$|(?<=\S{{2}})前$", "", text)
    text = re.sub(rf"^{EDGE}|{EDGE}$", "", re.sub(r"\s{2,}", " ", text))
    return text if len(text) >= 2 else ""


def split_rows(text, courses, base=None, today=None):
    """Suggested rows, one for each deadline in the notice."""
    today = today or timezone.localdate()
    base = base or posting_date(text, today)
    rows, above = [], ""
    for line in map(normalise, text.splitlines()):
        segments = [part.strip() for part in re.split(r"[,。;]", line) if part.strip()]
        found = [line_dates(segment, today, base) or (relative_dates(segment, base) if WORK.search(line) else []) for segment in segments]
        shared = read_time(line) if sum(map(bool, found)) == 1 else None  # a time belongs to its own date only
        used = False
        for number, segment in enumerate(segments):
            dates = found[number]
            if not dates:
                continue
            used = True
            if OTHER.search(segment) and not re.search(r"截止|期限|deadline|due", segment, re.I):
                continue
            beside = [part for part in segments[number + 1:number + 2] + segments[:number][-1:] if not DATE.search(part) and not RELATIVE.search(part)]
            title = bare_title(segment) or next(filter(None, map(bare_title, beside)), "") or above
            for item in dates:
                day, clock = item["date"], item["time"] or read_time(segment) or shared
                if item["glued"]:
                    clock = None
                if clock and clock[0] == 24:
                    day, clock = day and day + timedelta(days=1), (0, 0)
                row = {
                    "title": title[:200], "kind": guess_kind(title) or guess_kind(segment) or ("exam" if re.search(r"(?<!參)考(?!慮)", segment) else ""), "date": day, "time": time(*clock) if clock else None,
                    "course": next((name for name in sorted(courses, key=len, reverse=True) if normalise(name) in segment or normalise(name) in title), ""),
                    "reason": item["reason"], "text": segment[:80],
                }
                if not any((row["title"], row["date"], row["time"]) == (r["title"], r["date"], r["time"]) for r in rows):
                    rows.append(row)
        if not used:
            above = "" if COURSE_LABEL.match(line) or len(line) > 40 else bare_title(line)
    return rows[:MAX_ROWS]


def notice_rows(notice):
    """Rows for a stored notice; fewer than two means there is nothing to split."""
    text = notice.fields.get("instructions", "")
    posted = notice.fields.get("posted")
    base = date.fromisoformat(posted) if posted else timezone.localdate(notice.created_at) if notice.text and len(notice.text.strip().splitlines()) == 1 else None
    courses = Course.objects.filter(user=notice.user, archived_at=None).values_list("name", flat=True)
    rows = split_rows(text, courses, base)
    return rows if len({row["title"] for row in rows}) > 1 else []


class SplitRowForm(forms.Form):
    include = forms.BooleanField(label="建立這一筆", required=False)
    title = forms.CharField(label="名稱", max_length=200, required=False)
    course = forms.ModelChoiceField(Course.objects.none(), label="課程", required=False, empty_label="使用下方的新課程")
    kind = forms.ChoiceField(label="類型", choices=[("", "請選擇"), *Task.TYPES], required=False)
    deadline = forms.SplitDateTimeField(label="截止日期與時間", widget=date_time_widget(), required=False)
    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["course"].queryset = Course.objects.filter(user=user, archived_at=None)
    def clean(self):
        data = super().clean()
        if not data.get("include"):
            self._errors.clear()  # rows that are left out need not be complete
            return data
        for name, message in (("title", "請填寫名稱"), ("kind", "請選擇類型")):
            if not data.get(name) and name not in self._errors:
                self.add_error(name, message)
        return data


class SplitForm(forms.Form):
    new_course = forms.CharField(label="新課程名稱", max_length=120, required=False, help_text="沒有選擇課程的項目會使用這門課。")
    keep_image = forms.BooleanField(label="把公告圖片留在第一筆課業中", required=False, initial=True)
    checked = forms.BooleanField(label="我已對照公告，確認勾選項目的日期與時間正確", error_messages={"required": "請對照公告確認後勾選"})
    def __init__(self, *args, has_image, **kwargs):
        super().__init__(*args, **kwargs)
        if not has_image:
            del self.fields["keep_image"]


SplitRows = formset_factory(SplitRowForm, extra=0, max_num=MAX_ROWS, validate_max=True)


@login_required
def split_notice(request, pk):
    from .notice_views import next_in_queue
    notice = get_object_or_404(NoticeImport, pk=pk, user=request.user, task=None)
    found = notice_rows(notice)
    if not found:
        messages.error(request, "這則公告找不到多筆課業，請直接填寫")
        return redirect("confirm_task_import", pk=pk)
    courses = {course.name: course for course in Course.objects.filter(user=request.user, archived_at=None)}
    options = {"form_kwargs": {"user": request.user}}
    if request.method == "POST":
        rows, form = SplitRows(request.POST, **options), SplitForm(request.POST, has_image=bool(notice.image))
        if all([rows.is_valid(), form.is_valid()]):
            wanted = [row.cleaned_data for row in rows if row.cleaned_data.get("include")]
            name = form.cleaned_data["new_course"].strip()
            if not wanted:
                form.add_error(None, "請至少勾選一筆")
            elif not name and any(not row["course"] for row in wanted):
                form.add_error("new_course", "有項目沒有選擇課程，請選擇課程或填寫新課程名稱")
            else:
                if not create_tasks(request.user, notice, wanted, name, form.cleaned_data.get("keep_image")):
                    return redirect("dashboard")
                messages.success(request, f"已建立 {len(wanted)} 項課業。接著把它們拆成步驟，就能排進週曆。")
                following = next_in_queue(request, pk)
                return redirect("confirm_task_import", pk=following) if following else redirect("dashboard")
    else:
        usual = courses.get(notice.fields.get("course", ""))
        rows = SplitRows(initial=[{"include": True, "title": row["title"], "kind": row["kind"], "course": courses.get(row["course"]) or usual, "deadline": [row["date"], row["time"]]} for row in found], **options)
        form = SplitForm(has_image=bool(notice.image), initial={"new_course": "" if usual else notice.fields.get("course", "")})
    sources = [*found, *[{}] * len(rows.forms)]
    return render(request, "task_import_split.html", {"notice": notice, "rows": rows, "pairs": list(zip(rows.forms, sources)), "form": form})


def create_tasks(user, notice, rows, new_course, keep_image):
    """Create the chosen tasks and use up the notice. False when that has already happened."""
    with transaction.atomic():
        if not NoticeImport.objects.select_for_update().filter(pk=notice.pk, task=None).exists():
            return False
        course = None
        if any(not row["course"] for row in rows):
            course = Course.objects.filter(user=user, archived_at=None, name=new_course).first() or Course.objects.get_or_create(user=user, name=new_course, semester="")[0]
        text = notice.fields.get("instructions", "")
        tasks = [Task.objects.create(user=user, course=row["course"] or course, kind=row["kind"], title=row["title"], instructions=text, deadline=row["deadline"]) for row in rows]
        if keep_image:
            NoticeImport.objects.filter(pk=notice.pk).update(task=tasks[0], fields={}, error="")
        else:
            notice.delete()
    return True
