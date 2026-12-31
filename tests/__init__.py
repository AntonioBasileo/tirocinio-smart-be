"""Test suite. Refuses to load against anything but the disposable in-memory database."""

from django.conf import settings

from tests import child_processes

child_processes.install()

if settings.DATABASES["default"]["ENGINE"] != "django.db.backends.sqlite3":
    raise RuntimeError("Run the tests with --settings=config.test_settings")
