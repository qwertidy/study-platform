"""The web search page. The other sites are always replaced here."""
import io
import json
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from . import web_search
from .models import Course, PlanVersion, ScheduleItem, Step, StepSource, Task
from .test_daily_use import at
from .web_search import WebError, search_web, terms, topic

TREE = {"title": "二叉搜索树", "varianttitles": {"zh-tw": "二元搜尋樹"}, "index": 1, "extract": "二元搜尋樹是一種有根二元樹。\n\n{\\displaystyle n}", "canonicalurl": "https://zh.wikipedia.org/wiki/x", "langlinks": [{"lang": "en", "title": "Binary search tree", "url": "https://en.wikipedia.org/wiki/Binary_search_tree"}]}
FAR = {"title": "作家", "index": 2, "extract": "一位小說家。", "canonicalurl": "https://zh.wikipedia.org/wiki/y"}
LIST = {"title": "二元搜尋樹 (消歧義)", "index": 3, "extract": "二元搜尋樹可以指", "pageprops": {"disambiguation": ""}, "canonicalurl": "https://zh.wikipedia.org/wiki/z"}
STACK = {"items": [{"title": "Read a CSV &amp; check it", "link": "https://stackoverflow.com/questions/1", "body": "<p>Use <code>csv</code> &lt;b&gt;</p>"}]}


class Answer(io.BytesIO):
    headers = {}


class Sites:
    """Stands in for the web and remembers what was asked."""
    def __init__(self, **problems):
        self.asked, self.problems = [], problems

    def __call__(self, call, timeout):
        address = urlsplit(call.full_url)
        self.asked.append((address.netloc, parse_qs(address.query), call.headers))
        for name, problem in self.problems.items():
            if name in address.netloc:
                raise problem
        return Answer(json.dumps(STACK if "stack" in address.netloc else {"query": {"pages": [FAR, LIST, TREE]}}).encode())


class SearchTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create(username="a", email="private@example.com")

    def search(self, question, **problems):
        self.sites = Sites(**problems)
        with patch("planner.web_search.request.urlopen", self.sites):
            return search_web(self.user, question)

    def test_only_matching_pages_with_traditional_titles_and_the_english_version(self):
        pages, missing = self.search("二元搜尋樹")
        self.assertEqual([(p.title, p.site) for p in pages], [("二元搜尋樹", "維基百科"), ("Binary search tree", "英文維基百科")])
        self.assertEqual((pages[0].text, missing), ("二元搜尋樹是一種有根二元樹。", []))
        self.assertTrue(pages[0].url.startswith("https://zh.wikipedia.org/zh-tw/%E4"))

    def test_phrases_are_split_into_terms(self):
        for question, parts in [("二元樹的走訪", ["二元樹", "走訪"]), ("FCFS、SJF 與 RR", ["FCFS", "SJF", "RR"]), ("雜湊表是什麼", ["雜湊表"]), ("目的地", ["目的地"]), ("樹", ["樹"])]:
            self.assertEqual(terms(question), parts)

    def test_first_term_is_searched_when_little_is_found(self):
        pages, _ = self.search("二元搜尋樹的刪除")
        self.assertEqual([query["gsrsearch"] for _, query, _ in self.sites.asked], [["二元搜尋樹 刪除"], ["二元搜尋樹"]])
        self.assertEqual(len(pages), len({page.url for page in pages}))

    def test_only_the_words_are_sent(self):
        self.search("二元搜尋樹")
        (host, query, headers), = self.sites.asked
        self.assertEqual((host, query["gsrsearch"]), ("zh.wikipedia.org", ["二元搜尋樹"]))
        self.assertNotIn("private", f"{query}{headers}")

    def test_programming_words_also_ask_stack_overflow(self):
        pages, _ = self.search("Python 讀取 CSV")
        self.assertEqual([(p.title, p.text) for p in pages if p.site == "Stack Overflow"], [("Read a CSV & check it", "Use csv <b>")])
        self.assertEqual({host for host, *_ in self.sites.asked}, {"zh.wikipedia.org", "api.stackexchange.com"})
        self.assertIn(["Python CSV"], [query.get("q") for _, query, _ in self.sites.asked])
        self.search("binary search tree")
        self.assertIn("en.wikipedia.org", [host for host, *_ in self.sites.asked])

    def test_same_words_are_not_sent_twice(self):
        self.search("二元搜尋樹")
        self.search("二元搜尋樹")
        self.assertEqual(self.sites.asked, [])

    def test_one_site_down_still_shows_the_other(self):
        pages, missing = self.search("Python 讀取 CSV", wikipedia=URLError("off"))
        self.assertEqual((len(pages), missing), (1, ["維基百科"]))
        self.assertTrue(self.search("Python 讀取 CSV")[0])  # an incomplete result is not kept
        self.assertTrue(self.sites.asked)

    def test_problems_are_explained(self):
        with self.assertRaisesMessage(WebError, "請確認網路"):
            self.search("二元搜尋樹", wikipedia=URLError("off"))
        with self.assertRaisesMessage(WebError, "暫時忙碌"):
            self.search("二元搜尋樹", wikipedia=HTTPError("", 429, "", {"Retry-After": "60"}, None))
        with self.assertRaisesMessage(WebError, "暫時忙碌"):  # the site is left alone until the wait is over
            self.search("二元搜尋樹")
        self.assertEqual(self.sites.asked, [])

    def test_searches_are_limited_per_account(self):
        with patch.object(web_search, "HOURLY_LIMIT", 1):
            self.search("二元搜尋樹")
            with self.assertRaisesMessage(WebError, "太多次"):
                self.search("雜湊表")


