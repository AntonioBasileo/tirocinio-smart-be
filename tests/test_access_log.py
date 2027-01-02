"""The access log of uvicorn: method, route and status, without ids nor query strings, since a log
cannot be cleaned of an erased trainee (decision of the user)."""

import http.client
import logging
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path
from unittest import TestCase
from uuid import uuid4

from api.main import create_app
from api.routes import ROUTERS

ROOT = Path(__file__).resolve().parent.parent
LINE = '%s - "%s %s HTTP/%s" %d'
# The command line of uvicorn, after the settings of the tests have replaced the database.
SERVE = "import config.test_settings, uvicorn; uvicorn.main()"
TRAINEE = uuid4()
TRACES = ("zelinda", "quarantotto", "0777123456", "studenti.ente.test", "%40")


def filters():
    return [f for f in logging.getLogger("uvicorn.access").filters if "Redacted" in repr(type(f))]


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class FilterTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        create_app()  # Which installs the filter: not left to the tests that ran before.

    def written(self, message, *args):
        logger = logging.getLogger("uvicorn.access")
        handler, level = Lines(), logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            logger.info(message, *args)
        finally:
            logger.removeHandler(handler)
            logger.setLevel(level)
        return handler.lines

    def shown(self, target, method="GET", status=200):
        (line,) = self.written(LINE, "127.0.0.1:5", method, target, "1.1", status)
        return line

    def test_method_route_and_status_of_every_endpoint_stay(self):
        for router in ROUTERS:
            for route in router.routes:
                for method in route.methods:
                    with self.subTest(method=method, path=route.path):
                        target = re.sub(r"\{\w+\}", lambda _: str(uuid4()), route.path)
                        route_shown = re.sub(r"\{\w+\}", "{id}", route.path)
                        self.assertEqual(
                            self.shown(target, method, 418),
                            f'127.0.0.1:5 - "{method} {route_shown} HTTP/1.1" 418',
                        )

    def test_ids_however_written(self):
        for written in (
            str(TRAINEE),
            TRAINEE.hex,
            str(TRAINEE).upper(),
            str(TRAINEE).replace("-", "%2D"),
            "".join(f"%{ord(c):02X}" for c in str(TRAINEE)),
        ):
            with self.subTest(written=written):
                line = self.shown(f"/api/users/{written}/erase", "POST", 204)
                self.assertEqual(line, '127.0.0.1:5 - "POST /api/users/{id}/erase HTTP/1.1" 204')

    def test_queries_and_unknown_paths(self):
        query = "?q=Zelinda+Quarantotto&email=z%40studenti.ente.test&traineeCode=0777123456"
        for target, expected in (
            ("/api/users" + query, "/api/users"),
            (f"/api/trainees/{TRAINEE}?", "/api/trainees/{id}"),
            ("/zelinda/0777123456" + query, "/{id}/{id}"),
            ("/api/zelinda.quarantotto%40studenti.ente.test", "/api/{id}"),
            ("/api/users%3Fq=zelinda", "/api/{id}"),
            ("/api/Users/zelinda/", "/api/{id}/{id}/"),
            ("//api//0777123456", "//api//{id}"),
            ("http://host.test/api/users/zelinda", "{id}//{id}/api/users/{id}"),
            ("*", "{id}"),
        ):
            with self.subTest(target=target):
                line = self.shown(target)
                self.assertEqual(line, f'127.0.0.1:5 - "GET {expected} HTTP/1.1" 200')

    def test_only_the_successful_probes_are_hidden(self):
        for path in ("/health/live", "/health/ready"):
            for target in (path, path + "?from=probe"):
                with self.subTest(target=target):
                    for status in (200, 204, 399):
                        self.assertEqual(self.written(LINE, "c", "GET", target, "1.1", status), [])
                    for status in (400, 401, 500, 503):
                        self.assertIn(
                            f'{path} HTTP/1.1" {status}', self.shown(target, "GET", status)
                        )
        for other in (
            "/api/health/live",  # Where the probes were: now a request like any other.
            "/api/health/ready",
            "/health",
            "/health/live/",
            "//health/live",
            "/Health/live",
            "/api/me",
            "/x/health/live",
        ):
            with self.subTest(other=other):
                self.assertEqual(len(self.written(LINE, "c", "GET", other, "1.1", 204)), 1)

    def test_a_line_of_another_shape_is_dropped(self):
        path = f"/api/users/{TRAINEE}"
        for message, args in (
            (f"GET {path}", ()),
            ("%s %s", ("GET", path)),
            ("%s %s %s %s %s %s", ("a", "GET", path, "1.1", 200, "more")),
            ("%(path)s", ({"path": path},)),
        ):
            with self.subTest(message=message):
                self.assertEqual(self.written(message, *args), [])

    def test_one_filter_however_many_applications(self):
        create_app()
        create_app()
        self.assertEqual(len(filters()), 1)
        self.assertEqual(len(self.written(LINE, "c", "GET", "/api/me", "1.1", 200)), 1)


