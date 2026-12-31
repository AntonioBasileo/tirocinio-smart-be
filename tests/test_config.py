"""Loading of the settings and MySQL configuration. Nothing here opens a connection."""

import os
import subprocess
import sys
from pathlib import Path

import certifi
import pymysql
from django.test import SimpleTestCase

from config.database import is_remote, mysql_database

ROOT = Path(__file__).resolve().parent.parent
MARKER = "Zq7vSENTINEL"
CA = certifi.where()  # A real CA bundle: nothing connects with it.
# A host that never resolves, so that not even a mistake can reach a real database.
DATABASE = {
    "DB_HOST": "db.invalid",
    "DB_PORT": "1",
    "DB_NAME": "unused",
    "DB_USER": "unused",
    "DB_PASSWORD": "unused",
    "DB_SSL_CA": CA,
}


def load_settings(code, **env):
    """Load config.settings in a fresh interpreter with a controlled environment."""
    base = {
        "PATH": os.environ.get("PATH", ""),
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_SECRET_KEY": "only-for-this-subprocess-" + "x" * 40,
        "PYTHON_DOTENV_DISABLED": "1",  # Never the file of real values of the developer.
    } | DATABASE
    return subprocess.run(  # noqa: S603  (fixed interpreter and code)
        [sys.executable, "-c", f"import django; django.setup()\n{code}"],
        cwd=ROOT,
        env={k: v for k, v in (base | env).items() if v is not None},
        capture_output=True,
        text=True,
        timeout=60,
    )


class MySqlConfigurationTests(SimpleTestCase):
    def test_engine_and_options(self):
        database = mysql_database("db.invalid", 3307, "smart", "u", "p")
        self.assertEqual(database["ENGINE"], "django.db.backends.mysql")
        self.assertEqual(
            (database["HOST"], database["PORT"], database["NAME"]), ("db.invalid", 3307, "smart")
        )
        options = database["OPTIONS"]
        self.assertEqual(options["charset"], "utf8mb4")
        self.assertEqual(options["isolation_level"], "read committed")
        self.assertIn("STRICT_TRANS_TABLES", options["init_command"])
        self.assertNotIn("ssl", options)

    def test_a_ca_requires_tls_and_verifies_the_server(self):
        options = mysql_database("db.invalid", 1, "s", "u", "p", CA)["OPTIONS"]
        self.assertEqual(options["ssl"], {"ca": CA})
        # What the driver makes of it, without connecting.
        connection = pymysql.connect(host="db.invalid", ssl=options["ssl"], defer_connect=True)
        self.assertTrue(connection._ssl_required)  # Never falls back to clear text.
        self.assertTrue(connection.ctx.check_hostname)
        self.assertEqual(connection.ctx.verify_mode.name, "CERT_REQUIRED")

    def test_which_hosts_are_local(self):
        for host in ("localhost", "127.0.0.1", "::1"):
            with self.subTest(host=host):
                self.assertFalse(is_remote(host))
        for host in ("db.invalid", "10.0.0.5", "localhost.example.test", "0.0.0.0"):  # noqa: S104
            with self.subTest(host=host):
                self.assertTrue(is_remote(host))


