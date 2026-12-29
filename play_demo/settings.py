"""The demo server for Google Play's reviewers: made-up staff only.

Run by its own Dokploy app with DJANGO_SETTINGS_MODULE=play_demo.settings. The
live server never loads this folder.

Whatever that app's environment says, this server cannot reach the live
database, send or read mail, or use the map key: all are blanked here, before
the ordinary settings read them.
"""
import os

os.environ["DATABASE_URL"] = ""
os.environ["SQLITE_PATH"] = os.environ.get("DEMO_DIR", "/tmp") + "/play_demo.sqlite3"
os.environ["MEDIA_ROOT"] = os.environ.get("DEMO_DIR", "/tmp") + "/play_demo_media"
for name in ("EMAIL_HOST_USER", "EMAIL_HOST_PASSWORD", "OLA_MAPS_API_KEY"):
    os.environ[name] = ""
os.environ["EMAIL_HOST"] = os.environ["HR_MAIL_IMAP_HOST"] = "mail.invalid"
os.environ["EMAIL_BACKEND"] = "django.core.mail.backends.dummy.EmailBackend"
os.environ.setdefault("CORS_ALLOWED_ORIGINS", "https://payroll.systimus.in")

from payroll.settings import *  # noqa: E402,F401,F403
from payroll.settings import DATABASES, INSTALLED_APPS, MIDDLEWARE  # noqa: E402

INSTALLED_APPS = [*INSTALLED_APPS, "play_demo.apps.PlayDemoConfig"]
MIDDLEWARE = [*MIDDLEWARE, "play_demo.fresh_day.FreshDayAtSignIn"]
DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD", "")
# SQLite: two requests that write at the same moment wait for each other instead
# of one failing with "database is locked".
DATABASES["default"]["OPTIONS"] = {
    "timeout": 20,
    "transaction_mode": "IMMEDIATE",
    "init_command": "PRAGMA journal_mode=WAL;",
}
