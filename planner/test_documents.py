"""Lecture upload, indexing, search and passages kept for a step."""
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from .documents import CHUNK, search, split_page
from .embeddings import EmbedError, embed
from .models import Course, Document, DocumentChunk, PlanVersion, ScheduleItem, Step, StepSource, Task
from .pdf_text import clean
from .test_daily_use import at

MEDIA = tempfile.mkdtemp()
WORDS = ("tree", "sort", "graph")


def make_pdf(*pages):
    """A small valid PDF with one line of text on each page."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 18 Tf 40 100 Td ({text}) Tj ET".encode()
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 200] /Contents %d 0 R /Resources << /Font << /F1 3 0 R >> >> >>" % len(objects))
        kids.append(b"%d 0 R" % len(objects))
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(kids), len(kids))
    data, offsets = b"%PDF-1.4\n", []
    for number, item in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj\n%s\nendobj\n" % (number, item)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return data + b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, table, len(objects) + 1, len(data))


def fake_embed(texts, question=False):
    """One dimension per known word, so distances are easy to predict."""
    return [[float(word in text.lower()) for word in WORDS] + [0.1] for text in texts]


class TextTests(SimpleTestCase):
    def test_split_keeps_all_text_within_the_limit(self):
        text = "".join(f"第{n}句說明樹的走訪方式。" for n in range(100))
        chunks = split_page(text)
        self.assertTrue(len(chunks) > 1 and all(len(chunk) <= CHUNK for chunk in chunks))
        self.assertTrue(all(any(f"第{n}句說明樹的走訪方式。" in chunk for chunk in chunks) for n in range(100)))
        self.assertEqual("".join(split_page("a" * 1000)).count("a") >= 1000, True)
        self.assertEqual(split_page(""), [])

    def test_lookalike_characters_become_searchable(self):
        self.assertEqual(clean("\u2f47\u671f\x00\r\n  ＡＢ１，（樹）  \r\n"), "日期\nAB1，（樹）")

    def test_embedding_errors_are_explained(self):
        for problem, text in [(HTTPError("", 404, "", {}, None), "ollama pull"), (URLError("off"), "Ollama 已啟動")]:
            with patch("planner.embeddings.request.urlopen", side_effect=problem), self.assertRaisesMessage(EmbedError, text):
                embed(["a"])


@override_settings(MEDIA_ROOT=MEDIA)
class DocumentTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.user = get_user_model().objects.create(username="a")
        self.course = Course.objects.create(user=self.user, name="資料結構")
        self.other_course = Course.objects.create(user=self.user, name="英文")
        self.task = Task.objects.create(user=self.user, course=self.course, title="期中考", deadline=at(23, day=5))
        self.step = Step.objects.create(user=self.user, task=self.task, title="tree")
        patcher = patch("planner.documents.embed", side_effect=fake_embed)
        self.embed = patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.user)

    def upload(self, data=None, name="ch4.pdf", course=None, **extra):
        data = make_pdf("Tree traversal visits every node", "", "Sort numbers in a list") if data is None else data
        return self.client.post(reverse("add_document", args=[(course or self.course).pk]), {"file": SimpleUploadedFile(name, data), **extra})

    def ready(self, *args, **extra):
        self.upload(*args, **extra)
        document = Document.objects.latest("pk")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("index_document", args=[document.pk]))
        document.refresh_from_db()
        return document

    def test_upload_and_open_the_right_page(self):
        document = self.ready()
        self.assertEqual((document.status, document.title, document.page_count, document.empty_pages), ("ready", "ch4", 3, 1))
        self.assertEqual([chunk.page for chunk in search(self.user, self.course, "tree")], [1])
        self.assertEqual([chunk.page for chunk in search(self.user, self.course, "sort")], [3])
        file = self.client.get(reverse("document_file", args=[document.pk]))
        self.assertEqual((file["Content-Type"], b"".join(file.streaming_content)[:5]), ("application/pdf", b"%PDF-"))

    def test_bad_files_are_refused_with_a_reason(self):
        self.assertContains(self.upload(b"hello"), "這不是 PDF 檔")
        with patch("planner.uploads.MAX_PDF_BYTES", 10):
            self.assertContains(self.upload(), "超過 30 MB")
        self.ready()
        self.assertContains(self.upload(name="again.pdf"), "已經有相同的檔案")
        self.assertEqual(self.upload(course=self.other_course).status_code, 302)

    def test_unreadable_files_fail_and_can_be_retried(self):
        for data, reason in [(b"%PDF-1.4 broken", "無法讀取"), (make_pdf("", ""), "可能是掃描檔"), (make_pdf(*["x"] * 201), "超過 200 頁")]:
            document = self.ready(data)
            self.assertEqual(document.status, "failed")
            self.assertIn(reason, document.error)
        self.embed.side_effect = EmbedError("無法連接本地模型")
        document = self.ready()
        self.assertContains(self.client.get(reverse("document_status", args=[document.pk])), "無法連接本地模型")
        self.embed.side_effect = fake_embed
        for _ in range(2):  # pressing retry twice must not store the passages twice
            self.client.post(reverse("index_document", args=[document.pk]))
        self.assertEqual(document.chunks.count(), 2)

    def test_search_stays_within_the_course_and_the_user(self):
        self.ready(course=self.other_course)
        self.assertEqual(search(self.user, self.course, "tree"), [])
        stranger = get_user_model().objects.create(username="b")
        self.assertEqual(search(stranger, self.other_course, "tree"), [])

    def test_unrelated_question_finds_nothing(self):
        self.ready()
        self.assertEqual(search(self.user, self.course, "graph"), [])
        self.assertEqual(len(search(self.user, self.course, "tree")), 1)

    def test_changed_model_asks_for_reindexing(self):
        document = self.ready()
        with patch.dict("os.environ", {"EMBED_MODEL": "another-model"}):
            self.assertEqual(search(self.user, self.course, "tree"), [])
            self.assertContains(self.client.get(reverse("course_detail", args=[self.course.pk])), "需要重新處理")
            self.client.post(reverse("index_document", args=[document.pk]))
            self.assertTrue(search(self.user, self.course, "tree"))

    def test_kept_source_survives_deleting_the_lecture(self):
        document = self.ready()
        StepSource.objects.create(step=self.step, document=document, title=document.title, page=1, excerpt="Tree")
        plan = PlanVersion.objects.create(user=self.user, active=True)
        item = ScheduleItem.objects.create(plan=plan, step=self.step, start=at(19), end=at(20))
        link = reverse("document_file", args=[document.pk]) + "#page=1"
        for url in (reverse("task_detail", args=[self.task.pk]), reverse("schedule_item_edit", args=[item.pk])):
            self.assertContains(self.client.get(url), link)
        path = Path(document.file.path)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("delete_document", args=[document.pk]))
        self.assertFalse(path.exists())
        self.assertEqual(DocumentChunk.objects.count(), 0)
        self.assertContains(self.client.get(reverse("task_detail", args=[self.task.pk])), "講義已刪除")

    def test_other_users_cannot_reach_anything(self):
        document = self.ready()
        source = StepSource.objects.create(step=self.step, document=document, title="x", page=1, excerpt="x")
        stranger = get_user_model().objects.create(username="b")
        self.client.force_login(stranger)
        for name, args in [("add_document", [self.course.pk]), ("document_status", [document.pk]), ("document_file", [document.pk])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 404, name)
        for name, args in [("index_document", [document.pk]), ("delete_document", [document.pk]), ("delete_source", [source.pk])]:
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 404, name)
        self.assertEqual((Document.objects.count(), StepSource.objects.count()), (1, 1))
