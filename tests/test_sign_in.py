"""JSON sign-in (Origin, bodies, cookie) and the limits on attempts."""

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from api import routes
from api.auth import COOKIE
from tests.browser import Browser
from tests.orm import rows
from tests.support import (
    FORM,
    PASSWORD,
    OAuthTestCase,
    frozen_at,
    make_host_organization,
    make_user,
)
from tirocinio_smart import clock
from tirocinio_smart.models import LoginThrottle, User

EMAIL = "mario.rossi@studenti.ente.test"
LOGIN = "/api/auth/login"
CREDENTIALS = {"email": EMAIL, "password": PASSWORD}


def fullwidth(text):
    """A spelling that NFKC turns back into `text`."""
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in text)


def without_waiting():
    """Replace the delay of the sign-in: the mock records the seconds asked."""
    sleep = mock.AsyncMock()
    return mock.patch.object(routes.common, "asyncio", SimpleNamespace(sleep=sleep)), sleep


class SignInTests(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()

    def post(self, body, content_type="application/json", **headers):
        data = body if isinstance(body, str | bytes) else json.dumps(body)
        return self.client.post(LOGIN, data, content_type, headers)

    def assert_errors(self, body, *expected):
        response = self.post(body)
        self.assert_problem(response, 422, "VALIDATION_ERROR")
        errors = {(e["field"], e["code"]) for e in response.json()["errors"]}
        self.assertEqual(errors, set(expected), body)

    def test_success_returns_the_user_and_the_sign_in_cookie(self):
        response = self.sign_in(EMAIL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "id": str(self.user.id),
                "email": EMAIL,
                "firstName": "Mario",
                "lastName": "Rossi",
                "role": "TRAINEE",
                "hostOrganizationId": None,
            },
        )
        self.assertEqual(COOKIE, "__Host-tirocinio_login")
        self.assertEqual(list(response.cookies), [COOKIE])
        cookie = response.cookies[COOKIE]
        self.assertTrue(cookie["httponly"])
        self.assertTrue(cookie["secure"])
        self.assertEqual(cookie["samesite"].lower(), "strict")
        self.assertEqual((cookie["path"], cookie["domain"]), ("/", ""))
        self.assertEqual(int(cookie["max-age"]), 8 * 60 * 60)
        self.assertIsNotNone(rows(User).get().last_login)

    def test_host_organization_user_gets_the_host_organization_id(self):
        host_organization = make_host_organization()
        user = host_organization.host_tutor
        self.assertEqual(
            self.sign_in(user.email).json()["hostOrganizationId"], str(host_organization.id)
        )

    def test_wrong_credentials_and_inactive_users_get_the_same_answer(self):
        make_user("off@ente.test", status=User.Status.DISABLED)
        answers = set()
        for email, password in (
            (EMAIL, "wrong"),
            ("off@ente.test", PASSWORD),
            ("nobody@ente.test", PASSWORD),
            ("not an email", PASSWORD),
        ):
            with self.subTest(email=email):
                response = self.sign_in(email, password)
                self.assert_problem(response, 401, "INVALID_CREDENTIALS")
                self.assertNotIn(COOKIE, self.client.cookies)
                answers.add(response.content)
        self.assertEqual(len(answers), 1)

    def test_origin_is_required_and_checked(self):
        for name, origin in (
            ("missing", None),
            ("null", "null"),
            ("foreign", "https://evil.example.test"),
            ("other scheme", "http://localhost"),
            ("other port", "https://localhost:4200"),
        ):
            for path in (LOGIN, "/api/auth/logout"):
                with self.subTest(name, path=path):
                    response = self.post_to(path, origin)
                    self.assert_problem(response, 403, "CSRF_FAILED")
                    self.assertNotIn(COOKIE, self.client.cookies)

    def post_to(self, path, origin, **headers):
        return self.client.post(path, json.dumps(CREDENTIALS), headers={"origin": origin} | headers)

    def test_the_development_proxy_keeps_host_and_origin_together(self):
        response = self.post_to(LOGIN, "https://localhost:4200", host="localhost:4200")
        self.assertEqual(response.status_code, 200, response.content)

    def test_no_csrf_token_endpoint_or_cookie(self):
        self.assertEqual(self.client.get("/api/auth/csrf").status_code, 404)
        self.assertNotIn("XSRF-TOKEN", self.sign_in(EMAIL).cookies)

    def test_only_json_is_accepted(self):
        for content_type in (FORM, "text/plain", "multipart/form-data; boundary=x", ""):
            with self.subTest(content_type=content_type):
                response = self.post(CREDENTIALS, content_type)
                self.assert_problem(response, 415, "UNSUPPORTED_MEDIA_TYPE")
                self.assertNotIn(COOKIE, self.client.cookies)

    def test_validation_error_codes(self):
        self.assert_errors({}, ("email", "MISSING"), ("password", "MISSING"))
        self.assert_errors({"email": "  ", "password": PASSWORD}, ("email", "MISSING"))
        self.assert_errors({"email": 1, "password": PASSWORD}, ("email", "STRING_TYPE"))
        self.assert_errors(CREDENTIALS | {"role": "ADMIN"}, ("role", "EXTRA_FORBIDDEN"))
        self.assert_errors({"email": "a\x00@x.it", "password": "a"}, ("email", "VALUE_ERROR"))
        self.assert_errors('{"email": "\\ud800", "password": "a"}', ("email", "VALUE_ERROR"))
        self.assert_errors("{x", ("", "JSON_INVALID"))
        self.assert_errors("[]", ("", "MODEL_ATTRIBUTES_TYPE"))

    def test_the_documented_code_of_a_text_too_long(self):
        """STRING_TOO_LONG, which the front end tells apart from the other errors."""
        for field, body in (
            ("email", {"email": "a" * 255, "password": PASSWORD}),
            ("password", {"email": EMAIL, "password": "a" * 129}),
        ):
            with self.subTest(field=field):
                self.assert_errors(body, (field, "STRING_TOO_LONG"))

    def test_other_unreadable_bodies(self):
        self.assert_problem(self.post(b"\xff\xfe\xfd"), 400, "BAD_REQUEST")
        for body in ("", "[" * 30000):
            with self.subTest(body=body[:10]):
                response = self.post(body)
                self.assertIn(response.status_code, (400, 422), response.content)
                self.assertEqual(response["Content-Type"], "application/problem+json")

    def test_validation_errors_never_echo_the_values(self):
        response = self.post({"email": EMAIL, "password": "s3cr3t" * 30})
        self.assertNotIn(b"s3cr3t", response.content)