class ServerTests(TestCase):
    """uvicorn started as in the README, with the settings of the tests: a database of its own,
    disposable and empty."""

    def serve(self, requests, headers=None):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        server = subprocess.Popen(  # noqa: S603  (fixed interpreter and arguments)
            [sys.executable, "-c", SERVE, "config.asgi:app", "--port", str(port)],
            cwd=ROOT,
            env={"PATH": os.environ.get("PATH", ""), "PYTHON_DOTENV_DISABLED": "1"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        guard = threading.Timer(60, server.kill)  # So that a hang fails instead of blocking.
        guard.start()
        try:
            started = []
            while "Uvicorn running on" not in "".join(started[-1:]):
                started.append(server.stderr.readline())
                self.assertTrue(started[-1], "".join(started))  # Empty: the server ended.
            statuses = []
            for method, target in requests:
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                connection.request(method, target, headers=headers or {})
                statuses.append(connection.getresponse().status)
                connection.close()
            server.terminate()
            server.wait(timeout=30)
            return statuses, server.stdout.read(), "".join(started) + server.stderr.read()
        finally:
            guard.cancel()
            server.kill()
            server.wait()
            server.stdout.close()
            server.stderr.close()

    def test_the_successful_probes_leave_no_line(self):
        requests = (
            ("GET", "/health/live"),
            ("GET", "/health/ready"),
            ("GET", "/health/live?from=probe"),
            ("GET", "/api/me"),
        )
        statuses, out, err = self.serve(requests)
        self.assertEqual(statuses, [204, 204, 204, 401], err)
        lines = [line for line in out.splitlines() if " HTTP/1.1" in line]
        self.assertEqual(len(lines), 1, out + err)
        self.assertIn('"GET /api/me HTTP/1.1" 401', lines[0])

    def test_the_access_log_holds_nothing_of_who_was_searched(self):
        encoded = "".join(f"%{ord(c):02X}" for c in str(TRAINEE))
        requests = (
            ("POST", f"/api/users/{TRAINEE}/erase"),
            ("PUT", f"/api/users/{TRAINEE.hex}/trainee-code"),
            ("POST", f"/api/users/{encoded}/temporary-password"),
            ("GET", "/api/users?q=Zelinda&email=zelinda%40studenti.ente.test&n=0777123456"),
            ("GET", "/quarantotto/0777123456%2Fzelinda%3Fq=zelinda"),
        )
        statuses, out, err = self.serve(requests)
        self.assertEqual(statuses, [401] * 4 + [404])
        lines = [line for line in out.splitlines() if " HTTP/1.1" in line]
        self.assertEqual(
            [re.search(r'"(.+) HTTP/1.1" (\d+)', line).groups() for line in lines],
            [
                ("POST /api/users/{id}/erase", "401"),
                ("PUT /api/users/{id}/trainee-code", "401"),
                ("POST /api/users/{id}/temporary-password", "401"),
                ("GET /api/users", "401"),
                ("GET /{id}/{id}", "404"),  # No route: 404 also without a token.
            ],
            out + err,
        )
        everything = (out + err).lower()
        for trace in (*TRACES, str(TRAINEE), TRAINEE.hex, encoded.lower()):
            self.assertNotIn(trace, everything)

    def test_the_referer_is_never_logged_not_even_with_an_error(self):
        """The first requests after the sign-in can carry the code of /auth/callback (N10)."""
        code = "codice-finto-7f3a9c"
        referer = f"https://ente.test/auth/callback?code={code}&state=stato-finto-51b2"
        requests = (
            ("GET", "/api/app-config"),  # The child has no tables: a real 500.
            ("GET", "/api/me"),
            ("GET", "/api/nowhere"),
            ("GET", "/health/live"),
            ("POST", "/api/auth/login"),
        )
        statuses, out, err = self.serve(requests, {"Referer": referer})
        self.assertEqual(statuses[0], 500, out + err)
        self.assertEqual(statuses[3], 204, out + err)
        self.assertIn("Unexpected error", err)  # The error was logged, without the header.
        everything = out + err
        for trace in (code, "stato-finto-51b2", "auth/callback", "ente.test"):
            self.assertNotIn(trace, everything)
