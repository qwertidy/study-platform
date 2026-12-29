"""Password recovery, the signing key, health checks, whole-site backups and the evaluation tools."""
import csv
import io
import json
import os
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db import DatabaseError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from config.secret import secret_key
from tools import site_backup
from . import labels, memory_use
from .local_ai import DraftError
from .models import RecoveryCode
from .notices import OcrError, read_lines
from .recovery import digest, new_code

STRONG = "Blue-Lamp-4711"


class RecoveryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("amy", password="Old-Secret-88")

    def send(self, code, name="amy", password=STRONG):
        return self.client.post(reverse("recover"), {"username": name, "code": code, "new_password1": password, "new_password2": password})

    def test_code_sets_a_new_password_once(self):
        other = self.client_class()
        other.force_login(self.user)
        code = new_code(self.user)
        self.assertNotIn(code, RecoveryCode.objects.get().digest)
        self.assertRedirects(self.send(code.lower().replace("-", " ")), reverse("login"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(STRONG))
        self.assertEqual(other.get(reverse("dashboard")).status_code, 302)  # signed out elsewhere
        self.assertContains(self.send(code, password="Other-Lamp-4712"), "使用者名稱或備用碼不正確")

    def test_wrong_input_changes_nothing(self):
        code = new_code(self.user)
        get_user_model().objects.create_user("bob", password="x")
        pages = [self.send("AAAAA"), self.send(code, name="nobody"), self.send(code, name="bob"), self.send("---")]
        for page in pages:
            self.assertContains(page, "使用者名稱或備用碼不正確")
        self.assertNotContains(self.send(code, password="123"), "使用者名稱或備用碼不正確")
        self.assertEqual(self.client.post(reverse("recover")).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Old-Secret-88"))
        self.assertTrue(RecoveryCode.objects.exists())

    def test_disabled_account(self):
        code = new_code(self.user)
        get_user_model().objects.update(is_active=False)
        self.assertContains(self.send(code), "使用者名稱或備用碼不正確")

    def test_account_page_shows_the_code_once(self):
        self.client.force_login(self.user)
        url = reverse("account")
        self.assertContains(self.client.post(url, {"action": "code", "code-password": "wrong"}), "密碼不正確")
        self.assertFalse(RecoveryCode.objects.exists())
        page = self.client.post(url, {"action": "code", "code-password": "Old-Secret-88"})
        code = page.context["code"]
        self.assertContains(page, code)
        self.assertIn("no-store", page["Cache-Control"])
        self.assertEqual(RecoveryCode.objects.get().digest, digest(code))
        self.assertNotContains(self.client.get(url), code)

    @override_settings(PUBLIC_DEMO=True)
    def test_shared_demo_account_gets_none(self):
        demo = get_user_model().objects.create_user("demo", password="Old-Secret-88")
        self.client.force_login(demo)
        self.client.post(reverse("account"), {"action": "code", "code-password": "Old-Secret-88"})
        self.assertFalse(RecoveryCode.objects.exists())

    def test_health(self):
        self.assertEqual(self.client.get("/health/").json(), {"ready": True})
        with patch("planner.health.connection.cursor", side_effect=DatabaseError):
            self.assertEqual(self.client.get("/health/").status_code, 503)


class FolderCase(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)


class KeyTests(FolderCase):
    def test_key_is_made_once(self):
        path = self.folder / "private" / "key"
        with patch.dict(os.environ, SECRET_KEY=""):
            key = secret_key(path)
            self.assertEqual(secret_key(path), key)
        self.assertGreater(len(key), 50)
        self.assertEqual([p.name for p in path.parent.iterdir()], ["key"])
        with patch.dict(os.environ, SECRET_KEY="own"):
            self.assertEqual(secret_key(path), "own")

    def test_token_goes_to_text_recognition(self):
        with patch.dict(os.environ, AI_SERVICE_TOKEN="t"), patch("planner.notices.request.urlopen", side_effect=OSError) as call, self.assertRaises(OcrError):
            read_lines(b"x")
        self.assertEqual(call.call_args[0][0].get_header("X-service-token"), "t")


class SiteBackupTests(FolderCase):
    def setUp(self):
        super().setUp()
        self.old = {"ENGINE": "django.db.backends.sqlite3", "NAME": self.folder / "old.sqlite3"}
        self.new = {**self.old, "NAME": self.folder / "new.sqlite3"}
        db = sqlite3.connect(self.old["NAME"])
        db.executescript("create table t (x); insert into t values (7);")
        db.close()
        self.media = self.folder / "media"
        (self.media / "a").mkdir(parents=True)
        (self.media / "a" / "講義.pdf").write_bytes(b"pdf")

    def test_round_trip(self):
        file = site_backup.backup(self.old, self.media, self.folder / "backups")
        target = self.folder / "media2"
        site_backup.restore(self.new, target, file, 0)
        db = sqlite3.connect(self.new["NAME"])
        self.assertEqual(db.execute("select x from t").fetchall(), [(7,)])
        db.close()
        self.assertEqual((target / "a" / "講義.pdf").read_bytes(), b"pdf")
        self.assertEqual(len(list((self.folder / "backups").iterdir())), 1)

    def test_nothing_is_overwritten(self):
        file = site_backup.backup(self.old, self.media, self.folder / "backups")
        for media, accounts in ((self.folder / "empty", 1), (self.media, 0)):
            with self.assertRaises(site_backup.BackupError):
                site_backup.restore(self.new, media, file, accounts)
        with self.assertRaises(site_backup.BackupError):
            site_backup.restore({**self.new, "ENGINE": "django.db.backends.postgresql"}, self.folder / "empty", file, 0)
        self.assertFalse(self.new["NAME"].exists())

    def test_wrong_files(self):
        plain, other = self.folder / "a.zip", self.folder / "b.zip"
        plain.write_bytes(b"no")
        with zipfile.ZipFile(other, "w") as archive:
            archive.writestr("info.json", "[]")
        for path in (plain, other, self.folder / "missing.zip"):
            with self.assertRaises(site_backup.BackupError):
                site_backup.restore(self.new, self.folder / "empty", path, 0)


class NoticeComparisonTests(FolderCase):
    def fill(self, rows, encoding="utf-8-sig"):
        with (self.folder / "labels.csv").open("w", encoding=encoding, newline="") as file:
            csv.writer(file).writerows([labels.COLUMNS, *rows])

    def test_labels(self):
        with self.assertRaises(labels.LabelError):
            labels.make_labels(self.folder)
        (self.folder / "1.jpg").write_bytes(b"x")
        self.assertEqual(labels.make_labels(self.folder), 1)
        with self.assertRaises(labels.LabelError):  # never replaces answers
            labels.make_labels(self.folder)
        for encoding in ("utf-8-sig", "cp950"):
            self.fill([["1.jpg", "資料結構", "作業三", "作業", "2027/1/8", "9:05:00", ""], [""] * 7], encoding)
            label, = labels.read_labels(self.folder)
            self.assertEqual((label["course"], label["kind"], label["date"], label["time"]), ("資料結構", "assignment", "2027-01-08", "09:05"))

    def test_label_problems_name_the_row(self):
        (self.folder / "1.jpg").write_bytes(b"x")
        good = ["1.jpg", "", "", "作業", "", "", ""]
        for column, value in ((0, "2.jpg"), (0, ""), (3, ""), (4, "2027/2/30"), (4, "一月"), (5, "25:00")):
            row = list(good)
            row[column] = value
            self.fill([good, row] if any(row) else [good])
            with self.subTest(value=value), self.assertRaisesMessage(labels.LabelError, "第 3 列"):
                labels.read_labels(self.folder)

    def test_edit_distance(self):
        for a, b, n in (("", "", 0), ("abc", "", 3), ("期限", "期陳", 1), ("0823", "823", 1), ("ab", "ba", 2)):
            self.assertEqual(labels.edit_distance(a, b), n)

    def run_command(self, *args, **options):
        out = io.StringIO()
        call_command("evaluate_notices", str(self.folder), *args, stdout=out, **options)
        return out.getvalue()

    @patch("planner.management.commands.evaluate_notices.unload_model")
    @patch("planner.memory_use.vram_used", return_value=None)
    def test_report(self, *_):
        (self.folder / "1.jpg").write_bytes(b"x")
        text = "資料結構 作業三\n繳交期限：2027/01/08 23:59"
        self.fill([["1.jpg", "資料結構", "作業三", "作業", "2027/1/8", "23:59", text]])
        report = self.folder / "report.md"
        answer = {"course": "資料結構", "title": "作業三", "kind": "assignment", "date": "2027-01-08", "time": "23:00"}
        module = "planner.management.commands.evaluate_notices."
        with patch(module + "read_image", return_value=text.replace("限", "陳")), patch(module + "ask_model", return_value=answer), patch("planner.notices.ask_model", return_value=answer):
            out = self.run_command("--routes", "ABCD", "--larger-model", "big", "--report", str(report))
        self.assertIn("character error rate of text recognition: 3.7%", out)
        table = report.read_text(encoding="utf-8")
        self.assertIn("| 期限（日期和時間）全對 | 0/1（0%） | 0/1（0%） | 1/1（100%） | 1/1（100%） |", table)
        self.assertIn("較大的模型：big", table)
        self.assertIn("無法測量", table)

    def test_command_problems(self):
        with self.assertRaisesMessage(CommandError, "--make-labels"):
            self.run_command()
        (self.folder / "1.jpg").write_bytes(b"x")
        self.assertIn("1 張", self.run_command("--make-labels"))
        self.fill([["1.jpg", "", "", "作業", "", "", ""]])
        for routes in ("", "X", "B"):
            with self.assertRaises(CommandError):
                self.run_command("--routes", routes)

    def test_peak_memory(self):
        with patch.object(memory_use, "ram_used", side_effect=[100, 300, 200] + [50] * 50), patch.object(memory_use, "vram_used", return_value=None), memory_use.PeakMemory() as peak:
            peak.look()
        self.assertEqual((peak.ram, peak.vram), (300, None))
        self.assertGreater(memory_use.ram_used(), 0)


class StepRatingTests(FolderCase):
    def test_sheet_and_summary(self):
        path, out = self.folder / "steps.csv", io.StringIO()
        with patch("planner.management.commands.evaluate_steps.generate_step_draft", side_effect=[DraftError("壞格式")] + [[{"title": "讀題", "minutes": 30, "detail": ""}]] * 9):
            call_command("evaluate_steps", str(path), stdout=out)
        rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig"), newline="")))
        self.assertEqual(len(rows), 11)
        with self.assertRaisesMessage(CommandError, "還沒有填寫"):
            call_command("evaluate_steps", str(path), "--summary", stdout=out)
        rows[1][4:6], rows[2][4:6] = ["2", "3"], ["5", "4"]
        with path.open("w", encoding="utf-8-sig", newline="") as file:
            csv.writer(file).writerows(rows)
        call_command("evaluate_steps", str(path), "--summary", stdout=out)
        self.assertIn("可執行（1-5）：平均 3.50，共 2 個評分", out.getvalue())
        with self.assertRaises(CommandError):  # an existing sheet is never replaced
            call_command("evaluate_steps", str(path), stdout=out)
