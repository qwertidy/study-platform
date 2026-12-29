"""The study helper and the summary of search results. The model and the web are always replaced here."""
import io
import json
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from .local_ai import DraftError
from .models import Course, Step, StepSource, Task
from .study_ai import explain_freely, plain, summarise
from .test_daily_use import at
from .web_reading import PASSAGE_SIZE, Passage, best, cut, look_up, search_words
from .web_search import Page, WebError

COURSE = SimpleNamespace(name="作業系統")
ARTICLE = "死結是兩個以上的運算單元互相等待對方釋放資源。\n\n== 起因 ==\n死結的四個條件是互斥、持有和等待、禁止搶占、循環等待，最壞需要O(n2)。\n\n== 外部連結 ==\n這一段不應該出現在任何段落裡面，因為它只是連結。"
WEB = Passage("死結是互相等待資源", "死結", "https://zh.wikipedia.org/zh-tw/%E6%AD%BB%E7%B5%90", "維基百科")


class Answer(io.BytesIO):
    headers = {}


class Wiki:
    """Knows the article 死結 only; a search finds it too."""
    def __init__(self, problem=None):
        self.asked, self.problem = [], problem

    def __call__(self, call, timeout):
        address = urlsplit(call.full_url)
        query = parse_qs(address.query)
        self.asked.append((address.netloc, query))
        if self.problem:
            raise self.problem
        known = "gsrsearch" in query or query["titles"] == ["死結"]
        page = {"title": "死锁", "varianttitles": {"zh-tw": "死結"}, "extract": ARTICLE, "index": 1, "canonicalurl": "x"} if known else {"title": "x", "missing": True}
        return Answer(json.dumps({"query": {"pages": [page]}}).encode())


class ReadingTests(SimpleTestCase):
    def test_article_is_cut_by_section_without_the_link_lists(self):
        pieces = cut(ARTICLE)
        self.assertEqual(len(pieces), 2)
        self.assertTrue(pieces[1].startswith("起因：") and "O(n²)" in pieces[1])
        self.assertNotIn("外部連結", " ".join(pieces))
        long = cut("這是一個句子。" * 500)
        self.assertTrue(len(long) > 4 and all(len(piece) <= PASSAGE_SIZE * 1.2 for piece in long))
        self.assertEqual(cut(""), [])

    def test_rare_wording_decides_which_passages_are_used(self):
        group = [Passage(f"死結的說明{n}", "死結", "u", "s") for n in range(12)] + [Passage("死結與銀行家演算法", "死結", "u", "s")]
        chosen = best([group], "死結的銀行家演算法")
        self.assertIn(group[-1], chosen)
        self.assertIn(group[0], chosen)
        self.assertEqual(len(chosen), 5)

    def words(self, question, *replies):
        with patch("planner.web_reading.ask_model", side_effect=replies):
            return search_words(question, COURSE)

    def test_only_wording_of_the_question_is_looked_up(self):
        self.assertEqual(self.words("死結的條件", {"words": ["死結", "王小明的秘密"]}), ["死結"])
        self.assertEqual(self.words("死結的條件", {"words": ["作業系統死結", "條件"]}), ["死結"])
        for broken in ({}, [], {"words": "x"}, {"words": [1]}, DraftError("壞掉")):
            self.assertEqual(self.words("死結的條件", broken), ["死結", "條件"])
        with self.assertRaises(DraftError):
            self.words("死結", DraftError("未啟動", "connection"))


class LookUpTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create(username="a", email="private@example.com")

    def look_up(self, words, problem=None):
        self.wiki = Wiki(problem)
        with patch("planner.web_search.request.urlopen", self.wiki), patch("planner.web_reading.ask_model", return_value={"words": words}):
            return look_up(self.user, "請問死結怎麼發生，我是王小明", COURSE)

    def test_named_article_is_opened_with_one_request(self):
        words, passages = self.look_up(["死結"])
        self.assertEqual((words, len(self.wiki.asked), len(passages)), ("死結", 1, 2))
        self.assertEqual((passages[0].title, passages[0].url), ("死結", "https://zh.wikipedia.org/zh-tw/%E6%AD%BB%E9%94%81"))
        self.assertNotIn("王小明", str(self.wiki.asked))
        self.look_up(["死結"])
        self.assertEqual(self.wiki.asked, [])

    def test_search_follows_when_there_is_no_such_article(self):
        _, passages = self.look_up(["死結發生"])
        self.assertTrue(any("gsrsearch" in query for _, query in self.wiki.asked))
        self.assertEqual({host for host, _ in self.wiki.asked}, {"zh.wikipedia.org"})

    def test_network_problem_and_limit_are_reported(self):
        with self.assertRaisesMessage(WebError, "無法連線"):
            self.look_up(["死結"], URLError("off"))
        with patch("planner.web_search.HOURLY_LIMIT", 0), self.assertRaisesMessage(WebError, "太多次"):
            self.look_up(["死結"])


