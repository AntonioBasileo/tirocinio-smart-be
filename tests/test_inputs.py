"""What the application now checks by itself: the Host, emails and web addresses, passwords and the
parameters of the OAuth2 requests."""

import asyncio
from unittest import TestCase, mock
from urllib.parse import urlencode

from api.auth import OriginMiddleware
from api.main import is_allowed_host
from config import settings
from tests.browser import Browser
from tests.orm import rows
from tests.support import (
    CLIENT_ID,
    FORM,
    PASSWORD,
    REDIRECT_URI,
    OAuthTestCase,
    make_user,
    pkce_pair,
)
from tirocinio_smart import oauth, passwords
from tirocinio_smart.models import AccessToken, RefreshToken
from tirocinio_smart.validators.admin import is_web_address
from tirocinio_smart.validators.common import is_email, password_errors

HOSTS = ["app.example.test", "localhost", "[::1]"]


class HostTests(TestCase):
    def allowed(self, names, debug=False):
        patches = (
            mock.patch.object(settings, "ALLOWED_HOSTS", names),
            mock.patch.object(settings, "DEBUG", debug),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_case_port_ipv6_and_trailing_dot(self):
        self.allowed(HOSTS)
        for host in (
            "app.example.test",
            "APP.Example.TEST",
            "app.example.test:8443",
            "app.example.test.",
            "app.example.test.:443",
            "localhost:8080",
            "[::1]",
            "[::1]:8080",
        ):
            with self.subTest(host=host):
                self.assertTrue(is_allowed_host(host))

    def test_empty_malformed_and_other_names(self):
        self.allowed(HOSTS)
        for host in (
            "",
            " ",
            ".",
            "::1",
            "[::2]",
            "[::1",
            "app.example.test..",
            "app.example.test:",
            "app.example.test:x",
            "app.example.test:1:2",
            "app.example.test/x",
            "app.example.test\n",
            " app.example.test",
            "evil.test@app.example.test",
            "app.example.test.evil.test",
            "evil-app.example.test",
            "sub.app.example.test",
        ):
            with self.subTest(host=host):
                self.assertFalse(is_allowed_host(host))

    def test_wildcards_count_in_development_only(self):
        for names, host in (
            (["*"], "anything.test"),
            ([".example.test"], "a.example.test"),
            ([".example.test"], "example.test"),
        ):
            with self.subTest(names=names, host=host):
                with (
                    mock.patch.object(settings, "ALLOWED_HOSTS", names),
                    mock.patch.object(settings, "DEBUG", False),
                ):
                    self.assertFalse(is_allowed_host(host))
                with (
                    mock.patch.object(settings, "ALLOWED_HOSTS", names),
                    mock.patch.object(settings, "DEBUG", True),
                ):
                    self.assertTrue(is_allowed_host(host))
        self.allowed([".example.test"], debug=True)
        self.assertFalse(is_allowed_host("evilexample.test"))

    def test_a_refused_host_gets_400_with_the_security_headers(self):
        for host in ("", "evil.example.test", "localhost:x"):
            with self.subTest(host=host):
                response = Browser().get("/health/live", {"host": host})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response["Content-Type"], "application/problem+json")
                self.assertEqual(response["X-Content-Type-Options"], "nosniff")


class WebSocketOriginTests(TestCase):
    def test_a_foreign_origin_is_closed_before_the_application(self):
        app, sent = mock.AsyncMock(), []

        async def send(message):
            sent.append(message)

        scope = {
            "type": "websocket",
            "path": "/x",
            "scheme": "wss",
            "headers": [(b"host", b"localhost"), (b"origin", b"https://evil.example.test")],
        }
        asyncio.run(OriginMiddleware(app)(scope, mock.AsyncMock(), send))
        app.assert_not_called()
        self.assertEqual([(m["type"], m["code"]) for m in sent], [("websocket.close", 1008)])


class AddressTests(TestCase):
    def test_emails(self):
        for value in ("a@b.it", "a.b+c@sub.example.test", '"quoted"@example.test', "a@[::1]"):
            with self.subTest(value=value):
                self.assertTrue(is_email(value))
        for value in (
            "",
            "a",
            "@b.it",
            "a@",
            "a@b",
            "a b@c.it",
            '"a b"@c.it',
            "a@b.it\n",
            "\na@b.it",
            "a@b.it\x00",
            "a\t@b.it",
            "a..b@c.it",
            "a@-b.it",
            "a@b-.it",
            "a@[999.1.1.1]",
            "javascript:alert(1)",
            "a" * 316 + "@b.it",
        ):
            with self.subTest(value=value[:30]):
                self.assertFalse(is_email(value))

    def test_web_addresses(self):
        for value in (
            "https://example.test",
            "HTTP://Example.TEST/path?q=1#f",
            "https://127.0.0.1:8443",
            "https://[::1]/x",
            "https://user:pw@example.test",
        ):
            with self.subTest(value=value):
                self.assertTrue(is_web_address(value))
        for value in (
            "",
            "example.test",
            "//example.test",
            "javascript:alert(1)",
            "JavaScript://example.test/%0Aalert(1)",
            "data:text/html,<script>",
            "ftp://example.test",
            "file:///etc/passwd",
            "https://",
            "https://exa mple.test",
            " https://example.test",
            "https://example.test\n",
            "https://example.test/\x00",
            "https://example.test/\t",
            "https://[::zz]",
            "https://example.test/" + "a" * 2048,
            "https://" + ".".join(["a" * 60] * 5) + ".test",
        ):
            with self.subTest(value=value[:30]):
                self.assertFalse(is_web_address(value))