class SettingsLoadingTests(SimpleTestCase):
    def printed(self, expression, **env):
        code = f"from django.conf import settings as s\nprint({expression})"
        result = load_settings(code, **env)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        return result.stdout.strip()

    def assert_refused(self, message, **env):
        env.setdefault("DB_PASSWORD", MARKER)
        result = load_settings("", **env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        for value in env.values():
            if value and MARKER in value:
                self.assertNotIn(MARKER, result.stderr + result.stdout)

    def test_the_database_comes_from_the_db_variables(self):
        expression = (
            "s.DATABASES['default']['ENGINE'], *(s.DATABASES['default'][k] for k in "
            "('HOST', 'PORT', 'NAME', 'USER', 'PASSWORD'))"
        )
        printed = self.printed(
            expression,
            DB_HOST="h.invalid",
            DB_PORT="3310",
            DB_NAME="n",
            DB_USER="u",
            DB_PASSWORD="p@ss:w/#",  # noqa: S106  (made up)
        )
        self.assertEqual(printed, "django.db.backends.mysql h.invalid 3310 n u p@ss:w/#")

    def test_host_and_port_have_local_defaults(self):
        printed = self.printed(
            "s.DATABASES['default']['HOST'], s.DATABASES['default']['PORT']",
            DB_HOST=None,
            DB_PORT=None,
            DB_SSL_CA=None,
        )
        self.assertEqual(printed, "localhost 3306")

    def test_name_user_password_and_secret_key_are_required(self):
        for missing in ("DB_NAME", "DB_USER", "DB_PASSWORD", "DJANGO_SECRET_KEY"):
            for value in (None, ""):
                with self.subTest(missing=missing, value=value):
                    result = load_settings("", **{missing: value})
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"Environment variable {missing} is not set", result.stderr)

    def test_a_database_url_is_not_read(self):
        url = "mysql://u:p@db.invalid/smart"
        result = load_settings("", DATABASE_URL=url, DB_NAME=None)
        self.assertIn("Environment variable DB_NAME is not set", result.stderr)

    def test_invalid_port(self):
        for port in ("0", "65536", "-1", "3306.0", " 3306", "x", "\u0663", MARKER):
            with self.subTest(port=port):
                self.assert_refused("DB_PORT is not a port number", DB_PORT=port)

    def test_a_remote_database_requires_a_ca(self):
        for ca in (None, ""):
            with self.subTest(ca=ca):
                self.assert_refused(
                    "DB_SSL_CA is required",
                    DB_HOST=f"{MARKER}.invalid",
                    DB_USER=MARKER,
                    DB_NAME=MARKER,
                    DB_SSL_CA=ca,
                )

    def test_the_test_settings_ignore_the_db_variables(self):
        result = load_settings(
            "from django.conf import settings as s\nprint(s.DATABASES)",
            DJANGO_SETTINGS_MODULE="config.test_settings",
            DB_HOST=f"{MARKER}.invalid",
            DB_PORT=MARKER,
            DB_NAME=MARKER,
            DB_USER=MARKER,
            DB_PASSWORD=MARKER,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertIn("django.db.backends.sqlite3", result.stdout)
        self.assertIn(":memory:", result.stdout)
        self.assertNotIn(MARKER, result.stdout)

    def test_secure_defaults_and_development_mode(self):
        expression = (
            "s.DEBUG, s.LOGIN_COOKIE_SECURE, s.LOGIN_LIFETIME_SECONDS, s.FRONTEND_URL,"
            " s.OAUTH2_PROVIDER['ALLOWED_REDIRECT_URI_SCHEMES']"
        )
        self.assertEqual(
            self.printed(expression, DJANGO_ALLOWED_HOSTS="smart.example.test"),
            "False True 28800 https://smart.example.test ['https']",
        )
        self.assertEqual(
            self.printed(expression, DJANGO_DEBUG="true"),
            "True False 28800 http://localhost:4200 ['https', 'http']",
        )

    def test_the_frontend_url_is_the_issuer(self):
        self.assertEqual(
            self.printed(
                "s.FRONTEND_URL, s.OAUTH2_PROVIDER['OIDC_ISS_ENDPOINT']",
                DJANGO_FRONTEND_URL="https://a.example.test/",
            ),
            "https://a.example.test https://a.example.test",
        )

    def test_the_mail_variables_are_ignored(self):
        expression = (
            "s.EMAIL_BACKEND, s.EMAIL_HOST, s.EMAIL_PORT, s.EMAIL_HOST_USER,"
            " s.EMAIL_HOST_PASSWORD, s.EMAIL_USE_TLS, s.DEFAULT_FROM_EMAIL"
        )
        names = ("HOST", "PORT", "USER", "PASSWORD", "USE_TLS", "FROM")
        mail = {f"DJANGO_EMAIL_{name}": MARKER for name in names}
        for debug in ("false", "true"):
            with self.subTest(debug=debug):
                env = {"DJANGO_DEBUG": debug, "DJANGO_ALLOWED_HOSTS": "a.example.test"}
                printed = self.printed(expression, **env, **mail)
                self.assertEqual(printed, self.printed(expression, **env))
                self.assertNotIn(MARKER, printed)

    def test_cookie_name_in_development(self):
        result = load_settings("from api.auth import COOKIE\nprint(COOKIE)", DJANGO_DEBUG="true")
        self.assertEqual(result.stdout.strip(), "tirocinio_login", result.stderr[-2000:])


class StartupCheckTests(SimpleTestCase):
    UNSAFE = (
        ("DJANGO_CSRF_TRUSTED_ORIGINS", "null", "DJANGO_CSRF_TRUSTED_ORIGINS"),
        ("DJANGO_CSRF_TRUSTED_ORIGINS", "https://a.test,NULL", "DJANGO_CSRF_TRUSTED_ORIGINS"),
        ("DJANGO_CSRF_TRUSTED_ORIGINS", "*", "DJANGO_CSRF_TRUSTED_ORIGINS"),
        ("DJANGO_CSRF_TRUSTED_ORIGINS", "https://*.a.test", "DJANGO_CSRF_TRUSTED_ORIGINS"),
        ("DJANGO_ALLOWED_HOSTS", "*", "DJANGO_ALLOWED_HOSTS"),
        ("DJANGO_ALLOWED_HOSTS", "a.test,.example.test", "DJANGO_ALLOWED_HOSTS"),
        ("DJANGO_FRONTEND_URL", "http://a.test", "DJANGO_FRONTEND_URL"),
        ("DJANGO_FRONTEND_URL", "a.test", "DJANGO_FRONTEND_URL"),
    )

    def test_unsafe_values_stop_the_start_outside_development(self):
        for name, value, mentioned in self.UNSAFE:
            with self.subTest(name=name, value=value):
                result = load_settings("", **{name: value})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn(mentioned, result.stderr)

    def test_development_accepts_them(self):
        for name, value, _ in self.UNSAFE:
            with self.subTest(name=name, value=value):
                env = {"DJANGO_DEBUG": "true", name: value}
                result = load_settings("", **env)
                self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_empty_allowed_hosts_is_refused(self):
        for value in ("", " , "):
            with self.subTest(value=value):
                result = load_settings("", DJANGO_ALLOWED_HOSTS=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("DJANGO_ALLOWED_HOSTS is empty", result.stderr)

    def test_safe_values_start(self):
        result = load_settings(
            "",
            DJANGO_ALLOWED_HOSTS="smart.example.test,localhost",
            DJANGO_CSRF_TRUSTED_ORIGINS="https://app.example.test",
            DJANGO_FRONTEND_URL="https://app.example.test",
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
