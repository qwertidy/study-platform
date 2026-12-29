"""Answers from given passages and self-check questions. The local model is always replaced here."""
from types import SimpleNamespace
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from .embeddings import embed_model
from .local_ai import DraftError
from .models import Course, Document, DocumentChunk, Step, StepQuiz, Task
from .study_ai import answer_question, clean_explanation, source_of, write_quiz
from .test_daily_use import at
from .web_reading import Passage
from .web_search import WebError

WEB = Passage("二元樹的走訪", "二元樹", "https://zh.wikipedia.org/zh-tw/x", "維基百科")
INORDER = "中序走訪依照左子樹、目前節點、右子樹的順序，輸出由小到大。"
HASH = "負載因子超過 0.75 時，通常將表格放大並重新計算位址。"


def item(question="中序走訪的輸出順序", correct="由小到大", wrong=("由大到小", "依插入順序", "隨機"), explanation="中序走訪的輸出由小到大", source=2):
    return {"question": question, "correct": correct, "wrong": list(wrong), "explanation": explanation, "source": source}


class ModelOutputTests(SimpleTestCase):
    chunks = [SimpleNamespace(text=HASH), SimpleNamespace(text=INORDER)]

    def ask(self, *replies):
        return patch("planner.study_ai.ask_model", side_effect=replies)

    def test_source_comes_from_the_wording_not_the_model(self):
        self.assertIs(source_of("中序走訪的輸出由小到大", self.chunks), self.chunks[1])
        self.assertIs(source_of("負載因子超過 0.75 時將表格放大", self.chunks), self.chunks[0])
        for text in ("今天適合去海邊散步", "", "。"):
            self.assertIsNone(source_of(text, self.chunks))

    def test_answer_keeps_only_supported_sentences(self):
        reply = {"found": True, "sentences": [{"text": "中序走訪的輸出由小到大。", "source": 1}, {"text": "紅黑樹需要重新著色。", "source": 1}, "x"]}
        with self.ask(reply, {"answers_question": True}):
            answer = answer_question("中序走訪的順序", self.chunks)
        self.assertEqual([(s["text"], s["chunk"]) for s in answer], [("中序走訪的輸出由小到大。", self.chunks[1])])

    def test_answer_is_withheld_when_not_found_or_off_topic(self):
        sentences = [{"text": "中序走訪的輸出由小到大。", "source": 2}]
        with self.ask({"found": False, "sentences": sentences}) as model:
            self.assertEqual(answer_question("x", self.chunks), [])
            self.assertEqual(model.call_count, 1)
        for check in ({"answers_question": False}, {}, []):
            with self.ask({"found": True, "sentences": sentences}, check):
                self.assertEqual(answer_question("x", self.chunks), [])
        for broken in ([], {"found": True}, {"sentences": "x"}):
            with self.ask(broken), self.assertRaises(DraftError):
                answer_question("x", self.chunks)

    def test_quiz_drops_bad_questions_and_keeps_the_right_answer(self):
        bad = [item("重複選項", wrong=("由小到大", "a", "b")), item("選項不足", wrong=("a", "b")), item("沒有依據", correct="海邊", explanation="散步"), item()]
        with self.ask({"questions": [item(), *bad]}, {"answers": [{"number": 1, "right": [1]}]}), patch("planner.study_ai.random.shuffle"):
            quiz = write_quiz("走訪", self.chunks)
        self.assertEqual([(q["question"], q["options"][q["answer"]], q["chunk"]) for q in quiz], [("中序走訪的輸出順序", "由小到大", self.chunks[1])])

    def test_quiz_drops_questions_the_model_cannot_answer_again(self):
        for right in ([], [2], [1, 2], None):
            with self.ask({"questions": [item()]}, {"answers": [{"number": 1, "right": right}]}), patch("planner.study_ai.random.shuffle"):
                self.assertEqual(write_quiz("走訪", self.chunks), [])

    def test_passage_numbers_are_removed_from_explanations(self):
        for text in ("根據片段 2，直接移除它。|source|2", "直接移除它。 (Source: 1)", "直接移除它。 (片段 1)", "直接移除它。 (2) \u200b", "片段五說明了直接移除它。", "片段中明確指出，直接移除它。", "直接移除它。Source: 1, 3", "直接移除它（片段 1）。", "直接移除它 [片段 2]。", "直接移除它。"):
            self.assertEqual(clean_explanation(text), "直接移除它。")
        for text in ("時間為 O(1)", "取出只需 O (1)"):
            self.assertEqual(clean_explanation(text), text)


class StudyPageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create(username="a")
        self.course = Course.objects.create(user=self.user, name="資料結構")
        self.task = Task.objects.create(user=self.user, course=self.course, title="期中考", deadline=at(23, day=5))
        self.step = Step.objects.create(user=self.user, task=self.task, title="複習走訪")
        self.document = Document.objects.create(user=self.user, course=self.course, title="第六章", sha256="1", file="x.pdf", status="ready", page_count=3)
        self.chunk = DocumentChunk.objects.create(document=self.document, page=3, text=INORDER, embedding=[1, 0], embedding_model=embed_model())
        self.ask = reverse("ask_course", args=[self.course.pk])
        self.quiz = reverse("step_quiz", args=[self.task.pk, self.step.pk])
        patcher = patch("planner.study_ai_views.look_up", return_value=("走訪", [WEB]))
        self.look_up = patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.user)

    def lectures(self):
        return patch("planner.study_ai_views.search", return_value=[self.chunk])

    def generate(self, count=2):
        questions = [{"question": f"題目{n}", "options": ["甲", "乙", "丙", "丁"], "answer": 1, "explanation": f"說明{n}", "chunk": WEB} for n in range(count)]
        with patch("planner.study_ai_views.write_quiz", return_value=questions):
            return self.client.post(self.quiz, {"action": "generate", "topic": "走訪"}, follow=True)

    def test_answer_links_to_the_page(self):
        with self.lectures(), patch("planner.study_ai_views.answer_question", return_value=[{"text": "由小到大", "chunk": self.chunk}]):
            page = self.client.post(self.ask, {"q": "順序"})
        self.assertContains(page, "由小到大")
        self.assertContains(page, reverse("document_file", args=[self.document.pk]) + "#page=3")

    def test_missing_answer_and_errors_are_explained(self):
        with self.lectures(), patch("planner.study_ai_views.answer_question", return_value=[]):
            self.assertContains(self.client.post(self.ask, {"q": "順序"}), "找不到可靠的答案")
        with self.lectures(), patch("planner.study_ai_views.answer_question", side_effect=DraftError("無法連接本地模型")):
            page = self.client.post(self.ask, {"q": "順序"})
            self.assertContains(page, "無法連接本地模型")
            self.assertNotContains(page, "找不到可靠的答案")
        with self.lectures() as search:
            self.client.post(self.ask, {"q": "  "})
            search.assert_not_called()
        Document.objects.all().delete()
        self.assertContains(self.client.get(self.ask), "還沒有可以查詢的講義")

    def test_answers_stay_hidden_until_submitted(self):
        page = self.generate()
        self.assertContains(page, "題目1")
        for hidden in ("說明0", "正確答案", WEB.url):
            self.assertNotContains(page, hidden)
        quiz = StepQuiz.objects.get()
        page = self.client.post(self.quiz, {"action": "submit", "quiz": quiz.pk, "q0": "1", "q1": "9"}, follow=True)
        self.assertContains(page, "答對 1 題，共 2 題")
        self.assertContains(page, "這題沒有作答")
        self.assertContains(page, "說明0")
        self.assertContains(page, f'<a href="{WEB.url}" target="_blank" rel="noopener noreferrer">二元樹</a>', html=True)
        self.assertContains(self.client.get(reverse("task_detail", args=[self.task.pk])), "答對 1/2 題")
        self.assertNotContains(self.client.post(self.quiz, {"action": "retry", "quiz": quiz.pk}, follow=True), "說明0")

    def test_new_set_replaces_the_old_one_but_failure_keeps_it(self):
        self.generate()
        old = StepQuiz.objects.get()
        with patch("planner.study_ai_views.write_quiz", return_value=[]):
            self.assertContains(self.client.post(self.quiz, {"action": "generate"}, follow=True), "沒有產生可靠的題目")
        with patch("planner.study_ai_views.write_quiz", side_effect=DraftError("逾時")):
            self.assertContains(self.client.post(self.quiz, {"action": "generate"}, follow=True), "逾時")
        self.assertEqual(StepQuiz.objects.get(), old)
        self.generate(3)
        self.assertNotEqual(StepQuiz.objects.get().pk, old.pk)
        self.assertContains(self.client.post(self.quiz, {"action": "submit", "quiz": old.pk}, follow=True), "這份題目已經更新")
        self.assertIsNone(StepQuiz.objects.get().answers)

    def test_no_quiz_without_web_pages(self):
        for result, text in ((("x", []), "找不到足夠的資料"), (WebError("暫時忙碌"), "暫時忙碌")):
            self.look_up.side_effect = [result]
            self.assertContains(self.client.post(self.quiz, {"action": "generate", "topic": "x"}, follow=True), text)
        self.assertFalse(StepQuiz.objects.exists())

    def test_older_quiz_survives_a_deleted_lecture(self):
        StepQuiz.objects.create(step=self.step, topic="走訪", answers=[1], questions=[{"question": "題目", "options": ["甲", "乙", "丙", "丁"], "answer": 1, "explanation": "說明", "document": self.document.pk, "title": "第六章", "page": 3}])
        self.assertContains(self.client.get(self.quiz), "#page=3")
        Document.objects.all().delete()
        self.assertContains(self.client.get(self.quiz), "講義已刪除")

    def test_other_users_cannot_open_them(self):
        self.client.force_login(get_user_model().objects.create(username="b"))
        for url in (self.ask, self.quiz):
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(url, {"q": "x", "action": "generate"}).status_code, 404)
