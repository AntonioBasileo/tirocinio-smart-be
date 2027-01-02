"""Settings for the test suite: a disposable SQLite database, whatever the environment.

Importing this module is what makes the settings safe: `tests` does it before anything else.
Run with: python -m unittest discover -s tests -t .
"""

import atexit
import os
import secrets
import shutil
import tempfile
from pathlib import Path

from sqlalchemy import Engine, create_engine, event

# Forced, not defaulted: the DB_* variables of development must never reach the tests. These only
# satisfy config.settings: the engines are replaced below.
os.environ["DB_HOST"] = "localhost"
os.environ["DB_PORT"] = "3306"
os.environ["DB_NAME"] = os.environ["DB_USER"] = "unused"
os.environ["DB_PASSWORD"] = secrets.token_urlsafe(16)
os.environ["APP_DEBUG"] = "false"
os.environ["APP_ALLOWED_HOSTS"] = "localhost,127.0.0.1,testserver"
os.environ["APP_CSRF_TRUSTED_ORIGINS"] = ""
os.environ["APP_FRONTEND_URL"] = "https://app.example.test"
os.environ["DB_SSL_CA"] = ""
# config.settings, imported below, must not read the developer's file of real values.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

from config import settings  # noqa: E402  (must follow the environment)

# A file of its own, removed at the end: in memory, every thread would see another database.
_folder = tempfile.mkdtemp(prefix="tirocinio-test-")
atexit.register(shutil.rmtree, _folder, ignore_errors=True)
DATABASE_FILE = Path(_folder) / "test.sqlite3"


def create_test_engine() -> Engine:
    engine = create_engine(
        f"sqlite:///{DATABASE_FILE}",
        connect_args={"autocommit": False, "check_same_thread": False},
        hide_parameters=True,
    )

    @event.listens_for(engine, "connect")
    def configure(connection, _record):
        # The pragmas cannot run inside a transaction.
        connection.autocommit = True
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")  # Who reads does not block who writes.
        connection.autocommit = False

    return engine


settings.create_database_engine = create_test_engine
settings.create_probe_engine = create_test_engine
settings.PASSWORD_ITERATIONS = 1  # Speed, tests only.
