"""Change busy and study time with one sentence. Nothing is stored before the student confirms it."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.forms import formset_factory
from django.shortcuts import redirect, render
from django.utils import timezone
from .daily_views import save_availability
from .forms import TimeChangeForm, TimeSentenceForm
from .models import BusyBlock, ExtraAvailability, RecurringBusyBlock, RecurringBusyException
from .time_sentence import read_sentence
from .views import warn_overlaps

SESSION = "time_sentence"
Changes = formset_factory(TimeChangeForm, extra=0, max_num=20, validate_max=True, can_delete=True)


def save_changes(user, rows):
    """Store the confirmed rows. A change that is already there is not added twice."""
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        for row in rows:
            kind = row["kind"]
            if kind == "busy":
                BusyBlock.objects.get_or_create(user=user, title=row["title"], start=row["start_at"], end=row["end_at"])
            elif kind == "extra":
                ExtraAvailability.objects.get_or_create(user=user, start=row["start_at"], end=row["end_at"])
            elif kind == "weekly_study":
                save_availability(user, row["weekday"], row["start"], row["end"])
            elif kind == "cancel":
                RecurringBusyException.objects.get_or_create(rule=row["rule"], date=row["date"])
            elif not RecurringBusyBlock.objects.filter(user=user, title=row["title"], weekday=row["weekday"], start=row["start"], end=row["end"], until=None).exists():
                RecurringBusyBlock.objects.create(user=user, title=row["title"], weekday=row["weekday"], start=row["start"], end=row["end"])


@login_required
def time_sentence(request):
    if request.method == "POST" and "text" in request.POST:
        form = TimeSentenceForm(request.POST)
        if form.is_valid():
            text = form.cleaned_data["text"].strip()
            rules = list(RecurringBusyBlock.objects.filter(user=request.user))
            found = read_sentence(text, timezone.localdate(), rules)
            if found["rows"]:
                request.session[SESSION] = {"text": text, **found}
                return redirect("time_sentence")
            form.add_error("text", "看不出要調整哪一段時間。請寫出日期和時間，例如「明天下午兩點到四點看牙醫」。")
        return render(request, "time_sentence.html", {"form": form})
    found = request.session.get(SESSION)
    if not found:
        return render(request, "time_sentence.html", {"form": TimeSentenceForm()})
    rows = Changes(request.POST if request.method == "POST" else None, initial=found["rows"], prefix="change", form_kwargs={"user": request.user})
    if request.method == "POST":
        if "discard" in request.POST:
            del request.session[SESSION]
            return redirect("time_sentence")
        if rows.is_valid():
            chosen = [row for row in rows.cleaned_data if row and not row.get("DELETE")]
            if chosen:
                save_changes(request.user, chosen)
                del request.session[SESSION]
                messages.success(request, f"已加入 {len(chosen)} 項時間調整")
                if "preview" in request.POST:
                    return redirect("schedule_preview")
                warn_overlaps(request)
                return redirect("time_settings")
            messages.error(request, "請至少保留一項")
    pairs = [(row, found["rows"][number]["notes"] if number < len(found["rows"]) else []) for number, row in enumerate(rows)]
    return render(request, "time_sentence.html", {"form": TimeSentenceForm(initial={"text": found["text"]}), "found": found, "rows": rows, "pairs": pairs, "uses": TimeChangeForm.USES})
