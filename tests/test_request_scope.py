"""The session of a request (Depends with yield) and the transactions of the services."""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase, mock

from sqlalchemy import select

from api import presenters
from tests.browser import Browser
from tests.orm import rows
from tests.support import OAuthTestCase, db, make_user, reset_database
from tirocinio_smart import db as database
from tirocinio_smart.models import HostOrganization
from tirocinio_smart.services.common import accounts


def organization(number):
    return HostOrganization(name="Acme", vat_number=f"IT{number}")


class ConnectionTests(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()
        token = self.tokens_for(self.user)["access_token"]
        self.signed = {"authorization": f"Bearer {token}"}

    def checked_out(self):
        db()  # Ends the transaction of the test itself.
        return database.engine().pool.checkedout()

    def assert_all_given_back(self, path, headers, status):
        closed = []
        real = database.AppSession.close

        def close(session):
            closed.append(session)
            real(session)

        before = self.checked_out()
        with mock.patch.object(database.AppSession, "close", close):
            response = Browser().get(path, headers)
        self.assertEqual(response.status_code, status, response.content)
        self.assertEqual(self.checked_out(), before)
        return closed

    def test_the_session_is_closed_after_the_request_also_with_an_error(self):
        for path, headers, status in (
            ("/api/me", self.signed, 200),
            ("/api/me", {"authorization": "Bearer false"}, 401),
            ("/api/users", self.signed, 403),
            ("/api/offers/00000000-0000-0000-0000-000000000000", self.signed, 404),
        ):
            with self.subTest(path=path, status=status):
                self.assertEqual(len(self.assert_all_given_back(path, headers, status)), 1)

    def test_also_after_an_unexpected_error(self):
        with (
            mock.patch("api.presenters.user", side_effect=RuntimeError),
            self.assertLogs("api.main", "ERROR"),
        ):
            closed = self.assert_all_given_back("/api/me", self.signed, 500)
        self.assertEqual(len(closed), 1)

    def test_one_session_for_the_access_and_the_endpoint(self):
        real = accounts.user_for_access_token
        seen, opened = [], []

        def look(session, token):
            seen.append(session)
            return real(session, token)

        real_init = database.AppSession.__init__

        def init(session, *args, **kwargs):
            opened.append(session)
            real_init(session, *args, **kwargs)

        with (
            mock.patch.object(accounts, "user_for_access_token", look),
            mock.patch.object(database.AppSession, "__init__", init),
        ):
            self.assertEqual(Browser().get("/api/me", self.signed).status_code, 200)
        self.assertEqual(opened, seen)
        self.assertEqual(len(opened), 1)

    def test_requests_at_the_same_time_keep_their_own_user(self):
        other = make_user("other@ente.test")
        token = self.tokens_for(other, Browser())["access_token"]
        callers = [
            (self.user.email, self.signed),
            (other.email, {"authorization": f"Bearer {token}"}),
        ] * 8
        db()
        # Every request waits here, after its access has been checked, for the others.
        together = threading.Barrier(len(callers), timeout=20)
        real = presenters.user

        def present(*args, **kwargs):
            together.wait()
            return real(*args, **kwargs)

        with (
            mock.patch.object(presenters, "user", present),
            ThreadPoolExecutor(len(callers)) as threads,
        ):
            answers = list(threads.map(lambda c: Browser().get("/api/me", c[1]), callers))
        self.assertEqual([a.json()["email"] for a in answers], [c[0] for c in callers])


class TransactionTests(TestCase):
    def setUp(self):
        reset_database()
        self.session = database.new_session()
        self.addCleanup(self.session.close)
        self.done = []

    def count(self):
        return rows(HostOrganization).count()

    def test_committed_and_then_the_callbacks(self):
        with database.atomic(self.session):
            self.session.add(organization(1))
            database.on_commit(self.session, lambda: self.done.append(self.count()))
            self.assertEqual(self.done, [])
        self.assertEqual(self.done, [1])  # Seen by another session when it ran.

    def test_an_error_rolls_back_and_runs_no_callback(self):
        with self.assertRaises(RuntimeError), database.atomic(self.session):
            self.session.add(organization(1))
            self.session.flush()
            database.on_commit(self.session, lambda: self.done.append(True))
            raise RuntimeError
        self.assertEqual((self.count(), self.done), (0, []))
        # The session can be used again, and the callback has not stayed behind.
        with database.atomic(self.session):
            self.session.add(organization(2))
        self.assertEqual((self.count(), self.done), (1, []))

    def test_an_inner_block_belongs_to_the_outer_one(self):
        @database.transactional
        def add(session):
            session.add(organization(1))
            database.on_commit(session, lambda: self.done.append(True))

        with self.assertRaises(RuntimeError), database.atomic(self.session):
            add(self.session)
            self.assertEqual(self.done, [])
            raise RuntimeError
        self.assertEqual((self.count(), self.done), (0, []))

    def test_a_failing_callback_is_not_an_error_and_logs_its_type_only(self):
        def fail():
            raise ValueError("zelinda")

        with self.assertLogs(database.logger) as logs, database.atomic(self.session):
            self.session.add(organization(1))
            database.on_commit(self.session, fail)
        self.assertEqual(self.count(), 1)
        self.assertEqual([r.getMessage() for r in logs.records], ["After commit: ValueError"])

    def test_a_read_sees_what_another_session_wrote(self):
        writer = database.new_session()
        self.addCleanup(writer.close)
        with database.atomic(writer):
            writer.add(organization(1))
        loaded = self.session.scalar(select(HostOrganization))
        self.session.commit()
        with database.atomic(writer):
            writer.get(HostOrganization, loaded.id).name = "Other"
        self.session.scalar(select(HostOrganization))
        self.assertEqual(loaded.name, "Other")