class TopicTests(SimpleTestCase):
    def test_step_titles_become_subjects(self):
        for title, subject in [("複習二元樹的走訪", "二元樹的走訪"), ("比較 FCFS 與 RR", "FCFS 與 RR"), ("整理錯題", "錯題"), ("複習", "複習"), ("微積分", "微積分")]:
            self.assertEqual(topic(title), subject)


class SearchPageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create(username="a")
        self.course = Course.objects.create(user=self.user, name="資料結構")
        self.task = Task.objects.create(user=self.user, course=self.course, title="期中考", deadline=at(23, day=5))
        self.step = Step.objects.create(user=self.user, task=self.task, title="複習二元搜尋樹")
        self.page = reverse("step_sources", args=[self.task.pk, self.step.pk])
        self.add = reverse("add_source", args=[self.task.pk, self.step.pk])
        found = web_search.Page("二元<搜尋>樹", "https://zh.wikipedia.org/zh-tw/x", "維基百科", "摘要")
        patcher = patch("planner.web_views.search_web", return_value=([found], []))
        self.search = patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.user)

    def test_nothing_is_sent_before_the_student_searches(self):
        page = self.client.get(self.page)
        self.search.assert_not_called()
        self.assertContains(page, 'value="二元搜尋樹"')
        self.assertContains(page, 'formaction="https://www.google.com/search"')

    def test_results_open_the_original_page(self):
        page = self.client.get(self.page, {"q": " 二元   搜尋樹 "})
        self.search.assert_called_once_with(self.user, "二元 搜尋樹")
        self.assertContains(page, '<a href="https://zh.wikipedia.org/zh-tw/x" target="_blank" rel="noopener noreferrer">二元&lt;搜尋&gt;樹</a>', html=True)

    def test_empty_and_failed_searches_point_to_google(self):
        self.search.return_value = ([], ["維基百科"])
        self.assertContains(self.client.get(self.page, {"q": "x"}), "找不到「x」")
        self.search.side_effect = WebError("網路中斷")
        page = self.client.get(self.page, {"q": "x"})
        self.assertContains(page, "網路中斷")
        self.assertNotContains(page, "找不到「x」")

    def test_result_is_kept_once_and_shown_with_the_step(self):
        token = self.client.get(self.page, {"q": "x"}).context["rows"][0]["token"]
        for _ in range(2):
            self.client.post(self.add, {"token": token})
        source = StepSource.objects.get()
        self.assertEqual((source.title, source.url, source.excerpt, source.page), ("二元<搜尋>樹", "https://zh.wikipedia.org/zh-tw/x", "摘要", None))
        item = ScheduleItem.objects.create(plan=PlanVersion.objects.create(user=self.user, active=True), step=self.step, start=at(19), end=at(20))
        for url in (reverse("task_detail", args=[self.task.pk]), reverse("schedule_item_edit", args=[item.pk]), self.page):
            page = self.client.get(url)
            self.assertContains(page, 'href="https://zh.wikipedia.org/zh-tw/x"')
            self.assertNotContains(page, "講義已刪除")
        self.assertContains(self.client.get(self.page, {"q": "x"}), "已加入")
        self.client.post(reverse("delete_source", args=[source.pk]))
        self.assertFalse(StepSource.objects.exists())

    def test_changed_results_and_unsafe_addresses_are_refused(self):
        token = self.client.get(self.page, {"q": "x"}).context["rows"][0]["token"]
        self.assertContains(self.client.post(self.add, {"token": token + "x"}, follow=True), "已過期")
        for address in ("javascript:alert(1)", "ftp://example.com/a", "", "x"):
            self.assertEqual(self.client.post(self.add, {"url": address, "title": "a"}).status_code, 200, address)
        self.assertFalse(StepSource.objects.exists())
        self.search.reset_mock()
        self.client.post(self.add, {"url": "example.com/lesson", "title": "課外文章"})
        self.assertEqual(StepSource.objects.get().url, "https://example.com/lesson")
        self.search.assert_not_called()  # the server never opens a pasted address

    def test_course_page_searches_without_lectures(self):
        page = self.client.get(reverse("course_detail", args=[self.course.pk]))
        self.assertContains(page, reverse("course_search", args=[self.course.pk]))
        self.assertNotContains(page, "上傳講義")
        page = self.client.get(reverse("course_search", args=[self.course.pk]), {"q": "x"})
        self.assertContains(page, "zh.wikipedia.org")
        self.assertNotContains(page, "加到步驟")

    def test_other_users_cannot_use_them(self):
        token = self.client.get(self.page, {"q": "x"}).context["rows"][0]["token"]
        source = StepSource.objects.create(step=self.step, title="x", url="https://example.com")
        stranger = get_user_model().objects.create(username="b")
        own = Step.objects.create(user=stranger, title="mine", task=Task.objects.create(user=stranger, title="t", deadline=at(23), course=Course.objects.create(user=stranger, name="c")))
        self.client.force_login(stranger)
        for url in (self.page, reverse("course_search", args=[self.course.pk])):
            self.assertEqual(self.client.get(url).status_code, 404)
        for url in (self.add, reverse("delete_source", args=[source.pk])):
            self.assertEqual(self.client.post(url, {"token": token}).status_code, 404)
        self.client.post(reverse("add_source", args=[own.task_id, own.pk]), {"token": token})
        self.assertFalse(own.sources.exists())
