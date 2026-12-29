"""Settings while the site is shown on a public address. Started by tools/demo.py only."""
import os
from .settings import *  # noqa: F403
from .settings import BASE_DIR, DATABASES

PUBLIC_DEMO = True  # no admin site
MAX_ACCOUNTS = 30  # anyone with the address can sign up
DEBUG = False
SECRET_KEY = os.environ["DEMO_SECRET_KEY"]
# The site itself listens on this computer only; the tunnel is the only way in, so its headers can be trusted.
HOST = os.getenv("DEMO_HOST", "")
ALLOWED_HOSTS = ["127.0.0.1", "localhost", *([HOST] if HOST else [])]  # the first two work on this computer only
CSRF_TRUSTED_ORIGINS = [f"https://{HOST}"] if HOST else []
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
# Demo data stays apart from everyday data.
DEMO_ROOT = BASE_DIR / ".demo"
DATABASES["default"]["NAME"] = "study_demo" if DATABASES["default"]["ENGINE"].endswith("postgresql") else DEMO_ROOT / "demo.sqlite3"
MEDIA_ROOT = DEMO_ROOT / "media"
