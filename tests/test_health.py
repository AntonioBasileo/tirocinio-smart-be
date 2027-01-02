"""The probes of the platform, GET /health/live and /health/ready.

No database server is ever reached: the MySQL cases use a driver that is replaced, or a socket of
the test itself that never answers.
"""

import asyncio
import secrets
import socket
import threading
import time
from types import SimpleNamespace
from unittest import TestCase, mock

import pymysql
from sqlalchemy.exc import OperationalError

from config import settings
from config.database import mysql_engine
from tests.browser import Browser
from tests.support import OAuthTestCase, make_user, reset_database
from tirocinio_smart.services.common import health

LIVE = "/health/live"
READY = "/health/ready"
TIMEOUTS = ("connect_timeout", "read_timeout", "write_timeout")
# Stands for what a driver puts in its messages: the server and the user.
DETAIL = "Access denied for user 'zelinda-user'@'db.internal.test'"


def forget_checks():
    """The module keeps the last check: each test starts without one."""
    if health._check is not None and not health._check.cancelled():
        health._check.exception(timeout=10)  # Waits: the thread must be free for the next test.
    health._check, health._started = None, 0.0


class ProbeTestMixin:
    def setUp(self):
        super().setUp()
        forget_checks()
        self.addCleanup(forget_checks)

    def answers(self, *results):
        patcher = mock.patch.object(health, "database_answers", side_effect=results)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def clock(self):
        """A clock moved by hand, seen by the module only: asyncio keeps the real one."""
        now = [1000.0]
        patcher = mock.patch.object(health, "time", SimpleNamespace(monotonic=lambda: now[0]))
        self.addCleanup(patcher.stop)
        patcher.start()
        return now

    def blocked_check(self, result=True):
        """A check that ends only when the returned event is set."""
        release = threading.Event()

        def check():
            release.wait(timeout=10)
            return result

        patcher = mock.patch.object(health, "database_answers", side_effect=check)
        self.addCleanup(patcher.stop)
        mocked = patcher.start()
        self.addCleanup(release.set)  # Runs first: cleanups are in reverse order.
        return release, mocked


class CacheTests(ProbeTestMixin, TestCase):
    def test_a_result_is_reused_for_five_seconds_then_checked_again(self):
        check, now = self.answers(True, False, True), self.clock()
        self.assertIs(asyncio.run(health.ready()), True)
        now[0] += 4.999
        self.assertIs(asyncio.run(health.ready()), True)
        self.assertEqual(check.call_count, 1)
        now[0] = 1005.0
        self.assertIs(asyncio.run(health.ready()), False)
        now[0] = 1009.0  # A failure is kept too.
        self.assertIs(asyncio.run(health.ready()), False)
        self.assertEqual(check.call_count, 2)
        now[0] = 1010.0
        self.assertIs(asyncio.run(health.ready()), True)
        self.assertEqual(check.call_count, 3)

    def test_requests_at_the_same_time_share_one_check(self):
        release, check = self.blocked_check()

        async def burst():
            waiting = [asyncio.create_task(health.ready()) for _ in range(50)]
            await asyncio.sleep(0)  # Each one has now asked.
            release.set()
            return await asyncio.gather(*waiting)

        self.assertEqual(asyncio.run(burst()), [True] * 50)
        self.assertEqual(check.call_count, 1)

    def test_who_gives_up_does_not_cancel_the_check_of_the_others(self):
        release, check = self.blocked_check()
        # The thread is busy, so the check is still waiting to start: it could be cancelled.
        busy = threading.Event()
        health._executor.submit(busy.wait, 10)
        self.addCleanup(busy.set)

        async def scenario():
            first, second = (asyncio.create_task(health.ready()) for _ in range(2))
            await asyncio.sleep(0)
            first.cancel()
            await asyncio.wait([first])
            busy.set()
            release.set()
            return await second

        self.assertIs(asyncio.run(scenario()), True)
        self.assertEqual(check.call_count, 1)

    def test_a_slow_check_is_answered_at_the_deadline_and_not_repeated(self):
        release, check = self.blocked_check()
        now = self.clock()
        with mock.patch.object(health, "DEADLINE", 0.05):
            started = time.monotonic()
            self.assertIs(asyncio.run(health.ready()), False)
            self.assertLess(time.monotonic() - started, 5)
            now[0] += 60  # Older than five seconds, but still running: no second check.
            self.assertIs(asyncio.run(health.ready()), False)
        self.assertEqual(check.call_count, 1)
        release.set()
        health._check.result(timeout=10)
        self.assertIs(asyncio.run(health.ready()), True)  # The old one ended: a new check.
        self.assertEqual(check.call_count, 2)

    def test_the_times_fit_each_other(self):
        self.assertEqual((health.DEADLINE, health.FRESH_FOR), (2.5, 5))  # Network: below.


