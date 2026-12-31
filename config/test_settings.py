"""Settings for the test suite: a disposable in-memory SQLite database, whatever the environment.

Run with: python manage.py test tests --settings=config.test_settings
"""

import os
import secrets

# Forced, not defaulted: the DB_* variables of development must never reach the tests. These only
# satisfy config.settings: DATABASES is replaced below.
os.environ["DB_HOST"] = "localhost"
os.environ["DB_PORT"] = "3306"
os.environ["DB_NAME"] = os.environ["DB_USER"] = "unused"
os.environ["DB_PASSWORD"] = secrets.token_urlsafe(16)
os.environ["DJANGO_SECRET_KEY"] = secrets.token_urlsafe(50)
os.environ["DJANGO_DEBUG"] = "false"
os.environ["DJANGO_ALLOWED_HOSTS"] = "localhost,127.0.0.1,testserver"
os.environ["DJANGO_CSRF_TRUSTED_ORIGINS"] = ""
os.environ["DJANGO_FRONTEND_URL"] = "https://app.example.test"
os.environ["DB_SSL_CA"] = ""
# No mail server, whatever the environment: the test runner keeps the emails in memory.
os.environ["DJANGO_EMAIL_HOST"] = ""
os.environ["DJANGO_EMAIL_FROM"] = ""
# config.settings, imported below, must not read the developer's file of real values.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

from config.settings import *  # noqa: E402, F403  (must follow the environment)

# Disposable database, for tests and for generating migrations.
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # Speed, tests only.
