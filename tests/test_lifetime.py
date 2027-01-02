"""A sign-in with password lasts 8 hours: cookie, codes and tokens end with it."""

from datetime import timedelta
from urllib.parse import urlsplit

from api.auth import COOKIE
from tests.orm import rows
from tests.support import OAuthTestCase, frozen_at, make_user, pkce_pair
from tirocinio_smart import clock
from tirocinio_smart.models import (
    AccessToken,
    AuthorizationCode,
    LoginSession,
    RefreshToken,
)

EIGHT_HOURS = timedelta(hours=8)
SECOND = timedelta(seconds=1)


class LoginLifetimeTests(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.start = clock.now()
        with frozen_at(self.start):
            self.assertEqual(self.sign_in(self.user.email).status_code, 200)

    def at(self, after_sign_in):
        return frozen_at(self.start + after_sign_in)

    def issue(self):
        response = self.exchange(*self.code_from_session())
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def assert_needs_password(self):
        response = self.authorize(pkce_pair()[1])
        self.assertEqual(response.status_code, 302, response.content)
        self.assertEqual(urlsplit(response["Location"]).path, "/accedi")

    def test_authorize_works_just_before_and_not_after(self):
        with self.at(EIGHT_HOURS - timedelta(minutes=1)):
            self.code_from_session()
        with self.at(EIGHT_HOURS + SECOND):
            self.assert_needs_password()

    def test_using_the_application_does_not_extend_the_eight_hours(self):
        with self.at(timedelta(minutes=1)):
            tokens = self.issue()
        for hours in (2, 4, 6):
            with self.at(timedelta(hours=hours)):
                self.code_from_session()
                response = self.refresh(tokens["refresh_token"])
                self.assertEqual(response.status_code, 200, response.content)
                tokens = response.json()
        with self.at(EIGHT_HOURS + SECOND):
            self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
            self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)
            self.assert_needs_password()

    def test_no_access_token_outlives_the_sign_in(self):
        with self.at(timedelta(minutes=1)):
            first = self.issue()
        with self.at(EIGHT_HOURS - timedelta(minutes=5)):
            for tokens in (self.issue(), self.refresh(first["refresh_token"]).json()):
                self.assertGreater(tokens["expires_in"], 290)
                self.assertLessEqual(tokens["expires_in"], 300)
                self.assertEqual(self.get_me(tokens["access_token"]).status_code, 200)
            latest = max(t.expires_at for t in rows(AccessToken))
            self.assertLessEqual(latest, self.start + EIGHT_HOURS)
        with self.at(EIGHT_HOURS + SECOND):
            self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)

    def test_code_obtained_in_time_cannot_be_exchanged_late(self):
        with self.at(EIGHT_HOURS - timedelta(seconds=10)):
            code = self.code_from_session()
        with self.at(EIGHT_HOURS + SECOND):
            self.assertEqual(self.exchange(*code).status_code, 400)

    def test_a_new_password_entry_starts_a_new_window_and_replaces_the_cookie(self):
        old = self.client.cookies[COOKIE].value
        with self.at(timedelta(hours=1)):
            self.sign_in(self.user.email)
            self.assertNotEqual(self.client.cookies[COOKIE].value, old)
            self.assertEqual(rows(LoginSession).count(), 1)
            new = self.client.cookies[COOKIE].value
            self.client.cookies[COOKIE] = old
            self.assert_needs_password()
            self.client.cookies[COOKIE] = new
        with self.at(EIGHT_HOURS + SECOND):
            self.code_from_session()

    def test_an_old_sign_in_is_refused_even_if_the_row_has_not_expired(self):
        rows(LoginSession).update(authenticated_at=self.start - EIGHT_HOURS - SECOND)
        self.assert_needs_password()

    def test_forged_cookie(self):
        self.client.cookies[COOKIE] = "forged"
        self.assert_needs_password()

    def test_each_record_carries_the_end_of_its_sign_in_and_its_epoch(self):
        """Refused by what is written in it, whatever its own expiry says."""
        tokens = self.issue()
        code = self.code_from_session()
        old = self.start - EIGHT_HOURS - SECOND
        rows(AuthorizationCode).update(authenticated_at=old)
        self.assertEqual(self.exchange(*code).status_code, 400)
        rows(RefreshToken).update(authenticated_at=old)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 200)
        rows(AccessToken).update(session_epoch=self.user.session_epoch + 1)
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)

    def test_records_of_ended_sign_ins_are_purged(self):
        self.issue()
        self.code_from_session()
        with self.at(EIGHT_HOURS + SECOND):
            self.sign_in(self.user.email)
            self.code_from_session()
            self.assertEqual(rows(LoginSession).count(), 1)
            self.assertEqual(rows(AuthorizationCode).count(), 1)
            self.assertFalse(rows(RefreshToken).exists())
            self.assertFalse(rows(AccessToken).exists())

    def test_every_token_answer_says_how_long_the_sign_in_still_lasts(self):
        whole = int(EIGHT_HOURS.total_seconds())

        def check(tokens, elapsed):
            left = whole - int(elapsed.total_seconds())
            self.assertIs(type(tokens["login_expires_in"]), int)
            self.assertEqual(tokens["login_expires_in"], left)
            self.assertEqual(tokens["expires_in"], min(600, left))

        with self.at(timedelta()):
            tokens = self.issue()
            check(tokens, timedelta())
        for elapsed in (
            timedelta(minutes=5),
            timedelta(hours=2),
            timedelta(hours=4),
            timedelta(hours=7, minutes=55),
            EIGHT_HOURS - SECOND,
        ):
            with self.subTest(elapsed=elapsed), self.at(elapsed):
                response = self.refresh(tokens["refresh_token"])
                self.assertEqual(response.status_code, 200, response.content)
                tokens = response.json()
                check(tokens, elapsed)
                # A new code of the same sign-in does not start the eight hours again.
                check(self.issue(), elapsed)
        for elapsed in (EIGHT_HOURS, EIGHT_HOURS + SECOND):
            with self.subTest(elapsed=elapsed), self.at(elapsed):
                response = self.refresh(tokens["refresh_token"])
                self.assertEqual(response.status_code, 400, response.content)
                self.assertNotIn("login_expires_in", response.json())