class RouteTests(ProbeTestMixin, TestCase):
    def test_live_answers_without_a_token_and_without_the_database(self):
        check = self.answers()
        with mock.patch(
            "tirocinio_smart.services.common.accounts.user_for_access_token"
        ) as find_user:
            response = Browser().get(LIVE)
        self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertEqual(response["Cache-Control"], "no-store")
        check.assert_not_called()
        find_user.assert_not_called()

    def test_ready_answers_204_without_a_token(self):
        self.answers(True)
        response = Browser().get(READY)
        self.assertEqual((response.status_code, response.content), (204, b""))

    def test_503_tells_nothing_of_the_database_in_the_answer_or_in_the_log(self):
        broken = mock.MagicMock()
        broken.connect.side_effect = OperationalError("SELECT 1", {}, Exception(2003, DETAIL))
        with (
            mock.patch.object(settings, "create_probe_engine", return_value=broken),
            self.assertLogs(level="DEBUG") as logs,
        ):
            response = Browser().get(READY)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Content-Type"], "application/problem+json")
        self.assertEqual(response.json()["code"], "SERVICE_UNAVAILABLE")
        written = response.content.decode() + "\n".join(logs.output)
        for trace in ("zelinda", "db.internal", "Access denied", "2003", "Traceback"):
            self.assertNotIn(trace, written)
        self.assertIn("OperationalError", "\n".join(logs.output))
        broken.dispose.assert_called_once_with()

    def test_other_methods_are_refused_without_a_check(self):
        check = self.answers()
        for path in (LIVE, READY):
            for method in ("HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"):
                with self.subTest(method=method, path=path):
                    self.assertEqual(Browser().request(method, path).status_code, 405)
        check.assert_not_called()

    def test_a_host_that_is_not_allowed_is_refused_without_a_check(self):
        check = self.answers()
        for path in (LIVE, READY):
            with self.subTest(path=path):
                response = Browser().get(path, {"host": "10.1.2.3"})
                self.assertEqual(response.status_code, 400)
        check.assert_not_called()

    def test_similar_paths_are_not_probes(self):
        check = self.answers()
        for path, status in (
            ("/health", 404),
            ("/health/live/", 307),
            ("/health/ready/", 307),
            ("/Health/live", 404),
            ("/health/READY", 404),
            ("http://localhost//health/live", 404),  # The path keeps the double slash.
            ("/health//ready", 404),
            ("/api/health/live", 404),
            ("/api/health/ready", 404),
        ):
            with self.subTest(path=path):
                response = Browser().get(path)
                self.assertEqual(response.status_code, status, response.content)
        check.assert_not_called()


