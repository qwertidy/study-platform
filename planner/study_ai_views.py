"""The study helper, self-check questions of a step, and the older page for asking lectures."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from .document_views import own_step
from .documents import search
from .embeddings import EmbedError
from .local_ai import DraftError
from .models import Course, Document, StepQuiz
from .study_ai import answer_question, explain_freely, write_quiz
from .web_reading import look_up
from .web_search import WebError, topic
from .web_views import result_token


def ready_documents(user, course):
    return [document for document in Document.objects.filter(user=user, course=course, status="ready") if document.is_current]


@login_required
def ask_course(request, course_pk):
    course = get_object_or_404(Course, pk=course_pk, user=request.user)
    question = request.POST.get("q", "").strip()[:200]
    answer, results, error = None, [], ""
    ready = ready_documents(request.user, course)
    if request.method == "POST" and question and ready:
        try:
            results = search(request.user, course, question)
            answer = answer_question(question, results) if results else []
        except (EmbedError, DraftError) as exc:
            error = str(exc)
    return render(request, "course_ask.html", {"course": course, "ready": ready, "question": question, "answer": answer, "results": results, "error": error})


def helper_page(request, course, step=None):
    """One question at a time: answered from web pages, or marked as unverified when they do not answer it."""
    question = " ".join(request.POST.get("q", "").split())[:200]
    context = {"course": course, "step": step, "question": question}
    if request.method == "POST" and question:
        passages, reason = [], "這是另外要求的補充說明" if request.POST.get("action") == "free" else ""
        try:
            try:
                if not reason:
                    context["words"], passages = look_up(request.user, question, course)
            except WebError as exc:
                reason = str(exc)
            answer = answer_question(question, passages) if passages else []
            if answer:
                context["answer"] = answer
                used = {sentence["chunk"].url: sentence["chunk"] for sentence in answer}
                kept = set(step.sources.values_list("url", flat=True)) if step else set()
                context["used"] = [{"page": page, "kept": page.url in kept, "token": result_token(request, page.title, page.url, "") if step else ""} for page in used.values()]
            else:
                context.update(free=explain_freely(question, course), reason=reason or "查到的網頁沒有直接回答這個問題")
        except DraftError as exc:
            context["error"] = str(exc)
    return render(request, "study_helper.html", context)


@login_required
def course_helper(request, course_pk):
    return helper_page(request, get_object_or_404(Course, pk=course_pk, user=request.user))


@login_required
def step_helper(request, task_pk, pk):
    step = own_step(request, task_pk, pk)
    return helper_page(request, step.task.course, step)


def make_quiz(request, step):
    subject = " ".join(request.POST.get("topic", "").split())[:100] or topic(step.title)
    try:
        _, passages = look_up(request.user, subject, step.task.course)
        questions = write_quiz(subject, passages) if passages else []
    except (WebError, DraftError) as exc:
        messages.error(request, str(exc))
        return
    if not questions:
        messages.error(request, "這次沒有產生可靠的題目，請再試一次或換個主題" if passages else "網路上找不到足夠的資料出題，請換成較明確的主題，例如「快速排序」")
        return
    stored = [{**{key: q[key] for key in ("question", "options", "answer", "explanation")}, "title": q["chunk"].title, "url": q["chunk"].url} for q in questions]
    with transaction.atomic():
        step.quizzes.all().delete()  # only the latest set is kept
        StepQuiz.objects.create(step=step, topic=subject, questions=stored)


@login_required
def step_quiz(request, task_pk, pk):
    step = own_step(request, task_pk, pk)
    if request.method == "POST":
        action = request.POST.get("action")
        quiz = step.quizzes.filter(pk=request.POST["quiz"]).first() if request.POST.get("quiz", "").isdigit() else None
        if action == "generate":
            make_quiz(request, step)
        elif not quiz:
            messages.error(request, "這份題目已經更新，請重新作答")
        elif action == "submit":
            given = [request.POST.get(f"q{number}", "") for number in range(len(quiz.questions))]
            quiz.answers = [int(value) if value in ("0", "1", "2", "3") else None for value in given]
            quiz.save(update_fields=["answers"])
        elif action == "retry":
            quiz.answers = None
            quiz.save(update_fields=["answers"])
        return redirect("step_quiz", task_pk=task_pk, pk=pk)
    quiz = step.quizzes.first()
    documents = set(Document.objects.filter(user=request.user, course=step.task.course).values_list("pk", flat=True))
    rows = []
    for number, question in enumerate(quiz.questions if quiz else []):
        row = {"number": number, "text": question["question"], "options": [{"value": index, "text": text} for index, text in enumerate(question["options"])]}
        if quiz.answers is not None:  # the page never holds the answers before they are submitted
            given, answer = quiz.answers[number], question["answer"]
            row.update(given=given, right=given == answer, explanation=question["explanation"], title=question["title"], url=question.get("url", ""), page=question.get("page"), document=question.get("document") if question.get("document") in documents else None)
            for option in row["options"]:
                option["state"] = "right" if option["value"] == answer else "wrong" if option["value"] == given else ""
        rows.append(row)
    return render(request, "step_quiz.html", {"step": step, "quiz": quiz, "rows": rows, "topic": quiz.topic if quiz else topic(step.title)})
