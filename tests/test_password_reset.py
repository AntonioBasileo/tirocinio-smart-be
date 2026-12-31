"""Password recovery by email. The test runner keeps the emails in memory: nothing is sent."""

import json
import re
from datetime import timedelta
from unittest import mock
from urllib.parse import urlsplit

from django.core import mail
from django.utils import timezone

from api.auth import COOKIE
from tests.browser import Browser, run_asgi
from tests.support import PASSWORD, OAuthTestCase, frozen_at, make_user, pkce_pair
from tirocinio.models import OneTimeToken, User
from tirocinio.services.common import accounts

EMAIL = "mario.rossi@studenti.unisa.it"
REQUEST = "/api/auth/password-reset/request"
CONFIRM = "/api/auth/password-reset/confirm"
NEW = "a brand new passphrase 42"
LINK = re.compile(r"https://app\.example\.test/reimposta-password#token=([\w%-]+)")


class ResetTestCase(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()

    def ask(self, email=EMAIL, address="127.0.0.1", **headers):
        return Browser(address).post(REQUEST, json.dumps({"email": email}), headers=headers)

    def received_token(self, email=EMAIL):
        mail.outbox.clear()
        self.assertEqual(self.ask(email).status_code, 202)
        self.assertEqual(len(mail.outbox), 1)
        return LINK.search(mail.outbox[0].body)[1]

    def confirm(self, token, password=NEW, address="127.0.0.1", **headers):
        body = json.dumps({"token": token, "password": password})
        return Browser(address).post(CONFIRM, body, headers=headers)


class RequestTests(ResetTestCase):
    def test_the_answer_never_tells_whether_the_account_exists(self):
        make_user("invited@unisa.it", status=User.Status.INVITED)
        answers = []
        for email in (EMAIL, "nobody@unisa.it", "invited@unisa.it", "not an email"):
            response = self.ask(email)
            answers.append((response.status_code, response.content, dict(response.headers)))
        self.assertEqual(answers, [answers[0]] * len(answers))
        self.assertEqual(answers[0][:2], (202, b"null"))
        self.assertEqual([m.to for m in mail.outbox], [[EMAIL]])

    def test_the_link_comes_from_the_configuration_and_goes_to_the_stored_address(self):
        response = self.ask(f"  {EMAIL.upper()} ", host="127.0.0.1:9999", origin=None)
        self.assertEqual(response.status_code, 202)
        message = mail.outbox[0]
        self.assertEqual(message.to, [EMAIL])
        self.assertIsNotNone(LINK.search(message.body), message.body)
        self.assertNotIn("9999", message.body)

    def test_only_the_hash_is_stored_and_it_lasts_one_hour(self):
        before = timezone.now()
        token = self.received_token()
        record = OneTimeToken.objects.get()
        self.assertNotIn(token, str(list(OneTimeToken.objects.values())))
        self.assertEqual(record.token_hash, accounts.checksum(token))
        lifetime = record.expires_at - before
        self.assertTrue(timedelta(minutes=59) < lifetime <= timedelta(minutes=61), lifetime)

    def test_the_email_is_sent_after_the_answer(self):
        events = []
        body = json.dumps({"email": EMAIL}).encode()

        async def recording(scope, receive, send):
            from config.asgi import app

            async def note(message):
                events.append(message["type"])
                await send(message)

            await app(scope, receive, note)

        scope = {
            "type": "http",
            "method": "POST",
            "scheme": "https",
            "path": REQUEST,
            "root_path": "",
            "query_string": b"",
            "headers": [(b"host", b"localhost"), (b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1),
        }
        with mock.patch.object(accounts, "send_mail", lambda *a, **k: events.append("mail")):
            run_asgi(recording, scope, [{"type": "http.request", "body": body}])
        self.assertEqual(events, ["http.response.start", "http.response.body", "mail"])

    def test_a_mail_failure_is_invisible_and_logs_no_address(self):
        error = OSError(f"cannot send to {EMAIL}")
        with (
            mock.patch.object(accounts, "send_mail", side_effect=error),
            self.assertLogs("tirocinio.services.common.accounts", "ERROR") as logs,
        ):
            self.assertEqual(self.ask().status_code, 202)
        self.assertNotIn("mario", "".join(logs.output))

    def test_three_emails_per_account_then_silently_nothing(self):
        for n in range(5):
            self.assertEqual(self.ask(address=f"192.0.2.{n}").status_code, 202)
        self.assertEqual(len(mail.outbox), 3)
        with frozen_at(timezone.now() + timedelta(minutes=15, seconds=1)):
            self.ask()
        self.assertEqual(len(mail.outbox), 4)

    def test_ten_requests_per_address(self):
        for n in range(10):
            self.assertEqual(self.ask(f"x{n}@unisa.it").status_code, 202)
        for email in ("x11@unisa.it", EMAIL):
            response = self.ask(email)
            self.assert_problem(response, 429, "TOO_MANY_REQUESTS")
            self.assertEqual(response["Retry-After"], "900")
        self.assertEqual(self.ask(address="192.0.2.50").status_code, 202)

    def test_limit_is_per_ipv6_network(self):
        for n in range(10):
            self.ask(f"x{n}@unisa.it", f"2001:db8:5:5::{n + 1:x}")
        self.assertEqual(self.ask(address="2001:db8:5:5::ff").status_code, 429)

    def test_body_and_origin_are_validated(self):
        for body, content_type, status, code in (
            ({}, "application/json", 422, "VALIDATION_ERROR"),
            ({"email": "a\x00"}, "application/json", 422, "VALIDATION_ERROR"),
            ({"email": EMAIL, "x": 1}, "application/json", 422, "VALIDATION_ERROR"),
            ({"email": EMAIL}, "text/plain", 415, "UNSUPPORTED_MEDIA_TYPE"),
        ):
            with self.subTest(body=body, content_type=content_type):
                response = Browser().post(REQUEST, json.dumps(body), content_type)
                self.assert_problem(response, status, code)
        self.assert_problem(self.ask(origin="https://evil.example.test"), 403, "CSRF_FAILED")
        self.assertEqual(self.ask(origin=None).status_code, 202)  # Origin is not required here.
        self.assertEqual(len(mail.outbox), 1)


class ConfirmTests(ResetTestCase):
    def assert_invalid(self, token):
        self.assert_problem(self.confirm(token), 422, "TOKEN_INVALID")

    def assert_password(self, expected):
        self.assertTrue(User.objects.get(pk=self.user.pk).check_password(expected))

    def test_new_password_signs_out_everywhere_without_signing_in(self):
        tokens = self.tokens_for(self.user)
        code = self.code_from_session()
        response = self.confirm(self.received_token())
        self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertNotIn(COOKIE, response.cookies)
        self.assert_password(NEW)
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
        self.assertEqual(self.exchange(*code).status_code, 400)
        location = self.authorize(pkce_pair()[1])["Location"]
        self.assertEqual(urlsplit(location).path, "/accedi")
        self.assertEqual(self.sign_in(EMAIL, NEW).status_code, 200)

    def test_single_use(self):
        token = self.received_token()
        self.assertEqual(self.confirm(token).status_code, 204)
        self.assert_invalid(token)

    def test_only_the_last_link_works(self):
        first = self.received_token()
        second = self.received_token()
        self.assert_invalid(first)
        self.assertEqual(self.confirm(second).status_code, 204)

    def test_expired_unknown_and_malformed_tokens(self):
        token = self.received_token()
        with frozen_at(timezone.now() + timedelta(hours=1, seconds=1)):
            self.assert_invalid(token)
        for bad in ("unknown", "non-ascìi", token + "x"):
            with self.subTest(bad=bad[:10]):
                self.assert_invalid(bad)
        self.assert_password(PASSWORD)

    def test_a_token_of_another_purpose_is_refused(self):
        token = self.received_token()
        OneTimeToken.objects.update(purpose=OneTimeToken.Purpose.INVITATION)
        self.assert_invalid(token)

    def test_deactivated_user(self):
        token = self.received_token()
        User.objects.filter(pk=self.user.pk).update(status=User.Status.INVITED)
        self.assert_invalid(token)

    def test_a_password_changed_otherwise_cancels_the_link(self):
        token = self.received_token()
        user = User.objects.get(pk=self.user.pk)
        user.set_password(PASSWORD + " changed")
        user.save()
        self.assert_invalid(token)

    def test_refused_passwords_do_not_consume_the_token(self):
        token = self.received_token()
        for password, code in (
            ("Zq9!x2", "PASSWORD_TOO_SHORT"),
            ("password123", "PASSWORD_TOO_COMMON"),
        ):
            with self.subTest(code=code):
                response = self.confirm(token, password)
                self.assert_problem(response, 422, "VALIDATION_ERROR")
                self.assertIn({"field": "password", "code": code}, response.json()["errors"])
        self.assert_problem(self.confirm(token, "Zq9!" * 33), 422, "VALIDATION_ERROR")
        self.assert_password(PASSWORD)
        self.assertEqual(self.confirm(token, "Zq9!" * 32).status_code, 204)

    def test_extra_fields_and_foreign_origin(self):
        token = self.received_token()
        body = json.dumps({"token": token, "password": NEW, "email": EMAIL})
        self.assert_problem(Browser().post(CONFIRM, body), 422, "VALIDATION_ERROR")
        response = self.confirm(token, origin="https://evil.example.test")
        self.assert_problem(response, 403, "CSRF_FAILED")
        self.assert_password(PASSWORD)

    def test_twenty_confirmations_per_address(self):
        token = self.received_token()
        for _ in range(20):
            self.assert_invalid("unknown")
        response = self.confirm(token)
        self.assert_problem(response, 429, "TOO_MANY_REQUESTS")
        self.assertEqual(response["Retry-After"], "900")
        self.assertEqual(self.confirm(token, address="192.0.2.60").status_code, 204)

    def test_who_was_locked_out_can_sign_in_with_the_new_password(self):
        for _ in range(5):
            self.sign_in(EMAIL, "wrong")
        self.assertEqual(self.sign_in(EMAIL).status_code, 429)
        self.confirm(self.received_token())
        self.assertEqual(self.sign_in(EMAIL, NEW).status_code, 200)


class LinkCancellationTests(ResetTestCase):
    """Whatever ends the sign-ins of the user also cancels a link already sent."""

    def assert_cancels(self, action):
        token = self.received_token()
        action()
        self.assert_problem(self.confirm(token), 422, "TOKEN_INVALID")
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def users(self):
        return User.objects.filter(pk=self.user.pk)

    def test_logout_with_the_cookie(self):
        self.sign_in(EMAIL)
        self.assert_cancels(lambda: self.client.sign_out())

    def test_logout_with_the_access_token(self):
        access = self.tokens_for(self.user)["access_token"]
        self.assert_cancels(lambda: Browser().sign_out(access))

    def test_password_written_with_queryset_update(self):
        self.assert_cancels(lambda: self.users().update(password="!unusable"))  # noqa: S106

    def test_deactivation_and_reactivation(self):
        def with_save():
            for status in (User.Status.INVITED, User.Status.ACTIVE):
                user = self.users().get()
                user.status = status
                user.save()

        def with_update():
            self.users().update(status=User.Status.INVITED)
            self.users().update(status=User.Status.ACTIVE)

        for how in (with_save, with_update):
            with self.subTest(how=how.__name__):
                self.assert_cancels(how)

    def test_a_link_requested_after_the_logout_works(self):
        self.sign_in(EMAIL)
        self.client.sign_out()
        self.assertEqual(self.confirm(self.received_token()).status_code, 204)

    def test_an_anonymous_logout_cancels_nothing(self):
        token = self.received_token()
        self.assertEqual(Browser().sign_out().status_code, 401)
        self.assertEqual(self.confirm(token).status_code, 204)
