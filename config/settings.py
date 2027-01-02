"""The settings. Everything that varies or is secret comes from environment variables."""

import os
from functools import partial
from pathlib import Path

from dotenv import load_dotenv

from config.database import is_remote, mysql_engine

# .env.example holds real values, by the owner's choice: git ignores it, never add it.
# Variables already set win, a missing file is not an error, ${...} is not expanded.
ENV_FILE = Path(__file__).resolve().parent.parent / ".env.example"
load_dotenv(ENV_FILE, override=False, interpolate=False)


class ImproperlyConfigured(Exception):
    """The application cannot start with these settings. No value is ever echoed."""


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ImproperlyConfigured(f"Environment variable {name} is not set")
    return value


def _list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


DEBUG = os.environ.get("APP_DEBUG", "false").lower() == "true"
ALLOWED_HOSTS = _list("APP_ALLOWED_HOSTS", "localhost,127.0.0.1")
if not ALLOWED_HOSTS:
    raise ImproperlyConfigured("APP_ALLOWED_HOSTS is empty")

# No default for name, user and password: the application must never pick up a database by
# accident.
DB_HOST = os.environ.get("DB_HOST") or "localhost"
_port = os.environ.get("DB_PORT") or "3306"
if not (_port.isascii() and _port.isdecimal() and 0 < int(_port) < 65536):
    raise ImproperlyConfigured("DB_PORT is not a port number")
_database_ca = os.environ.get("DB_SSL_CA")
if not _database_ca and is_remote(DB_HOST):
    raise ImproperlyConfigured("DB_SSL_CA is required when the database is on another machine")
_database = (
    DB_HOST,
    int(_port),
    _required("DB_NAME"),
    _required("DB_USER"),
    _required("DB_PASSWORD"),
    _database_ca,
)
create_database_engine = partial(mysql_engine, *_database)
create_probe_engine = partial(mysql_engine, *_database, probe=True)

# PBKDF2-SHA256 (tirocinio_smart.passwords).
PASSWORD_ITERATIONS = 1_000_000

# The address of the front end as the browser sees it: the OAuth2 issuer. Never
# taken from the request.
FRONTEND_URL = (
    os.environ.get("APP_FRONTEND_URL")
    or ("http://localhost:4200" if DEBUG else f"https://{ALLOWED_HOSTS[0]}")
).rstrip("/")
# Route of the Angular sign-in page: where `authorize` sends who has not signed in.
LOGIN_PAGE = "/accedi"
# The password is asked again this long after it was typed, whatever happens in between.
LOGIN_LIFETIME_SECONDS = 8 * 60 * 60
LOGIN_COOKIE_SECURE = not DEBUG
# Origins accepted besides the one equal to the Host received.
CSRF_TRUSTED_ORIGINS = _list("APP_CSRF_TRUSTED_ORIGINS")
# The only OAuth2 client: the Angular application (public, Authorization Code with PKCE).
FRONTEND_CLIENT_ID = "tirocinio-smart-fe"
REDIRECT_URI_SCHEMES = ("https", "http") if DEBUG else ("https",)

# Outside development nothing that widens who is trusted.
if not DEBUG:
    if any(not o.lower().startswith("https://") or "*" in o for o in CSRF_TRUSTED_ORIGINS):
        raise ImproperlyConfigured("APP_CSRF_TRUSTED_ORIGINS holds only https origins")
    # A leading dot means every subdomain.
    if any("*" in host or host.startswith(".") for host in ALLOWED_HOSTS):
        raise ImproperlyConfigured("APP_ALLOWED_HOSTS cannot hold wildcards")
    if not FRONTEND_URL.startswith("https://"):
        raise ImproperlyConfigured("APP_FRONTEND_URL must use https")

# The lines of the application, administrator actions included, go to the standard error of the
# server with their time. Applied by the entry points (config.asgi and manage.py).
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"dated": {"format": "{asctime} {levelname} {name}: {message}", "style": "{"}},
    "handlers": {"stderr": {"class": "logging.StreamHandler", "formatter": "dated"}},
    "loggers": {
        "tirocinio_smart": {"handlers": ["stderr"], "level": "INFO"},
        "alembic": {"handlers": ["stderr"], "level": "INFO"},
    },
}
