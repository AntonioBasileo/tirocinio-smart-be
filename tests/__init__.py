"""Test suite. Refuses to load against anything but a disposable SQLite database.

Run with: python -m unittest discover -s tests -t .
"""

from tests import child_processes

child_processes.install()

# test_settings first: config.settings needs the environment it sets.
import config.test_settings as test_settings  # noqa: E402  (after the hook)
from config import settings  # noqa: E402

if settings.create_database_engine is not test_settings.create_test_engine:
    raise RuntimeError("The tests need the disposable database of config.test_settings")
