"""Django settings. Everything that varies or is secret comes from environment variables."""

import os
from pathlib import Path

import pymysql
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

from config.database import is_remote, mysql_database

# .env.example holds real values, by the owner's choice: git ignores it, never add it.
# Variables already set win, a missing file is not an error, ${...} is not expanded.
ENV_FILE = Path(__file__).resolve().parent.parent / ".env.example"
load_dotenv(ENV_FILE, override=False, interpolate=False)


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ImproperlyConfigured(f"Environment variable {name} is not set")
    return value


def _list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


DEBUG = os.environ.get("DJANGO_DEBUG", "false").lower() == "true"
SECRET_KEY = _required("DJANGO_SECRET_KEY")
ALLOWED_HOSTS = _list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
if not ALLOWED_HOSTS:
    raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS is empty")

# No default for name, user and password: the application must never pick up a database by
# accident. No value is ever echoed in the errors.
DB_HOST = os.environ.get("DB_HOST") or "localhost"
_port = os.environ.get("DB_PORT") or "3306"
if not (_port.isascii() and _port.isdecimal() and 0 < int(_port) < 65536):
    raise ImproperlyConfigured("DB_PORT is not a port number")
_database_ca = os.environ.get("DB_SSL_CA")
if not _database_ca and is_remote(DB_HOST):
    raise ImproperlyConfigured("DB_SSL_CA is required when the database is on another machine")
DATABASES = {
    "default": mysql_database(
        DB_HOST,
        int(_port),
        _required("DB_NAME"),
        _required("DB_USER"),
        _required("DB_PASSWORD"),
        _database_ca,
    )
}
pymysql.install_as_MySQLdb()

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "oauth2_provider",
    "tirocinio",
]

AUTH_USER_MODEL = "tirocinio.User"
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "tirocinio.validators.common.MaximumLengthValidator"},
]

# The address of the front end as the browser sees it: base of the links sent by email and OAuth2
# issuer. Never taken from the request.
FRONTEND_URL = (
    os.environ.get("DJANGO_FRONTEND_URL")
    or ("http://localhost:4200" if DEBUG else f"https://{ALLOWED_HOSTS[0]}")
).rstrip("/")
# Route of the Angular sign-in page: where `authorize` sends who has not signed in.
LOGIN_PAGE = "/accedi"
# The password is asked again this long after it was typed, whatever happens in between.
LOGIN_LIFETIME_SECONDS = 8 * 60 * 60
LOGIN_COOKIE_SECURE = not DEBUG
# Origins accepted besides the one equal to the Host received.
CSRF_TRUSTED_ORIGINS = _list("DJANGO_CSRF_TRUSTED_ORIGINS")

# Outside development nothing that widens who is trusted.
if not DEBUG:
    if any(not o.lower().startswith("https://") or "*" in o for o in CSRF_TRUSTED_ORIGINS):
        raise ImproperlyConfigured("DJANGO_CSRF_TRUSTED_ORIGINS holds only https origins")
    # For Django a leading dot means every subdomain.
    if any("*" in host or host.startswith(".") for host in ALLOWED_HOSTS):
        raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS cannot hold wildcards")
    if not FRONTEND_URL.startswith("https://"):
        raise ImproperlyConfigured("DJANGO_FRONTEND_URL must use https")

# Without a server, development prints the emails; otherwise they are dropped, never logged: they
# hold secret links.
EMAIL_HOST = os.environ.get("DJANGO_EMAIL_HOST", "")
if EMAIL_HOST:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
elif DEBUG:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
EMAIL_PORT = int(os.environ.get("DJANGO_EMAIL_PORT") or 587)
EMAIL_HOST_USER = os.environ.get("DJANGO_EMAIL_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("DJANGO_EMAIL_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("DJANGO_EMAIL_USE_TLS", "true").lower() == "true"
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = os.environ.get("DJANGO_EMAIL_FROM") or "no-reply@localhost"

# The only OAuth2 client: the Angular application (public, Authorization Code with PKCE).
FRONTEND_CLIENT_ID = "tirocinio-smart-fe"

OAUTH2_PROVIDER = {
    "OAUTH2_VALIDATOR_CLASS": "tirocinio.oauth.Validator",
    "OIDC_ISS_ENDPOINT": FRONTEND_URL,
    "SCOPES": {"api": "Accesso a Tirocinio Smart"},
    "DEFAULT_SCOPES": ["api"],
    "PKCE_REQUIRED": True,
    "AUTHORIZATION_CODE_EXPIRE_SECONDS": 60,
    "ACCESS_TOKEN_EXPIRE_SECONDS": 10 * 60,
    # LOGIN_LIFETIME_SECONDS is the stricter limit (tirocinio.oauth.Validator).
    "REFRESH_TOKEN_EXPIRE_SECONDS": 8 * 60 * 60,
    "ROTATE_REFRESH_TOKEN": True,
    "REFRESH_TOKEN_REUSE_PROTECTION": True,
    "REFRESH_TOKEN_GRACE_PERIOD_SECONDS": 0,
    "ALLOWED_REDIRECT_URI_SCHEMES": ["https", "http"] if DEBUG else ["https"],
    "COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PASSWORD_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,
    "COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT": True,
    "COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS": True,
    "COMPLIANT_BCP_RFC9700_TOKEN_STORAGE": True,
    "COMPLIANT_BCP_RFC9700_REFRESH_TOKEN": True,
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_SCHEME": not DEBUG,
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_MATCHING": True,
    "COMPLIANT_BCP_RFC9700_PKCE_REQUIRED": True,
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"
LANGUAGE_CODE = "it"
