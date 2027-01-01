"""scripts/start.sh run by a real shell on a copy of the application, without any .env file.

The server listens on 127.0.0.1 only, its settings are invented and its database is on a closed
port. Every process started here is in a group of its own, which is killed at the end.
"""

import contextlib
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parent.parent
# The `sh` of this machine, and dash, which is the `sh` of the image.
SHELLS = [shell for shell in ("/bin/sh", "/bin/dash") if Path(shell).exists()]
VENV = str(Path(sys.executable).parent)
SECRET = "invented-secret-key-3c1f9a7e52b84d06a1e9f0c7b2d45a68"  # noqa: S105  (invented)
PASSWORD = "invented-database-password-9e2b"  # noqa: S105  (invented)
SETTINGS = {
    "DJANGO_SECRET_KEY": SECRET,
    "DB_NAME": "invented-database-name",
    "DB_USER": "invented-database-user",
    "DB_PASSWORD": PASSWORD,
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "1",
}
LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d (INFO|ERROR) start\.sh: (.*)$")
LIMIT = 20  # Seconds for anything to happen, shorter than the 25 of the graceful shutdown.


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Script:
    """The script under `shell`, started from another folder, or as the Dockerfile does."""

    def __init__(self, test, root, shell="/bin/sh", args=(), path=None, env=None, relative=False):
        elsewhere = root.parent / "elsewhere"
        elsewhere.mkdir(exist_ok=True)
        environment = {
            "PATH": path or f"{VENV}:/usr/bin:/bin",
            "PYTHON_DOTENV_DISABLED": "1",
            **(SETTINGS if env is None else env),
        }
        self.process = subprocess.Popen(  # noqa: S603  (fixed shell and arguments)
            [shell, "scripts/start.sh" if relative else str(root / "scripts" / "start.sh"), *args],
            cwd=root if relative else elsewhere,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
            # A shell cannot trap a signal it inherits as ignored, as SIGINT can be here.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
        self.out, self.err = [], []
        self.readers = [
            threading.Thread(target=lambda s=s, k=k: k.extend(iter(s.readline, "")), daemon=True)
            for s, k in ((self.process.stdout, self.out), (self.process.stderr, self.err))
        ]
        for reader in self.readers:
            reader.start()
        test.addCleanup(self.close)
        self.test = test

    def output(self):
        return "".join(self.out) + "".join(self.err)

    def wait_for(self, text):
        deadline = time.monotonic() + LIMIT
        while text not in "".join(self.err):
            if time.monotonic() > deadline or not self.readers[1].is_alive():
                self.test.assertIn(text, "".join(self.err), self.output())
            time.sleep(0.01)

    def children(self):
        found = subprocess.run(  # noqa: S603
            ["/usr/bin/pgrep", "-P", str(self.process.pid)],
            env={"PYTHON_DOTENV_DISABLED": "1"},
            capture_output=True,
            text=True,
        )
        return [int(pid) for pid in found.stdout.split()]

    def send(self, number, to_the_group=False):
        (os.killpg if to_the_group else os.kill)(self.process.pid, number)

    def finish(self):
        """The status of the script, once nothing of it is left."""
        try:
            status = self.process.wait(LIMIT)
        except subprocess.TimeoutExpired:
            self.test.fail(
                f"the script is still running, children {self.children()}\n{self.output()}"
            )
        for reader in self.readers:
            reader.join(LIMIT)
            self.test.assertFalse(reader.is_alive(), "something still holds the output")
        with self.test.assertRaises(ProcessLookupError, msg="a process is left"):
            os.killpg(self.process.pid, 0)
        return status

    def lines(self):
        """The lines of the script itself, as (level, message)."""
        return [m.groups() for line in self.err if (m := LINE.match(line.rstrip("\n")))]

    def close(self):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait()
        for reader in self.readers:
            reader.join(LIMIT)
        self.process.stdout.close()
        self.process.stderr.close()


class ScriptTestCase(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name).resolve()
        cls.root = cls.folder / "copy"
        for name in ("api", "config", "tirocinio_smart", "scripts"):
            ignored = shutil.ignore_patterns("__pycache__", ".env*")
            shutil.copytree(ROOT / name, cls.root / name, ignore=ignored)

    def start(self, **options):
        return Script(self, self.root, **options)

    def serve(self, **options):
        """Listening on the loopback address: the last options win over those of the script."""
        port = free_port()
        script = self.start(args=("--host", "127.0.0.1", "--port", str(port)), **options)
        script.wait_for(f"Uvicorn running on http://127.0.0.1:{port}")
        return script, port

    def assert_log(self, script, level, end):
        """One line for the start and one for the end, and no value of the configuration."""
        self.assertEqual(
            script.lines(),
            [("INFO", "Application starting"), (level, end)],
            script.output(),
        )
        for value in SETTINGS.values():
            if value not in ("127.0.0.1", "1"):
                self.assertNotIn(value, script.output())

    def assert_stopped(self, script, *names):
        """`names`: the signals sent, any of which the last line may name."""
        self.assertEqual(script.finish(), 143, script.output())
        message = "Application stopped on request ({}), exit status 143"
        named = [n for n in names if ("INFO", message.format(n)) in script.lines()]
        self.assert_log(script, "INFO", message.format((named or names)[0]))

    def stub(self, name, body):
        """A folder holding a command of this name, to put first in PATH."""
        folder = Path(tempfile.mkdtemp(dir=self.folder))
        (folder / name).write_text("#!/bin/sh\n" + body)
        (folder / name).chmod(0o755)
        return folder


class StopTests(ScriptTestCase):
    def open_request(self, port):
        """A request the application is handling: it has asked for the body, not sent yet."""
        client = socket.create_connection(("127.0.0.1", port), timeout=LIMIT)
        self.addCleanup(client.close)
        client.sendall(
            f"POST /api/auth/login HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            f"Origin: http://127.0.0.1:{port}\r\n"
            "Content-Type: application/json\r\nContent-Length: 2\r\n"
            "Expect: 100-continue\r\nConnection: close\r\n\r\n".encode()
        )
        first = client.recv(1024)
        self.assertTrue(first.startswith(b"HTTP/1.1 100"), first)
        return client

    def test_the_request_under_way_is_completed_also_with_a_repeated_signal(self):
        for shell in SHELLS:
            for first, second in ((signal.SIGTERM, signal.SIGINT), (signal.SIGINT, signal.SIGINT)):
                for group in (False, True):
                    with self.subTest(shell=shell, signal=first.name, group=group):
                        script, port = self.serve(shell=shell)
                        client = self.open_request(port)
                        script.send(first, group)
                        script.wait_for("Waiting for connections to close")
                        script.send(second, group)
                        script.send(signal.SIGTERM, group)
                        time.sleep(0.2)  # Lets a forced exit show, if the signals caused one.
                        self.assertIsNone(script.process.poll(), script.output())
                        client.sendall(b"{}")
                        answer = b"".join(iter(lambda c=client: c.recv(4096), b""))
                        self.assertRegex(answer, rb"^HTTP/1\.1 4\d\d ", script.output())
                        self.assert_stopped(script, first.name, second.name, "SIGTERM")

    def test_a_request_longer_than_the_repeats_of_the_signal_is_completed(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                script, port = self.serve(shell=shell)
                client = self.open_request(port)
                script.send(signal.SIGTERM)
                time.sleep(2.5)  # The script sends SIGTERM again every second.
                self.assertIsNone(script.process.poll(), script.output())
                client.sendall(b"{}")
                answer = b"".join(iter(lambda c=client: c.recv(4096), b""))
                self.assertRegex(answer, rb"^HTTP/1\.1 4\d\d ", script.output())
                self.assert_stopped(script, "SIGTERM")

    def test_a_request_that_outlasts_the_limit_of_uvicorn(self):
        """The limit of 25 seconds shortened: the last options win."""
        port = free_port()
        args = ("--host", "127.0.0.1", "--port", str(port), "--timeout-graceful-shutdown", "2")
        script = self.start(args=args)
        script.wait_for(f"Uvicorn running on http://127.0.0.1:{port}")
        self.open_request(port)
        started = time.monotonic()
        script.send(signal.SIGTERM)
        self.assert_stopped(script, "SIGTERM")
        self.assertTrue(2 <= time.monotonic() - started < 8, script.output())

    def test_a_server_that_ignores_the_stop_and_ends_by_itself(self):
        """The script waits for it, then reports its status, in a single line."""
        ended = {
            0: ("INFO", "Application stopped on request (SIGTERM), exit status 0"),
            7: ("ERROR", "Application stopped on request (SIGTERM) with an error, exit status 7"),
        }
        for shell in SHELLS:
            for status, (level, message) in ended.items():
                with self.subTest(shell=shell, status=status):
                    ready = Path(tempfile.mkdtemp(dir=self.folder)) / "ready"
                    body = f'trap "" TERM\n: > "{ready}"\nsleep 1.5\nexit {status}\n'
                    path = f"{self.stub('uvicorn', body)}:/usr/bin:/bin"
                    script = self.start(shell=shell, path=path)
                    deadline = time.monotonic() + LIMIT
                    while not ready.exists():
                        self.assertLess(time.monotonic(), deadline, script.output())
                        time.sleep(0.01)
                    started = time.monotonic()
                    script.send(signal.SIGTERM)
                    self.assertEqual(script.finish(), status, script.output())
                    self.assert_log(script, level, message)
                    # Not before the server, and soon after it.
                    self.assertTrue(1 < time.monotonic() - started < 8, script.output())

    def test_a_signal_while_the_server_is_still_loading(self):
        for shell in SHELLS:
            for number in (signal.SIGTERM, signal.SIGINT):
                for group in (False, True):
                    with self.subTest(shell=shell, signal=number.name, group=group):
                        port = str(free_port())
                        args = ("--host", "127.0.0.1", "--port", port)
                        script = self.start(shell=shell, args=args)
                        script.wait_for("Application starting")
                        time.sleep(0.05)  # Launched, and still importing.
                        script.send(number, group)
                        self.assert_stopped(script, number.name)

    def test_a_signal_just_before_the_server_is_launched(self):
        """`date`, called for the first line, sends it: the trap runs before the launch.

        Repeated, because a signal sent to a process just forked is lost only most of the times.
        """
        for shell in SHELLS:
            for number in (signal.SIGTERM, signal.SIGINT):
                with self.subTest(shell=shell, signal=number.name):
                    for _attempt in range(2):
                        script = self.signal_before_the_launch(shell, number)
                        self.assert_stopped(script, number.name)

    def signal_before_the_launch(self, shell, number):
        """The script, signalled by `date` once its trap is set."""
        folder = Path(tempfile.mkdtemp(dir=self.folder))
        mark, pid = folder / "sent", folder / "pid"
        body = (
            f'if [ ! -e "{mark}" ]; then\n'
            f'    : > "{mark}"\n'
            f'    while [ ! -e "{pid}" ]; do sleep 0.01; done\n'
            f'    kill -{number.name[3:]} "$(cat "{pid}")"\n'
            "fi\n"
            'exec /bin/date "$@"\n'
        )
        port = str(free_port())
        script = self.start(
            shell=shell,
            args=("--host", "127.0.0.1", "--port", port),
            path=f"{self.stub('date', body)}:{VENV}:/usr/bin:/bin",
        )
        written = folder / "pid.new"
        written.write_text(str(script.process.pid))
        written.rename(pid)
        return script


class FailureTests(ScriptTestCase):
    def assert_failed(self, script, status):
        self.assertEqual(script.finish(), status, script.output())
        message = f"Application ended with an error, exit status {status}"
        self.assert_log(script, "ERROR", message)

    def test_a_missing_setting(self):
        env = {name: value for name, value in SETTINGS.items() if name != "DJANGO_SECRET_KEY"}
        script = self.start(env=env, args=("--host", "127.0.0.1", "--port", str(free_port())))
        self.assert_failed(script, 1)
        self.assertIn("DJANGO_SECRET_KEY is not set", script.output())

    def test_the_port_already_taken(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            port = str(taken.getsockname()[1])
            script = self.start(args=("--host", "127.0.0.1", "--port", port))
            # uvicorn exits with 1 when it cannot bind.
            self.assertNotEqual(status := script.finish(), 0)
        self.assert_log(script, "ERROR", f"Application ended with an error, exit status {status}")
        self.assertIn("address already in use", script.output())

    def test_uvicorn_not_installed(self):
        self.assert_failed(self.start(path="/usr/bin:/bin"), 127)

    def test_the_server_killed(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                script, _port = self.serve(shell=shell)
                (server,) = script.children()
                os.kill(server, signal.SIGKILL)
                self.assert_failed(script, 137)


class CommandTests(ScriptTestCase):
    """A stand-in for uvicorn records how it was called, and listens nowhere."""

    def test_options_extra_arguments_and_folder(self):
        record = self.folder / "called"
        folder = self.stub("uvicorn", f'pwd -P > "{record}"\nprintf "%s\\n" "$@" >> "{record}"\n')
        extra = ("--proxy-headers", "--forwarded-allow-ips", "a value with spaces", "*")
        script = self.start(args=extra, path=f"{folder}:/usr/bin:/bin")
        self.assertEqual(script.finish(), 0, script.output())
        self.assertEqual(
            record.read_text().splitlines(),
            [
                str(self.root),
                "config.asgi:app",
                "--host",
                "0.0.0.0",  # noqa: S104  (recorded, not bound)
                "--port",
                "8080",
                "--timeout-graceful-shutdown",
                "25",
                *extra,
            ],
        )
        self.assert_log(script, "INFO", "Application ended without a stop request, exit status 0")
        self.assertEqual("".join(script.out), "")  # The lines are on standard error.

    def test_a_relative_path_ignores_cdpath(self):
        decoy = Path(tempfile.mkdtemp(dir=self.folder))
        (decoy / "scripts").mkdir()
        record = self.folder / "started-in"
        uvicorn = self.stub("uvicorn", f'pwd -P > "{record}"\n')
        for shell in SHELLS:
            with self.subTest(shell=shell):
                record.unlink(missing_ok=True)
                script = self.start(
                    shell=shell,
                    relative=True,
                    path=f"{uvicorn}:/usr/bin:/bin",
                    env={**SETTINGS, "CDPATH": str(decoy)},
                )
                self.assertEqual(script.finish(), 0, script.output())
                self.assertEqual(record.read_text(), f"{self.root}\n", script.output())