class PasswordRuleTests(TestCase):
    def test_length_and_common_ones(self):
        for password, codes in (
            ("Zq9!x2a", ["password_too_short"]),
            ("password123", ["password_too_common"]),
            ("  PassWord123 ", ["password_too_common"]),
            ("Zq9!" * 32, []),
            ("Zq9!" * 32 + "a", ["password_too_long"]),
        ):
            with self.subTest(password=password[:12], length=len(password)):
                self.assertEqual(password_errors(password), codes)


class PasswordWorkTests(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()

    def hashes_made(self, email, password, status):
        with mock.patch.object(passwords, "_derive", side_effect=passwords._derive) as derive:
            response = Browser().sign_in(email, password)
        self.assertEqual(response.status_code, status, response.content)
        return derive.call_count

    def test_the_same_work_whether_the_account_exists_or_not(self):
        make_user("off@ente.test", status="DISABLED")
        for email in (self.user.email, "off@ente.test", "nobody@ente.test"):
            with self.subTest(email=email):
                self.assertEqual(self.hashes_made(email, "wrong password", 401), 1)

    def test_a_password_over_128_characters_is_refused_before_any_hash(self):
        for email in (self.user.email, "nobody@ente.test"):
            with self.subTest(email=email):
                self.assertEqual(self.hashes_made(email, "a" * 129, 422), 0)
        self.assertEqual(self.hashes_made(self.user.email, "a" * 128, 401), 1)


class ParameterTests(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()

    def post(self, path, pairs):
        return Browser().post(path, urlencode(pairs).encode(), FORM)

    def test_a_parameter_given_twice_is_refused(self):
        tokens = self.tokens_for(self.user)
        grant = [("grant_type", "refresh_token"), ("refresh_token", tokens["refresh_token"])]
        twice = [*grant, ("client_id", CLIENT_ID), ("client_id", CLIENT_ID)]
        revocation = [("token", tokens["access_token"]), ("client_id", CLIENT_ID)]
        for path, pairs in (
            ("/api/oauth/token", twice),
            ("/api/oauth/revoke_token", [*revocation, revocation[0]]),
        ):
            with self.subTest(path=path):
                response = self.post(path, pairs)
                self.assertEqual(
                    (response.status_code, response.json()), (400, {"error": "invalid_request"})
                )
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 200)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 200)

    def authorize_query(self, **overrides):
        _, challenge = pkce_pair()
        values = {
            "client_id": CLIENT_ID,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "state": "xyz",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return urlencode(values | overrides)

    def assert_not_followed(self, query):
        response = self.client.get(f"/api/oauth/authorize?{query}")
        self.assert_problem(response, 400, "AUTHORIZATION_REFUSED")
        self.assertNotIn("Location", response.headers)

    def test_authorize_refuses_a_parameter_twice_and_a_nul(self):
        self.sign_in(self.user.email)
        for extra in ("state=again", f"client_id={CLIENT_ID}", "nonce=a%00b"):
            with self.subTest(extra=extra):
                self.assert_not_followed(f"{self.authorize_query()}&{extra}")

    def test_the_redirect_uri_is_compared_character_by_character(self):
        self.sign_in(self.user.email)
        scheme, rest = REDIRECT_URI.split("://")
        for uri in (
            REDIRECT_URI + "/",
            REDIRECT_URI + "?x=1",
            REDIRECT_URI + "#x",
            REDIRECT_URI[:-1],
            REDIRECT_URI.upper(),
            f"{scheme}://user@{rest}",
        ):
            with self.subTest(uri=uri):
                self.assert_not_followed(self.authorize_query(redirect_uri=uri))
        code, verifier = self.obtain_code(self.user)
        response = self.post(
            "/api/oauth/token",
            {
                "grant_type": "authorization_code",
                "client_id": CLIENT_ID,
                "code": code,
                "redirect_uri": REDIRECT_URI + "/",
                "code_verifier": verifier,
            },
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(rows(AccessToken).exists())
        self.assertNotIn(b"access_token", response.content)


class ReuseTests(OAuthTestCase):
    """The chain revoked for a token used twice stays revoked, whatever happens afterwards."""

    def test_committed_also_if_the_request_ends_with_an_error(self):
        original = oauth.Validator.validate_refresh_token
        for number, error in enumerate((ValueError(PASSWORD), RuntimeError(PASSWORD))):
            with self.subTest(error=type(error).__name__):
                tokens = self.tokens_for(make_user(f"u{number}@ente.test"), Browser())
                new = self.refresh(tokens["refresh_token"]).json()

                def then_fail(*args, _error=error, **kwargs):
                    original(*args, **kwargs)
                    raise _error

                with (
                    mock.patch.object(oauth.Validator, "validate_refresh_token", then_fail),
                    self.assertLogs(level="WARNING"),
                ):
                    response = self.refresh(tokens["refresh_token"])
                self.assertGreaterEqual(response.status_code, 400, response.content)
                self.assertNotIn(PASSWORD.encode(), response.content)
                self.assertEqual(self.refresh(new["refresh_token"]).status_code, 400)
                self.assertEqual(self.get_me(new["access_token"]).status_code, 401)
                self.assertFalse(rows(RefreshToken).filter(revoked_at=None).exists())
