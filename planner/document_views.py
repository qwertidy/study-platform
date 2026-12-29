"""Lecture files, and removing a study source from a step."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from .documents import index_document
from .forms import DocumentForm
from .models import Course, Document, Step, StepSource


def own_document(request, pk):
    return get_object_or_404(Document.objects.select_related("course"), pk=pk, user=request.user)


def own_step(request, task_pk, pk):
    return get_object_or_404(Step.objects.select_related("task__course"), pk=pk, task_id=task_pk, user=request.user)


@login_required
def add_document(request, course_pk):
    course = get_object_or_404(Course, pk=course_pk, user=request.user)
    form = DocumentForm(request.POST or None, request.FILES or None, course=course)
    if request.method == "POST" and form.is_valid():
        document = form.save(commit=False)
        document.user, document.course = request.user, course
        document.save()
        return redirect("document_status", pk=document.pk)
    return render(request, "document_upload.html", {"form": form, "course": course})


@login_required
def document_status(request, pk):
    document = own_document(request, pk)
    if document.status == "ready" and document.is_current:
        return redirect("course_detail", pk=document.course_id)
    return render(request, "document_status.html", {"document": document})


@login_required
@require_POST
def index_document_view(request, pk):
    document = own_document(request, pk)
    index_document(document)
    document = Document.objects.filter(pk=pk).first()
    if not document:
        return redirect("dashboard")
    if document.status == "ready":
        note = f"，其中 {document.empty_pages} 頁沒有文字，無法搜尋" if document.empty_pages else ""
        messages.success(request, f"「{document.title}」已可查詢，共 {document.page_count} 頁{note}。")
    return redirect("document_status", pk=pk)


@login_required
def document_file(request, pk):
    document = own_document(request, pk)
    try:
        response = FileResponse(document.file.open("rb"), content_type="application/pdf", filename=f"{document.title}.pdf")
    except FileNotFoundError as exc:
        raise Http404 from exc
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_POST
def delete_document(request, pk):
    document = own_document(request, pk)
    document.delete()
    messages.success(request, f"「{document.title}」已刪除")
    return redirect("course_detail", pk=document.course_id)


@login_required
@require_POST
def delete_source(request, pk):
    source = get_object_or_404(StepSource.objects.select_related("step"), pk=pk, step__user=request.user)
    source.delete()
    messages.success(request, "已從步驟移除這筆資料")
    return redirect("task_detail", pk=source.step.task_id)
