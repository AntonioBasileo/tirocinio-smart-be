"""The configuration file loaded by config.settings.

Every check runs in another interpreter, on a temporary copy of the project that holds a file of
invented values: the real file is never read nor copied. These children are not told to skip the
file, to see it being read, or the test settings keeping it out by themselves.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from tests.child_processes import DISABLED, ON_A_COPY

ROOT = Path(__file__).resolve().parent.parent
NAME = ".env.example"
MARKER = "Zq7vFILE"
# Characters that a shell or an interpolation would change.
ODD = f"{MARKER}$a${{DB_NAME}}$(x)#b'c\"d\\ne=f"
# Hosts that never resolve: nothing here opens a connection anyway.
FILE = f"""\
# A comment.
DB_HOST=db.invalid
DB_PORT=1
DB_NAME={MARKER}-name
DB_USER={MARKER}-user
DB_PASSWORD={ODD}
DB_SSL_CA={MARKER}-ca
DJANGO_SECRET_KEY={MARKER}-key-{"x" * 40}
DJANGO_EMAIL_HOST={MARKER}.invalid
DJANGO_EMAIL_USER='{MARKER} #quoted ${{DB_NAME}}'
DJANGO_EMAIL_PASSWORD={MARKER}-mail
DJANGO_EMAIL_PORT=2525
"""
REPORT = """\
import json, os, config
from django.conf import settings
names = ("DB_", "DJANGO_")
print(json.dumps({
    "from": config.__file__,
    "environ": {k: v for k, v in os.environ.items() if k.startswith(names)},
    "settings": repr({k: getattr(settings, k) for k in dir(settings) if k.isupper()}),
}))
"""


class EnvFileTestCase(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.project, self.elsewhere = base / "project", base / "elsewhere"
        self.elsewhere.mkdir()
        for name in ("api", "config", "tirocinio_smart"):
            shutil.copytree(
                ROOT / name, self.project / name, ignore=shutil.ignore_patterns("__pycache__")
            )
        shutil.copy(ROOT / "manage.py", self.project)
        self.write(FILE)

    def write(self, text, folder=None, name=NAME):
        ((folder or self.project) / name).write_text(text)

    def run_python(self, args, **env):
        """With nothing of the environment of who runs the tests but the PATH."""
        result = subprocess.run(  # noqa: S603  (fixed interpreter and code)
            [sys.executable, *args],
            cwd=self.elsewhere,
            env={"PATH": os.environ.get("PATH", ""), ON_A_COPY: str(self.project)} | env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        report = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(report["from"].startswith(str(self.project)), "not the copy")
        return report

    def manage(self, *options, **env):
        manage = str(self.project / "manage.py")
        return self.run_python([manage, "shell", *options, "-c", REPORT], **env)


class LoadingTests(EnvFileTestCase):
    def django_setup(self, **env):
        code = f"import sys\nsys.path.insert(0, {str(self.project)!r})\nimport django\n"
        env = {"DJANGO_SETTINGS_MODULE": "config.settings"} | env
        return self.run_python(["-c", f"{code}django.setup()\n{REPORT}"], **env)

    def asgi(self, **env):
        code = f"import sys\nsys.path.insert(0, {str(self.project)!r})\nimport config.asgi\n"
        return self.run_python(["-c", code + REPORT], **env)

    def entry_points(self, **env):
        for name, run in (
            ("django.setup", self.django_setup),
            ("manage.py", self.manage),
            ("config.asgi", self.asgi),
        ):
            with self.subTest(entry_point=name):
                yield run(**env)

    def test_read_from_any_folder_and_as_written(self):
        # A file with the same name where the command is launched is not the one of the project.
        self.write("DJANGO_EMAIL_FROM=elsewhere@x.invalid\n", folder=self.elsewhere)
        for report in self.entry_points():
            environ = report["environ"]
            self.assertEqual(environ["DB_USER"], f"{MARKER}-user")
            self.assertEqual(environ["DB_PASSWORD"], ODD)
            self.assertEqual(environ["DJANGO_EMAIL_USER"], f"{MARKER} #quoted ${{DB_NAME}}")
            self.assertEqual(environ["DJANGO_EMAIL_PASSWORD"], f"{MARKER}-mail")
            self.assertNotIn("DJANGO_EMAIL_FROM", environ)
            self.assertIn(f"{MARKER}-user", report["settings"])
            # The variables of the mail, left in an old file, do nothing.
            self.assertNotIn(f"{MARKER}-mail", report["settings"])

    def test_a_file_named_env_is_ignored(self):
        for folder in (self.project, self.elsewhere):
            self.write("DJANGO_EMAIL_FROM=dotenv@x.invalid\n", folder=folder, name=".env")
        for report in self.entry_points():
            self.assertNotIn("DJANGO_EMAIL_FROM", report["environ"])

    def test_the_environment_wins_also_when_empty(self):
        for report in self.entry_points(DB_USER="from-environment", DJANGO_EMAIL_HOST=""):
            environ = report["environ"]
            self.assertEqual(environ["DB_USER"], "from-environment")
            self.assertEqual(environ["DJANGO_EMAIL_HOST"], "")
            self.assertEqual(environ["DB_NAME"], f"{MARKER}-name")

    def test_without_the_file(self):
        (self.project / NAME).unlink()
        env = {
            "DB_NAME": "n",
            "DB_USER": "u",
            "DB_PASSWORD": "p",
            "DJANGO_SECRET_KEY": "s" * 50,
        }
        for report in self.entry_points(**env):
            self.assertEqual(report["environ"], env | {"DJANGO_SETTINGS_MODULE": "config.settings"})


class ChildProcessGuardTests(SimpleTestCase):
    """A child of the tests cannot be started if it could read the real file."""

    def start(self, **env):
        return subprocess.run(  # noqa: S603  (fixed interpreter and code)
            [sys.executable, "-c", ""], env=env, capture_output=True, timeout=60
        )

    def test_refused_without_the_variable_or_a_copy(self):
        for env in (
            {},
            {DISABLED: "0"},
            {ON_A_COPY: str(ROOT)},
            {ON_A_COPY: str(ROOT / "config")},
        ):
            with self.subTest(env=env), self.assertRaisesRegex(RuntimeError, DISABLED):
                self.start(**env)

    def test_an_inherited_environment_is_checked_too(self):
        with mock.patch.dict(os.environ):
            del os.environ[DISABLED]
            with self.assertRaisesRegex(RuntimeError, DISABLED):
                subprocess.run([sys.executable, "-c", ""], timeout=60)  # noqa: S603

    def test_allowed_with_the_variable(self):
        self.assertEqual(self.start(**{DISABLED: "1"}).returncode, 0)


class IsolationOfTheTestsTests(EnvFileTestCase):
    def test_django_set_up_with_the_test_settings_does_not_read_the_file(self):
        code = f"import sys\nsys.path.insert(0, {str(self.project)!r})\nimport django\n"
        report = self.run_python(
            ["-c", f"{code}django.setup()\n{REPORT}"],
            DJANGO_SETTINGS_MODULE="config.test_settings",
        )
        self.assert_nothing_of_the_file(report)

    def assert_nothing_of_the_file(self, report):
        self.assertNotIn(MARKER, json.dumps(report["environ"]))
        self.assertNotIn(MARKER, report["settings"])

    def test_the_command_of_the_suite_does_not_read_the_file(self):
        self.assert_nothing_of_the_file(self.manage("--settings=config.test_settings"))

    def test_git_ignores_the_file(self):
        self.assertIn(f"/{NAME}", (ROOT / ".gitignore").read_text().splitlines())
