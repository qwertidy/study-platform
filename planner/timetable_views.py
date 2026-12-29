"""Turn an uploaded class timetable into courses and weekly busy periods."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from .forms import PeriodForm, TimetableDatesForm, TimetableForm, TimetableRows
from .models import Course, RecurringBusyBlock
from .timetable_image import to_entries, used_periods
from .views import warn_overlaps

COLORS = ["#3769d6", "#1f8a5f", "#b4541a", "#8a4fbf", "#b03060", "#0f7c8c", "#7a6a12", "#5b6472"]


def block_title(name, room):
    return f"{name}（{room}）" if room else name


def existing_block(user, title, weekday, start, end, from_date):
    """The same weekly period, still running on from_date."""
    same = RecurringBusyBlock.objects.filter(user=user, title=title, weekday=weekday, start=start, end=end)
    return same.exclude(until__lt=from_date).exists()


def find_course(user, name, semester):
    courses = Course.objects.filter(user=user, name=name)
    return courses.filter(semester=semester).first() or courses.filter(semester="", archived_at=None).first()


def save_timetable(user, dates, rows):
    """Create what is missing. Saving the same timetable twice adds nothing."""
    new_courses = new_blocks = 0
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)  # a double click waits here
        for row in rows:
            if not find_course(user, row["course"], dates["semester"]):
                color = COLORS[Course.objects.filter(user=user).count() % len(COLORS)]
                Course.objects.create(user=user, name=row["course"], semester=dates["semester"], color=color)
                new_courses += 1
            title = block_title(row["course"], row["room"])
            if not existing_block(user, title, row["weekday"], row["start"], row["end"], dates["start_date"]):
                RecurringBusyBlock.objects.create(user=user, title=title, weekday=row["weekday"], start=row["start"], end=row["end"], start_date=dates["start_date"], until=dates["until"])
                new_blocks += 1
    return new_courses, new_blocks


@login_required
def import_timetable(request):
    if request.method == "POST" and "form-TOTAL_FORMS" in request.POST:
        dates, rows = TimetableDatesForm(request.POST), TimetableRows(request.POST)
        if dates.is_valid() & rows.is_valid():  # check both, so that all errors show at once
            chosen = [row for row in rows.cleaned_data if row.get("include")]
            if chosen:
                courses, blocks = save_timetable(request.user, dates.cleaned_data, chosen)
                messages.success(request, f"已建立 {courses} 門課程和 {blocks} 個每週固定行程。" if courses or blocks else "這份課表先前已經匯入，沒有新增內容。")
                warn_overlaps(request)
                return redirect("time_settings")
            messages.error(request, "請至少勾選一堂課")
        return render(request, "timetable_confirm.html", {"dates": dates, "rows": rows})
    form = TimetableForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        found = form.cleaned_data["file"]
        if "entries" in found:
            return confirm_page(request, found["semester"], found["entries"])
        if all(found["periods"][number]["start"] for number in used_periods(found)):
            return confirm_page(request, found["semester"], to_entries(found), found["guessed"])
        # Kept only until the times are filled in; clock times are stored as text.
        request.session["timetable_picture"] = {**found, "periods": [{**p, "start": p["start"] and p["start"].isoformat(), "end": p["end"] and p["end"].isoformat()} for p in found["periods"]]}
        return redirect("timetable_periods")
    return render(request, "timetable_import.html", {"form": form})


@login_required
def timetable_periods(request):
    """Ask when each period starts and ends, for pictures that only number them."""
    found = request.session.get("timetable_picture")
    if not found:
        return redirect("import_timetable")
    rows = [{"number": number, "label": found["periods"][number]["label"], "form": PeriodForm(request.POST or None, prefix=f"p{number}", initial={key: found["periods"][number][key] for key in ("start", "end")})} for number in used_periods(found)]
    if request.method == "POST" and all([row["form"].is_valid() for row in rows]):
        for row in rows:
            found["periods"][row["number"]].update(row["form"].cleaned_data)
        entries = to_entries(found)
        del request.session["timetable_picture"]
        return confirm_page(request, found["semester"], entries, found["guessed"])
    return render(request, "timetable_periods.html", {"rows": rows})


def confirm_page(request, semester, entries, guessed=False):
    today, initial = timezone.localdate(), []
    for entry in entries:
        known = existing_block(request.user, block_title(entry["course"], entry["room"]), entry["weekday"], entry["start"], entry["end"], today)
        initial.append({**entry, "include": not known, "known": known})
    rows = TimetableRows(initial=initial)
    return render(request, "timetable_confirm.html", {"dates": TimetableDatesForm(initial={"semester": semester, "start_date": today}), "rows": rows, "guessed": guessed, "has_known": any(item["known"] for item in initial)})
