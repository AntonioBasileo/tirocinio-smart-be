"""Loading of the settings and MySQL configuration. Nothing here opens a connection."""

import atexit
import datetime
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, mock

import pymysql
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from sqlalchemy.exc import OperationalError

from config.database import is_remote, mysql_engine

ROOT = Path(__file__).resolve().parent.parent
MARKER = "Zq7vSENTINEL"


def throwaway_ca():
    """A certificate authority made up for the run: nothing connects with it."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "tirocinio test CA")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    with tempfile.NamedTemporaryFile("wb", suffix=".pem", delete=False) as file:
        file.write(certificate.public_bytes(serialization.Encoding.PEM))
    atexit.register(Path(file.name).unlink, missing_ok=True)
    return file.name


CA = throwaway_ca()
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
        "PYTHON_DOTENV_DISABLED": "1",  # Never the file of real values of the developer.
    } | DATABASE
    return subprocess.run(  # noqa: S603  (fixed interpreter and code)
        [sys.executable, "-c", f"import config.settings\n{code}"],
        cwd=ROOT,
        env={k: v for k, v in (base | env).items() if v is not None},
        capture_output=True,
        text=True,
        timeout=60,
    )


class MySqlConfigurationTests(TestCase):
    def connected_with(self, *arguments, **options):
        """What the driver is given, without a connection being made."""
        engine = mysql_engine(*arguments, **options)
        self.addCleanup(engine.dispose)
        refused = pymysql.err.OperationalError(2003, "refused by the test")
        with (
            mock.patch("pymysql.connect", side_effect=refused) as connect,
            self.assertRaises(OperationalError),
        ):
            engine.connect()
        return engine, connect.call_args.kwargs

    def test_engine_and_options(self):
        engine, options = self.connected_with("db.invalid", 3307, "smart", "u", "p")
        self.assertEqual(engine.url.drivername, "mysql+pymysql")
        self.assertEqual(
            (options["host"], options["port"], options["database"]), ("db.invalid", 3307, "smart")
        )
        self.assertEqual(options["charset"], "utf8mb4")
        self.assertIn("STRICT_TRANS_TABLES", options["init_command"])
        self.assertFalse([name for name in options if name.startswith("ssl")])
        self.assertFalse(engine.echo)
        self.assertTrue(engine.hide_parameters)
        pool = engine.pool
        self.assertEqual((pool.size(), pool._max_overflow, pool.timeout()), (10, 30, 10))
        self.assertTrue(pool._pre_ping)
        self.assertEqual(pool._recycle, 1800)
        # What SQLAlchemy sets on every connection it opens.
        self.assertEqual(engine.dialect._on_connect_isolation_level, "READ COMMITTED")

    def test_a_ca_requires_tls_and_verifies_the_server(self):
        for probe in (False, True):
            with self.subTest(probe=probe):
                _, options = self.connected_with("db.invalid", 1, "s", "u", "p", CA, probe=probe)
                tls = {name: value for name, value in options.items() if name.startswith("ssl")}
                self.assertEqual(
                    tls,
                    {"ssl_ca": CA, "ssl_verify_cert": True, "ssl_verify_identity": True},
                )
                # What the driver makes of it, without connecting.
                connection = pymysql.connect(host="db.invalid", defer_connect=True, **tls)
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


class SettingsLoadingTests(TestCase):
    def printed(self, expression, **env):
        code = f"from config import settings as s\nprint({expression})"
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

    URL = "s.create_database_engine().url"

    def test_the_database_comes_from_the_db_variables(self):
        names = ("drivername", "host", "port", "database", "username", "password")
        expression = ", ".join(f"{self.URL}.{name}" for name in names)
        printed = self.printed(
            expression,
            DB_HOST="h.invalid",
            DB_PORT="3310",
            DB_NAME="n",
            DB_USER="u",
            DB_PASSWORD="p@ss:w/#",  # noqa: S106  (made up)
        )
        self.assertEqual(printed, "mysql+pymysql h.invalid 3310 n u p@ss:w/#")

    def test_host_and_port_have_local_defaults(self):
        printed = self.printed(
            f"{self.URL}.host, {self.URL}.port",
            DB_HOST=None,
            DB_PORT=None,
            DB_SSL_CA=None,
        )
        self.assertEqual(printed, "localhost 3306")

    def test_name_user_and_password_are_required(self):
        for missing in ("DB_NAME", "DB_USER", "DB_PASSWORD"):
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
            "import config.test_settings\nfrom config import settings as s\n"
            "print(s.create_database_engine().url, s.create_probe_engine().url)",
            DB_HOST=f"{MARKER}.invalid",
            DB_PORT="3399",
            DB_NAME=MARKER,
            DB_USER=MARKER,
            DB_PASSWORD=MARKER,
        )
        # config.settings was already loaded here: the engines are replaced all the same.
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        urls = result.stdout.split()
        self.assertEqual(len(urls), 2)
        for url in urls:
            self.assertTrue(url.startswith("sqlite:///"), url)
            self.assertIn("tirocinio-test-", url)
        self.assertNotIn(MARKER, result.stdout)

    def test_secure_defaults_and_development_mode(self):
        expression = (
            "s.DEBUG, s.LOGIN_COOKIE_SECURE, s.LOGIN_LIFETIME_SECONDS, s.FRONTEND_URL,"
            " s.REDIRECT_URI_SCHEMES"
        )
        self.assertEqual(
            self.printed(expression, APP_ALLOWED_HOSTS="smart.example.test"),
            "False True 28800 https://smart.example.test ('https',)",
        )
        self.assertEqual(
            self.printed(expression, APP_DEBUG="true"),
            "True False 28800 http://localhost:4200 ('https', 'http')",
        )

    def test_the_frontend_url_loses_its_final_slash(self):
        # That it is the issuer: tests.test_oauth.
        printed = self.printed("s.FRONTEND_URL", APP_FRONTEND_URL="https://a.example.test/")
        self.assertEqual(printed, "https://a.example.test")

    def test_the_mail_and_the_old_django_variables_are_ignored(self):
        expression = "sorted((k, repr(v)) for k, v in vars(s).items() if k.isupper())"
        names = ("HOST", "PORT", "USER", "PASSWORD", "USE_TLS", "FROM")
        old = {f"{prefix}_EMAIL_{n}": MARKER for prefix in ("APP", "DJANGO") for n in names}
        old |= {
            f"DJANGO_{name}": MARKER
            for name in ("SECRET_KEY", "DEBUG", "ALLOWED_HOSTS", "FRONTEND_URL")
        }
        for debug in ("false", "true"):
            with self.subTest(debug=debug):
                env = {"APP_DEBUG": debug, "APP_ALLOWED_HOSTS": "a.example.test"}
                # The engines are partial objects, printed with their address.
                printed = re.sub(r"0x[0-9a-f]+", "", self.printed(expression, **env, **old))
                without = re.sub(r"0x[0-9a-f]+", "", self.printed(expression, **env))
                self.assertEqual(printed, without)
                self.assertNotIn(MARKER, printed)

    def test_cookie_name_in_development(self):
        result = load_settings("from api.auth import COOKIE\nprint(COOKIE)", APP_DEBUG="true")
        self.assertEqual(result.stdout.strip(), "tirocinio_login", result.stderr[-2000:])


class StartupCheckTests(TestCase):
    UNSAFE = (
        ("APP_CSRF_TRUSTED_ORIGINS", "null", "APP_CSRF_TRUSTED_ORIGINS"),
        ("APP_CSRF_TRUSTED_ORIGINS", "https://a.test,NULL", "APP_CSRF_TRUSTED_ORIGINS"),
        ("APP_CSRF_TRUSTED_ORIGINS", "*", "APP_CSRF_TRUSTED_ORIGINS"),
        ("APP_CSRF_TRUSTED_ORIGINS", "https://*.a.test", "APP_CSRF_TRUSTED_ORIGINS"),
        ("APP_ALLOWED_HOSTS", "*", "APP_ALLOWED_HOSTS"),
        ("APP_ALLOWED_HOSTS", "a.test,.example.test", "APP_ALLOWED_HOSTS"),
        ("APP_FRONTEND_URL", "http://a.test", "APP_FRONTEND_URL"),
        ("APP_FRONTEND_URL", "a.test", "APP_FRONTEND_URL"),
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
                env = {"APP_DEBUG": "true", name: value}
                result = load_settings("", **env)
                self.assertEqual(result.returncode, 0, result.stderr[-2000:])

    def test_empty_allowed_hosts_is_refused(self):
        for value in ("", " , "):
            with self.subTest(value=value):
                result = load_settings("", APP_ALLOWED_HOSTS=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("APP_ALLOWED_HOSTS is empty", result.stderr)

    def test_safe_values_start(self):
        result = load_settings(
            "",
            APP_ALLOWED_HOSTS="smart.example.test,localhost",
            APP_CSRF_TRUSTED_ORIGINS="https://app.example.test",
            APP_FRONTEND_URL="https://app.example.test",
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