class TokenTests(ProbeTestMixin, OAuthTestCase):
    """The probes do not look at a token: looking it up needs the database."""

    def headers(self):
        valid = self.tokens_for(make_user())["access_token"]
        self.assertEqual(self.get_me(valid).status_code, 200)
        return (
            f"Bearer {valid}",
            f"bearer  {valid} ",
            f"Bearer {secrets.token_urlsafe(32)}",
            "Bearer",
            "Bearer ",
            "Bearer a b c",
            "Bearer \xe8\x00'\"",
            "Bearer " + "x" * 5000,
            "Basic !!!",
        )

    def test_no_lookup_whatever_the_token_and_even_if_the_lookup_would_fail(self):
        headers = self.headers()
        failing = RuntimeError(DETAIL)
        for ready, status in ((True, 204), (False, 503)):
            forget_checks()
            with (
                mock.patch.object(health, "database_answers", return_value=ready),
                mock.patch(
                    "tirocinio_smart.services.common.accounts.user_for_access_token",
                    side_effect=failing,
                ) as find_user,
            ):
                for value in headers:
                    with self.subTest(ready=ready, header=value[:20]):
                        sent = {"authorization": value}
                        self.assertEqual(Browser().get(LIVE, sent).status_code, 204)
                        self.assertEqual(Browser().get(READY, sent).status_code, status)
                find_user.assert_not_called()

    def test_other_methods_and_paths_run_no_probe(self):
        token = secrets.token_urlsafe(32)
        sent = {"authorization": f"Bearer {token}"}
        for method, path, status, looked_up in (
            ("HEAD", LIVE, 405, False),
            ("POST", READY, 405, False),
            ("GET", LIVE + "/", 307, False),
            ("GET", "/api/me", 401, True),
        ):
            with (
                self.subTest(method=method, path=path),
                mock.patch(
                    "tirocinio_smart.services.common.accounts.user_for_access_token",
                    return_value=None,
                ) as find_user,
            ):
                response = Browser().request(method, path, headers=sent)
                self.assertEqual(response.status_code, status)
                if looked_up:
                    find_user.assert_called_once_with(mock.ANY, token)
                else:
                    find_user.assert_not_called()


class DatabaseCheckTests(TestCase):
    def setUp(self):
        reset_database()
        forget_checks()
        self.addCleanup(forget_checks)

    def test_ready_with_the_database_of_the_tests(self):
        self.assertEqual(Browser().get(READY).status_code, 204)

    def test_it_asks_with_an_engine_of_its_own_and_disposes_it(self):
        own = settings.create_probe_engine()
        with (
            mock.patch.object(settings, "create_probe_engine", return_value=own) as create,
            mock.patch.object(own, "dispose", wraps=own.dispose) as dispose,
        ):
            self.assertIs(health.database_answers(), True)
        create.assert_called_once_with()
        dispose.assert_called_once_with()


class MySqlTimeoutTests(TestCase):
    """The engines of config.database, for a replaced driver or a socket of the test itself."""

    def engine(self, port, probe):
        password = secrets.token_urlsafe(8)
        engine = mysql_engine("127.0.0.1", port, "unused", "unused", password, probe=probe)
        self.addCleanup(engine.dispose)
        return engine

    def probe_of(self, port):
        patcher = mock.patch.object(
            settings, "create_probe_engine", lambda: self.engine(port, probe=True)
        )
        self.addCleanup(patcher.stop)
        patcher.start()

    def driver_timeouts(self, connect):
        return [connect.call_args.kwargs[name] for name in TIMEOUTS]

    def test_the_short_timeouts_are_of_the_check_only(self):
        self.probe_of(1)
        refused = pymysql.err.OperationalError(2003, DETAIL)
        with mock.patch("pymysql.connect", side_effect=refused) as connect:
            with self.assertLogs(health.logger) as logs:
                self.assertIs(health.database_answers(), False)
            self.assertEqual(self.driver_timeouts(connect), [2, 2, 2])
            with self.assertRaises(OperationalError):
                self.engine(1, probe=False).connect()
            self.assertEqual(self.driver_timeouts(connect), [10, 30, 30])
        self.assertNotIn("zelinda", "\n".join(logs.output))

    def test_a_server_that_never_answers_is_abandoned_and_the_socket_closed(self):
        with socket.socket() as silent:  # Accepts the connection and says nothing.
            silent.bind(("127.0.0.1", 0))
            silent.listen()
            silent.settimeout(10)
            self.probe_of(silent.getsockname()[1])
            with self.assertLogs(health.logger):
                started = time.monotonic()
                self.assertIs(health.database_answers(), False)
                self.assertLess(time.monotonic() - started, 8)  # Well under the 10 and 30.
            peer, _ = silent.accept()
            with peer:
                peer.settimeout(10)
                self.assertEqual(peer.recv(1), b"")  # Closed by the check.