class WritingTests(SimpleTestCase):
    def test_summary_keeps_supported_points_once(self):
        point = {"text": "死結是互相等待資源", "source": 9}
        reply = {"found": True, "sentences": [point, point, {"text": "紅黑樹需要重新著色", "source": 1}, {"text": r"死結是互相等待資源 \frac{1}{2}", "source": 1}]}
        with patch("planner.study_ai.ask_model", return_value=reply):
            self.assertEqual(summarise("死結", [WEB]), [{"text": "死結是互相等待資源", "chunk": WEB}])
        with patch("planner.study_ai.ask_model", return_value={**reply, "found": False}):
            self.assertEqual(summarise("死結", [WEB]), [])

    def test_free_answer_ignores_broken_entries(self):
        with patch("planner.study_ai.ask_model", return_value={"sentences": ["說明", "", 3]}):
            self.assertEqual(explain_freely("x", COURSE), ["說明"])
        with patch("planner.study_ai.ask_model", return_value=[]), self.assertRaises(DraftError):
            explain_freely("x", COURSE)

    def test_formula_marks_become_signs(self):
        for text, shown in [(r"\lambda \le 1", "λ ≤ 1"), ("$n \\log n$", "n log n"), ("n \text{ log } n", "n log n"), (r"\frac{1}{2}", r"\frac{1}{2}")]:
            self.assertEqual(plain(text, 100), shown)


class PageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create(username="a")
        self.course = Course.objects.create(user=self.user, name="作業系統")
        self.task = Task.objects.create(user=self.user, course=self.course, title="期中考", deadline=at(23, day=5))
        self.step = Step.objects.create(user=self.user, task=self.task, title="複習死結")
        self.helper = reverse("step_helper", args=[self.task.pk, self.step.pk])
        self.search = reverse("step_sources", args=[self.task.pk, self.step.pk])
        self.client.force_login(self.user)

    def ask(self, answer=(), found=("死結", [WEB]), free=("自己的說明",), **data):
        with patch("planner.study_ai_views.look_up", side_effect=[found]) as self.look_up, patch("planner.study_ai_views.answer_question", return_value=list(answer)), patch("planner.study_ai_views.explain_freely", side_effect=[free]):
            return self.client.post(self.helper, {"q": "什麼是死結", **data})

    def test_answer_shows_its_source_and_can_keep_the_page(self):
        page = self.ask([{"text": "互相<等待>", "chunk": WEB}])
        self.assertContains(page, "互相&lt;等待&gt;")
        self.assertContains(page, f'href="{WEB.url}"')
        self.assertNotContains(page, "未經查證")
        self.client.post(reverse("add_source", args=[self.task.pk, self.step.pk]), {"token": page.context["used"][0]["token"]})
        self.assertEqual(StepSource.objects.get().url, WEB.url)
        self.assertContains(self.ask([{"text": "x", "chunk": WEB}]), "已加入")

    def test_answer_without_a_source_is_marked(self):
        for found, reason in ((("死結", [WEB]), "沒有直接回答"), (("死結", []), "沒有直接回答"), (WebError("資料來源暫時忙碌"), "資料來源暫時忙碌")):
            page = self.ask(found=found)
            for text in ("未經查證", "自己的說明", reason):
                self.assertContains(page, text)

    def test_extra_explanation_does_not_use_the_web(self):
        self.assertContains(self.ask(action="free"), "未經查證")
        self.look_up.assert_not_called()

    def test_problems_are_explained(self):
        self.assertContains(self.ask(free=()), "目前無法回答")
        page = self.ask(found=DraftError("無法連接本地模型"))
        self.assertContains(page, "無法連接本地模型")
        self.assertNotContains(page, "未經查證")
        with patch("planner.study_ai_views.look_up") as look_up:
            self.client.get(self.helper)
            self.client.post(self.helper, {"q": "  "})
            look_up.assert_not_called()

    def test_summary_is_made_only_on_request(self):
        found = Page("死結", WEB.url, "維基百科", "摘要")
        with patch("planner.web_views.search_web", return_value=([found], [])), patch("planner.web_views.read_pages", return_value=[WEB]) as read, patch("planner.web_views.summarise") as summarise:
            summarise.return_value = [{"text": "第一個重點", "chunk": WEB}]
            self.assertContains(self.client.get(self.search, {"q": "死結"}), "用 AI 整理重點")
            read.assert_not_called()
            address = self.search + "?q=%E6%AD%BB%E7%B5%90"
            page = self.client.post(address, {"action": "summary"})
            self.assertContains(page, "第一個重點")
            self.assertContains(page, "摘要")
            summarise.return_value = []
            self.assertContains(self.client.post(address, {"action": "summary"}), "不足以整理重點")
            summarise.side_effect = DraftError("無法連接本地模型")
            page = self.client.post(address, {"action": "summary"})
            self.assertContains(page, "無法連接本地模型")
            self.assertContains(page, "摘要")

    def test_pages_are_linked_and_private(self):
        task = self.client.get(reverse("task_detail", args=[self.task.pk]))
        for name in ("step_helper", "step_quiz"):
            self.assertContains(task, reverse(name, args=[self.task.pk, self.step.pk]))
        course = reverse("course_helper", args=[self.course.pk])
        self.assertContains(self.client.get(reverse("course_detail", args=[self.course.pk])), course)
        self.assertNotContains(self.client.get(course), "自我檢查題")
        self.client.force_login(get_user_model().objects.create(username="b"))
        for url in (course, self.helper):
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(url, {"q": "x"}).status_code, 404)
