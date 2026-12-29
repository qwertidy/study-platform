"""Create a task from a picture of a course notice, pasted text or one sentence."""
import logging
from datetime import date, time
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import FileResponse, Http404
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from .forms import NoticeForm, NoticeTaskForm, NoticeTextForm
from .models import Course, NoticeImport
from .notice_split import notice_rows
from .notices import OcrError, deadline_fields, read_image, suggest_fields

logger = logging.getLogger(__name__)


def own_notice(request, pk, **conditions):
    return get_object_or_404(NoticeImport, pk=pk, user=request.user, **conditions)


def course_names(user):
    return list(Course.objects.filter(user=user, archived_at=None).values_list("name", flat=True))


@login_required
def import_task(request):
    form = NoticeForm(request.POST, request.FILES) if request.method == "POST" else NoticeForm()
    if request.method == "POST" and form.is_valid():
        queue = []
        for data in form.cleaned_data["image"]:
            notice = NoticeImport(user=request.user)
            notice.image.save("notice.jpg", ContentFile(data))
            queue.append(notice.pk)
        request.session["notice_queue"] = queue[1:]
        return redirect("confirm_task_import", pk=queue[0])
    return import_page(request, form, NoticeTextForm())


def next_in_queue(request, done):
    """The next picture of the same upload that still waits, or None."""
    waiting = set(NoticeImport.objects.filter(user=request.user, task=None).exclude(pk=done).values_list("pk", flat=True))
    queue = [pk for pk in request.session.get("notice_queue", []) if pk in waiting]
    request.session["notice_queue"] = queue
    return queue[0] if queue else None


def import_page(request, form, text_form):
    return render(request, "task_import.html", {"form": form, "text_form": text_form, "waiting": NoticeImport.objects.filter(user=request.user, task=None)})


@login_required
@require_POST
def import_text(request):
    form = NoticeTextForm(request.POST)
    if not form.is_valid():
        return import_page(request, NoticeForm(), form)
    text = form.cleaned_data["text"].strip()
    # One sentence is the student speaking today. A pasted notice may have been written earlier.
    base = timezone.localdate() if len(text.splitlines()) == 1 else None
    fields = suggest_fields(text, course_names(request.user), base=base, use_model=True)
    notice = NoticeImport.objects.create(user=request.user, text=text, fields=fields, status="ready")
    return redirect("confirm_task_import", pk=notice.pk)


@login_required
@require_POST
def recognise_notice(request, pk):
    notice = own_notice(request, pk, task=None)
    try:
        with notice.image.open("rb") as file:
            text = read_image(file.read())
        notice.fields, notice.status, notice.error = suggest_fields(text, course_names(request.user), use_model=True), "ready", ""
    except OcrError as exc:
        notice.fields, notice.status, notice.error = {}, "failed", str(exc)
    except (FileNotFoundError, ValueError):  # ValueError: pasted text has no picture
        notice.fields, notice.status, notice.error = {}, "failed", "找不到原圖，請刪除後重新上傳。"
    # update() instead of save(): the student may have discarded this notice meanwhile.
    NoticeImport.objects.filter(pk=notice.pk).update(fields=notice.fields, status=notice.status, error=notice.error)
    logger.info("Notice %s recognition: %s", notice.pk, notice.status)
    return redirect("confirm_task_import", pk=notice.pk) if NoticeImport.objects.filter(pk=notice.pk).exists() else redirect("import_task")


def form_initial(fields, user):
    course = Course.objects.filter(user=user, archived_at=None, name=fields.get("course", "")).first()
    return {
        "course": course, "new_course": "" if course else fields.get("course", ""),
        "kind": fields.get("kind", ""), "title": fields.get("title", ""), "instructions": fields.get("instructions", ""),
        "deadline": [date.fromisoformat(fields["date"]) if fields.get("date") else None, time.fromisoformat(fields["time"]) if fields.get("time") else None],
    }


@login_required
def confirm_task_import(request, pk):
    notice = own_notice(request, pk, task=None)
    notice_pk = notice.pk  # gone from the object once it is deleted
    if request.POST.get("action") == "count":
        return count_from(request, notice)
    if request.method != "POST" and notice.status == "pending" and "manual" not in request.GET:
        return render(request, "task_import_wait.html", {"notice": notice})
    form = NoticeTaskForm(request.POST or None, user=request.user, has_image=bool(notice.image), initial=form_initial(notice.fields, request.user))
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            # Pressing save twice must not create the task twice.
            if not NoticeImport.objects.select_for_update().filter(pk=notice.pk, task=None).exists():
                return redirect("dashboard")
            task = form.save(commit=False)
            task.user = request.user
            if form.cleaned_data["new_course"]:
                task.course = Course.objects.filter(user=request.user, archived_at=None, name=form.cleaned_data["new_course"]).first() or Course.objects.get_or_create(user=request.user, name=form.cleaned_data["new_course"], semester="")[0]
            task.save()
            if form.cleaned_data.get("keep_image"):
                NoticeImport.objects.filter(pk=notice.pk).update(task=task, fields={}, error="")
            else:
                notice.delete()
        following = next_in_queue(request, notice_pk)
        if following:
            messages.success(request, f"「{task.title}」已建立。請確認下一張公告。")
            return redirect("confirm_task_import", pk=following)
        messages.success(request, "課業已建立。接著把它拆成步驟，就能排進週曆。")
        return redirect("task_detail", pk=task.pk)
    return confirm_page(request, notice, form)


def count_from(request, notice):
    """Read the deadline again, counting 下週五 from the day the student gives. Other edits stay."""
    posted = parse_date(request.POST.get("posted", ""))
    if not posted or abs((posted - timezone.localdate()).days) > 366:
        messages.error(request, "請填寫一年內的公告日期")
        posted = None
    else:
        notice.fields = {**notice.fields, **deadline_fields(notice.fields.get("instructions", ""), base=posted), "posted": posted.isoformat()}
        notice.save(update_fields=["fields"])
    initial = form_initial(notice.fields, request.user)
    initial.update({name: request.POST.get(name, "") for name in ("course", "new_course", "kind", "title", "instructions", "importance")})
    initial["keep_image"] = "keep_image" in request.POST
    return confirm_page(request, notice, NoticeTaskForm(user=request.user, has_image=bool(notice.image), initial=initial))


def confirm_page(request, notice, form):
    fields = notice.fields
    checks = {name: not fields.get(name) for name in ("course", "kind", "title")} if notice.status == "ready" else {}
    return render(request, "task_import_confirm.html", {
        "notice": notice, "form": form, "fields": fields, "several": len(notice_rows(notice)) if notice.status == "ready" else 0, "checks": checks, "today": timezone.localdate().isoformat(),
        "ask_posted": fields.get("needs_base") or bool(fields.get("posted")),
        "deadline_check": notice.status == "ready" and not (fields.get("date") and fields.get("time")),
    })


@login_required
def notice_image(request, pk):
    notice = own_notice(request, pk)
    if not notice.image:
        raise Http404
    try:
        response = FileResponse(notice.image.open("rb"), content_type="image/jpeg")
    except FileNotFoundError as exc:
        raise Http404 from exc
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_POST
def delete_notice(request, pk):
    notice = own_notice(request, pk)
    task = notice.task_id
    notice.delete()
    messages.success(request, "公告圖片已刪除" if task else "這則公告與辨識結果已刪除")
    if task:
        return redirect("task_detail", pk=task)
    following = next_in_queue(request, pk)
    if following:
        return redirect("confirm_task_import", pk=following)
    return redirect("import_task")