class ThrottleTests(OAuthTestCase):
    """5 attempts per network and account and 50 per network every 15 minutes; an account tried
    more than 10 times from anywhere is slowed down, never blocked."""

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.start = clock.now()
        patcher, self.sleep = without_waiting()
        patcher.start()
        self.addCleanup(patcher.stop)

    def fail(self, email=EMAIL, times=1, address="127.0.0.1", status=401):
        for _ in range(times):
            response = self.sign_in(email, "wrong", Browser(address))
            self.assertEqual(response.status_code, status, response.content)
        return response

    def assert_locked(self, email=EMAIL, address="127.0.0.1"):
        response = self.sign_in(email, browser=Browser(address))  # With the right password.
        self.assert_problem(response, 429, "TOO_MANY_REQUESTS")
        self.assertEqual(response["Retry-After"], "900")

    def assert_open(self, address, email=EMAIL):
        self.assertEqual(self.sign_in(email, browser=Browser(address)).status_code, 200)

    def delay_of_next(self, email=EMAIL, address="198.51.100.200"):
        self.sleep.reset_mock()
        self.sign_in(email, "wrong", Browser(address))
        return self.sleep.await_args.args[0] if self.sleep.await_args else 0

    def test_locked_after_five_failures(self):
        self.fail(times=5)
        self.assert_locked()

    def test_every_spelling_of_the_email_shares_the_counter(self):
        self.fail(times=5)
        for variant in (
            EMAIL.upper(),
            f"  {EMAIL}  ",
            f"\t{EMAIL}\n",
            f"\u3000{EMAIL}\u00a0",
            fullwidth(EMAIL),
            fullwidth(EMAIL.upper()),
            EMAIL.replace("@", "\uff20"),
            EMAIL.replace("s", "\u017f"),  # Long s.
        ):
            with self.subTest(variant=ascii(variant)):
                self.assert_locked(variant)

    def test_unknown_accounts_are_limited_like_real_ones(self):
        self.fail("nobody@ente.test", times=5)
        self.fail("  NOBODY@ente.test", status=429)

    def test_other_accounts_and_addresses_are_not_locked(self):
        other = make_user("other@ente.test")
        self.fail(times=5)
        self.assert_open("127.0.0.1", other.email)
        self.assert_open("192.0.2.10")

    def test_success_resets_the_counter_of_the_account_on_that_address(self):
        self.fail(times=4)
        self.assert_open("127.0.0.1")
        self.fail(times=5)
        self.assert_locked()

    def test_address_limit_over_all_accounts(self):
        for n in range(50):
            self.fail(f"invented{n}@ente.test")
        self.fail("invented50@ente.test", status=429)
        self.assert_locked()
        self.assert_open("192.0.2.10")

    def test_successful_sign_ins_consume_nothing(self):
        for n in range(49):
            self.fail(f"invented{n}@ente.test")
        for _ in range(12):
            self.assert_open("127.0.0.1")
        self.assertEqual(self.delay_of_next(), 0)  # Nor do they slow the account down.
        self.fail("one-more@ente.test")
        self.assert_locked()

    def test_a_flood_of_invented_emails_does_not_evict_a_counter(self):
        self.fail(times=5)
        flood = Browser()
        statuses = [
            self.sign_in(f"invented{n}@ente.test", "wrong", flood).status_code for n in range(300)
        ]
        self.assertEqual((statuses.count(401), statuses.count(429)), (45, 255))
        self.assert_locked()
        for n in range(100):
            self.sign_in(f"again{n}@ente.test", "wrong", Browser("192.0.2.10"))
        self.assert_locked()

    def test_an_ipv6_network_counts_as_one_address(self):
        for n in range(5):
            self.fail(address=f"2001:db8:1:2::{n + 1}")
        self.assert_locked(address="2001:db8:1:2:ffff:ffff:ffff:ffff")
        self.assert_open("2001:db8:1:3::1")

    def test_the_address_limit_is_per_ipv6_network_too(self):
        for n in range(50):
            self.fail(f"invented{n}@ente.test", address=f"2001:db8:9:9::{n + 1:x}")
        self.assert_locked(address="2001:db8:9:9::abcd")

    def test_ipv4_mapped_addresses_count_as_ipv4_and_not_as_one_network(self):
        self.fail(times=5, address="::ffff:192.0.2.20")
        self.assert_locked(address="192.0.2.20")
        self.assert_open("::ffff:192.0.2.21")

    def test_neighbouring_ipv4_addresses_are_distinct(self):
        self.fail(times=5, address="192.0.2.30")
        self.assert_open("192.0.2.31")

    def test_distributed_attempts_slow_the_account_but_never_block_it(self):
        for n in range(10):
            self.assertEqual(self.delay_of_next(address=f"198.51.100.{n}"), 0)
        delays = [self.delay_of_next(address=f"203.0.113.{n}") for n in range(14)]
        self.assertEqual(delays[-1], 5.0)
        self.assertEqual(delays, sorted(delays))
        self.assertEqual(delays[1:4], [0.5, 1.0, 1.5])
        self.sleep.reset_mock()
        self.assert_open("192.0.2.40")
        self.sleep.assert_awaited_once_with(5.0)

    def test_the_delay_does_not_tell_whether_the_account_exists(self):
        for n in range(12):
            self.fail("nobody@ente.test", address=f"198.51.100.{n}")
        self.assertEqual(self.delay_of_next("NOBODY@ente.test"), 1.0)
        self.assertEqual(self.delay_of_next(), 0)

    def test_the_window_is_fixed_and_then_expires(self):
        with frozen_at(self.start):
            for n in range(12):
                self.fail(address=f"198.51.100.{n}")
            self.fail(times=5)
        for minutes in (1, 14):  # Blocked attempts do not push the end forward.
            with frozen_at(self.start + timedelta(minutes=minutes)):
                self.assert_locked()
        with frozen_at(self.start + timedelta(minutes=15, seconds=1)):
            self.assertEqual(self.delay_of_next(), 0)
            self.assert_open("127.0.0.1")

    def test_counters_hold_no_personal_data(self):
        self.fail()
        stored = str(list(rows(LoginThrottle).values()))
        self.assertNotIn("mario", stored)
        self.assertNotIn(str(self.user.pk), stored)
        self.assertNotIn("127.0.0.1", stored)
