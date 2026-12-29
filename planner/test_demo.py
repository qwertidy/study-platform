"""The public demo must not offer the admin site, limits sign-up, and must never touch everyday data."""
import importlib
import os
import subprocess
import sys
from unittest.mock import patch
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import clear_url_caches, reverse
import config.urls
from .models import Course, Step, StudyLog, Task


def reload_urls():
    importlib.reload(config.urls)
    clear_url_caches()


class DemoTests(TestCase):
    def test_public_mode_has_no_admin(self):
        self.addCleanup(reload_urls)  # runs after the setting is back to normal
        with override_settings(PUBLIC_DEMO=True):
            reload_urls()
            self.assertContains(self.client.get(reverse("login")), reverse("register"))
            for path in ("/admin/", "/admin/login/"):
                self.assertEqual(self.client.get(path).status_code, 404, path)

    def test_only_this_computer_and_the_public_address_are_accepted(self):
        for host, expected in (("", ["127.0.0.1", "localhost"]), ("a.trycloudflare.com", ["127.0.0.1", "localhost", "a.trycloudflare.com"])):
            done = subprocess.run([sys.executable, "-c", "from config import demo_settings as s; print(*s.ALLOWED_HOSTS)"], cwd=settings.BASE_DIR, env={**os.environ, "DEMO_SECRET_KEY": "x", "DEMO_HOST": host}, capture_output=True, text=True, check=True)
            self.assertEqual(done.stdout.split(), expected)

    def test_normal_mode_is_unchanged(self):
        page = self.client.get(reverse("login"))
        self.assertContains(page, reverse("register"))
        self.assertEqual(page["X-Frame-Options"], "DENY")

    def test_sign_up_checks_password_and_account_limit(self):
        def sign_up(name, password):
            return self.client.post(reverse("register"), {"username": name, "password1": password, "password2": password})
        self.assertEqual(sign_up("first", "short1").status_code, 200)
        self.assertEqual(get_user_model().objects.count(), 0)
        self.assertRedirects(sign_up("first", "plan-weekly-42"), reverse("dashboard"))
        self.client.logout()
        with override_settings(MAX_ACCOUNTS=1):
            self.assertContains(sign_up("second", "plan-weekly-42"), "已達上限")
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_seed_refuses_normal_settings(self):
        with self.assertRaises(CommandError):
            call_command("seed_demo")

    @patch.dict(os.environ, DEMO_PASSWORD="x")
    def test_seed_replaces_only_the_demo_account(self):
        other = get_user_model().objects.create_user("someone")
        Course.objects.create(user=other, name="自己的課")
        with override_settings(PUBLIC_DEMO=True, DEMO_ROOT="missing-folder"):
            call_command("seed_demo")
            call_command("seed_demo")
        demo = get_user_model().objects.get(username="demo")
        self.assertFalse(demo.is_staff or demo.is_superuser)
        self.assertEqual((Course.objects.filter(user=demo).count(), Course.objects.filter(user=other).count(), Task.objects.filter(user=demo, completed=False).count()), (6, 1, 5))
        self.assertEqual(StudyLog.objects.filter(user=demo).count(), 6)
        self.client.force_login(demo)
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "資料結構期中考")
        self.assertEqual(self.client.get(reverse("schedule_preview")).context["conflicts"], [])
        self.assertTrue(Step.objects.filter(user=demo, splittable=False).exists())
