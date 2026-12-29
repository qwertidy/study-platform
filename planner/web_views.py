"""The web search page of a course or a step, and keeping a found page with a step."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from .document_views import own_step
from .forms import WebSourceForm
from .local_ai import DraftError
from .models import Course, StepSource
from .study_ai import summarise
from .web_reading import read_pages
from .web_search import WebError, search_web, topic


def search_page(request, course, step=None, form=None):
    """Nothing is sent to other sites until the student presses search, and the model runs only on request."""
    question = " ".join(request.GET.get("q", "").split())[:100]
    pages, missing, error = [], [], ""
    if question:
        try:
            pages, missing = search_web(request.user, question)
        except WebError as exc:
            error = str(exc)
    summary, summary_error = None, ""
    if pages and request.method == "POST" and request.POST.get("action") == "summary":
        try:
            passages = read_pages(pages, question)
            summary = summarise(question, passages) if passages else []
        except (WebError, DraftError) as exc:
            summary_error = str(exc)
    sources = step.sources.select_related("document") if step else []
    kept = {source.url for source in sources}
    rows = [{"page": page, "kept": page.url in kept, "token": result_token(request, page.title, page.url, page.text) if step else ""} for page in pages]
    return render(request, "web_search.html", {"course": course, "step": step, "searched": question, "question": question or (topic(step.title) if step else ""), "rows": rows, "missing": missing, "error": error, "summary": summary, "summary_error": summary_error, "sources": sources, "form": form or WebSourceForm()})


def salt(request):
    return f"web-source-{request.user.pk}"


def result_token(request, title, url, text):
    """Proof that a page came from a search of this student, so that add_source can trust it."""
    return signing.dumps([title, url, text], salt=salt(request), compress=True)


@login_required
def course_search(request, course_pk):
    return search_page(request, get_object_or_404(Course, pk=course_pk, user=request.user))


@login_required
def step_sources(request, task_pk, pk):
    step = own_step(request, task_pk, pk)
    return search_page(request, step.task.course, step)


@login_required
@require_POST
def add_source(request, task_pk, pk):
    """Keep a search result, or a page whose address the student pasted."""
    step = own_step(request, task_pk, pk)
    if "token" in request.POST:
        try:
            title, url, text = signing.loads(request.POST["token"], salt=salt(request), max_age=86400)
        except signing.BadSignature:
            messages.error(request, "這筆搜尋結果已過期，請重新搜尋")
            return redirect("step_sources", task_pk=task_pk, pk=pk)
    else:
        form = WebSourceForm(request.POST)
        if not form.is_valid():
            return search_page(request, step.task.course, step, form)
        title, url, text = form.cleaned_data["title"], form.cleaned_data["url"], ""
    _, created = StepSource.objects.get_or_create(step=step, url=url, defaults={"title": title[:150], "excerpt": text})
    messages.success(request, f"已加到「{step.title}」，之後可從課業或週曆開啟" if created else "這個網頁已經加過了")
    return redirect("task_detail", pk=task_pk)
