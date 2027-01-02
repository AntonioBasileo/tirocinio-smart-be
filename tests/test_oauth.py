"""The OAuth2 server, sign-out from every device, automatic sign-outs and their races."""

from contextlib import contextmanager
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit

from oauthlib.oauth2.rfc6749.endpoints import (
    AuthorizationEndpoint,
    RevocationEndpoint,
    TokenEndpoint,
)
from sqlalchemy import event, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import load_only

from api.auth import COOKIE
from tests.browser import Browser
from tests.orm import failing_insert, listening, rows
from tests.support import (
    CLIENT_ID,
    FORM,
    PASSWORD,
    REDIRECT_URI,
    OAuthTestCase,
    db,
    make_user,
    pkce_pair,
    save,
)
from tirocinio_smart import clock, oauth
from tirocinio_smart.db import AppSession, engine, new_session
from tirocinio_smart.models import (
    AccessToken,
    AuthorizationCode,
    LoginSession,
    OAuthClient,
    RefreshToken,
    Role,
    User,
)
from tirocinio_smart.services.common.accounts import sign_out_everywhere

ISSUER = "https://app.example.test"
TOKEN = "/api/oauth/token"  # noqa: S105
REVOKE = "/api/oauth/revoke_token"


def query_of(response):
    return parse_qs(urlsplit(response.headers.get("Location", "")).query)


class AuthorizationCodeFlowTests(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()

    def assert_no_token(self, response):
        self.assertIn(response.status_code, (400, 401), response.content)
        self.assertNotIn(b"access_token", response.content)
        self.assertFalse(rows(AccessToken).exists())

    def test_without_the_cookie_it_goes_through_the_angular_sign_in_and_back(self):
        verifier, challenge = pkce_pair()
        to_login = self.authorize(challenge)
        self.assertEqual(to_login.status_code, 302)
        self.assertEqual(urlsplit(to_login["Location"]).path, "/accedi")
        next_url = query_of(to_login)["next"][0]
        self.assertTrue(next_url.startswith("/api/oauth/authorize?"), next_url)

        self.assertEqual(self.sign_in(self.user.email).status_code, 200)
        callback = self.client.get(next_url)
        self.assertTrue(callback["Location"].startswith(REDIRECT_URI + "?"))
        query = query_of(callback)
        self.assertEqual((query["state"], query["iss"]), (["xyz"], [ISSUER]))

        tokens = self.exchange(query["code"][0], verifier)
        self.assertEqual(tokens.status_code, 200, tokens.content)
        self.assertIn("no-store", tokens["Cache-Control"])
        body = tokens.json()
        self.assertEqual(
            set(body),
            {
                "access_token",
                "token_type",
                "expires_in",
                "refresh_token",
                "scope",
                "login_expires_in",
            },
        )
        self.assertEqual(
            (body["token_type"], body["expires_in"], body["scope"]), ("Bearer", 600, "api")
        )
        self.assertEqual(self.get_me(body["access_token"]).json()["id"], str(self.user.id))

    def test_issuer_does_not_come_from_the_host_header(self):
        self.sign_in(self.user.email)
        _, challenge = pkce_pair()
        response = self.client.get(
            "/api/oauth/authorize?"
            + urlencode(
                {
                    "client_id": CLIENT_ID,
                    "response_type": "code",
                    "redirect_uri": REDIRECT_URI,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                }
            ),
            {"host": "127.0.0.1:9999"},
        )
        self.assertEqual(query_of(response)["iss"], [ISSUER])

    def test_codes_and_tokens_are_not_stored_in_clear(self):
        code, verifier = self.obtain_code(self.user)
        self.assertNotIn(code, str(list(rows(AuthorizationCode).values())))
        tokens = self.exchange(code, verifier).json()
        stored = str(list(rows(AccessToken).values()))
        stored += str(list(rows(RefreshToken).values()))
        self.assertNotIn(tokens["access_token"], stored)
        self.assertNotIn(tokens["refresh_token"], stored)
        cookie = self.client.cookies[COOKIE].value
        self.assertNotIn(cookie, str(list(rows(LoginSession).values())))

    def test_code_is_single_use_and_lasts_60_seconds(self):
        code, verifier = self.obtain_code(self.user)
        self.assertEqual(self.exchange(code, verifier).status_code, 200)
        self.assertEqual(self.exchange(code, verifier).json(), {"error": "invalid_grant"})
        late = self.code_from_session()
        with mock.patch.object(clock, "now", return_value=clock.now() + timedelta(seconds=61)):
            self.assertEqual(self.exchange(*late).status_code, 400)

    def test_missing_or_wrong_verifier(self):
        for name, verifier in (("missing", None), ("wrong", pkce_pair()[0])):
            with self.subTest(name):
                code, _ = self.obtain_code(self.user)
                self.assert_no_token(self.exchange(code, verifier))

    def test_s256_pkce_is_required(self):
        self.sign_in(self.user.email)
        verifier, challenge = pkce_pair()
        for name, value, method in (
            ("no challenge", None, None),
            ("plain", verifier, "plain"),
            ("method omitted", challenge, None),
        ):
            with self.subTest(name):
                response = self.authorize(value, code_challenge_method=method)
                self.assertNotIn("code", query_of(response))
                if response.status_code == 302:
                    self.assertIn("error", query_of(response))
                else:
                    self.assertEqual(response.status_code, 400)

    def test_unknown_client_or_redirect_is_never_followed(self):
        self.sign_in(self.user.email)
        _, challenge = pkce_pair()
        for overrides in (
            {"redirect_uri": "https://evil.example.test/cb"},
            {"redirect_uri": REDIRECT_URI + "/extra"},
            {"client_id": "someone-else"},
            {"client_id": None},
            {"response_mode": "form_post"},
            {"state": "\x00"},
        ):
            with self.subTest(overrides=overrides):
                response = self.authorize(challenge, **overrides)
                self.assert_problem(response, 400, "AUTHORIZATION_REFUSED")
                self.assertNotIn("Location", response.headers)

    def test_refused_request_opened_as_a_page_goes_to_a_fixed_front_end_address(self):
        self.sign_in(self.user.email)
        query = urlencode({"client_id": CLIENT_ID, "redirect_uri": "https://evil.example.test/"})
        response = self.client.get(f"/api/oauth/authorize?{query}", {"sec-fetch-mode": "navigate"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/accedi?error=AUTHORIZATION_REFUSED")

    def test_other_errors_return_to_the_client_with_state_and_issuer(self):
        self.sign_in(self.user.email)
        _, challenge = pkce_pair()
        for overrides in ({"scope": "admin"}, {"response_type": "token"}):
            with self.subTest(overrides=overrides):
                response = self.authorize(challenge, **overrides)
                self.assertEqual(response.status_code, 302, response.content)
                self.assertTrue(response["Location"].startswith(REDIRECT_URI + "?"))
                query = query_of(response)
                self.assertIn("error", query)
                self.assertEqual((query["state"], query["iss"]), (["xyz"], [ISSUER]))
                self.assertNotIn("access_token", response["Location"])

    def test_prompt_is_ignored(self):
        _, challenge = pkce_pair()
        for prompt in ("none", "login", "create"):
            with self.subTest(prompt=prompt, signed_in=False):
                response = self.authorize(challenge, prompt=prompt)
                self.assertEqual(urlsplit(response["Location"]).path, "/accedi")
        self.sign_in(self.user.email)
        for prompt in ("none", "login", "create"):
            with self.subTest(prompt=prompt, signed_in=True):
                self.assertIn("code", query_of(self.authorize(challenge, prompt=prompt)))

    def test_resource_is_ignored_by_authorize(self):
        """`resource` (RFC 8707) is not supported: it changes nothing."""
        self.sign_in(self.user.email)
        for resource in ("https://other.example.test", "x", ""):
            with self.subTest(resource=resource):
                response = self.authorize(pkce_pair()[1], resource=resource)
                self.assertEqual(response.status_code, 302, response.content)
                self.assertIn("code", query_of(response))

    def test_resource_is_ignored_by_the_token_endpoint(self):
        """The token obtained with it works like any other."""
        for resource in ("https://other.example.test", "x"):
            with self.subTest(resource=resource):
                code, verifier = self.obtain_code(self.user)
                response = self.token(
                    grant_type="authorization_code",
                    client_id=CLIENT_ID,
                    code=code,
                    redirect_uri=REDIRECT_URI,
                    code_verifier=verifier,
                    resource=resource,
                )
                self.assertEqual(response.status_code, 200, response.content)
                access = response.json()["access_token"]
                self.assertEqual(self.get_me(access).status_code, 200)

    def test_only_code_and_refresh_grants(self):
        for grant in (
            "password",
            "client_credentials",
            "implicit",
            "urn:ietf:params:oauth:grant-type:device_code",
            "urn:ietf:params:oauth:grant-type:token-exchange",
        ):
            with self.subTest(grant=grant):
                response = self.token(
                    grant_type=grant,
                    client_id=CLIENT_ID,
                    username=self.user.email,
                    password=PASSWORD,
                    device_code="x",
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"error": "unsupported_grant_type"})


class OAuthFormatTests(OAuthTestCase):
    def test_malformed_requests_get_oauth_errors_not_500(self):
        cases = (
            (TOKEN, b"", FORM),
            (TOKEN, b"{}", "application/json"),
            (TOKEN, b"grant_type=%ff%fe&client_id=%ff", FORM),
            (TOKEN, b"\xff\xfe", FORM),
            (TOKEN, b"grant_type=refresh_token&client_id=x&refresh_token=a%00b", FORM),
            (TOKEN, b"grant_type=refresh_token&client_id=tirocinio-smart-fe", FORM),
            (TOKEN, b"grant_type=authorization_code&client_id=tirocinio-smart-fe", FORM),
            (TOKEN, "&".join(f"a{n}=1" for n in range(2000)).encode(), FORM),
            (REVOKE, b"", FORM),
            (REVOKE, b"token=a%00b&client_id=tirocinio-smart-fe", FORM),
            (REVOKE, "&".join(f"a{n}=1" for n in range(2000)).encode(), FORM),
            (REVOKE, b"token=x", FORM),
        )
        allowed = {
            "invalid_request",
            "invalid_grant",
            "invalid_client",
            "unsupported_grant_type",
            "unsupported_token_type",
        }
        for path, body, content_type in cases:
            with self.subTest(path=path, body=body[:50]):
                response = Browser().post(path, body, content_type)
                self.assertIn(response.status_code, (400, 401), response.content)
                self.assertIn(response.json()["error"], allowed)

    def test_garbage_authorization_header(self):
        for value in ("Basic", "Basic !!!", "Basic /w==", "Bearer x", "\xff"):
            with self.subTest(value=value):
                response = Browser().post(
                    TOKEN, b"grant_type=refresh_token", FORM, {"authorization": value}
                )
                self.assertIn(response.status_code, (400, 401), response.content)

    def test_authorize_with_too_many_parameters(self):
        user = make_user()
        self.sign_in(user.email)
        query = "&".join(f"a{n}=1" for n in range(2000))
        response = self.client.get(f"/api/oauth/authorize?{query}")
        self.assert_problem(response, 400, "AUTHORIZATION_REFUSED")

    def test_revocation_answers_200_with_an_empty_body(self):
        response = self.revoke("unknown")
        self.assertEqual((response.status_code, response.content), (200, b""))


class QueryStringTests(OAuthTestCase):
    """Badly encoded queries, and `resource` wherever it can be written."""

    BAD = ("%zz", "a=%zz", "%", "a=%a", "%zz=1")

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def test_badly_encoded_query_on_authorize(self):
        self.sign_in(self.user.email)
        for query in self.BAD:
            with self.subTest(query=query):
                response = self.client.get(f"/api/oauth/authorize?{query}")
                self.assert_problem(response, 400, "AUTHORIZATION_REFUSED")
                page = self.client.get(
                    f"/api/oauth/authorize?{query}", {"sec-fetch-mode": "navigate"}
                )
                self.assertEqual(page["Location"], "/accedi?error=AUTHORIZATION_REFUSED")

    def test_badly_encoded_query_on_token_and_revocation(self):
        for path in (TOKEN, REVOKE):
            for query in self.BAD:
                with self.subTest(path=path, query=query):
                    response = Browser().post(
                        f"{path}?{query}",
                        b"grant_type=refresh_token&client_id=tirocinio-smart-fe&token=x",
                        FORM,
                    )
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertEqual(response.json()["error"], "invalid_request")

    def test_resource_is_ignored_on_refresh_and_revocation(self):
        tokens = self.tokens_for(self.user)
        refreshed = self.token(
            grant_type="refresh_token",
            client_id=CLIENT_ID,
            refresh_token=tokens["refresh_token"],
            resource="x",
        )
        self.assertEqual(refreshed.status_code, 200, refreshed.content)
        access = refreshed.json()["access_token"]
        body = urlencode({"token": access, "client_id": CLIENT_ID, "resource": "x"}).encode()
        response = Browser().post(f"{REVOKE}?resource=y", body, FORM)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.get_me(access).status_code, 401)

    def test_resource_with_an_encoded_name_or_repeated(self):
        self.sign_in(self.user.email)
        verifier, challenge = pkce_pair()
        query = urlencode(
            {
                "client_id": CLIENT_ID,
                "response_type": "code",
                "redirect_uri": REDIRECT_URI,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        response = self.client.get(f"/api/oauth/authorize?res%6Furce=x&{query}&resource=y")
        code = query_of(response)["code"][0]
        self.assertEqual(self.exchange(code, verifier).status_code, 200)


class TokenLifecycleTests(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.tokens = self.tokens_for(self.user)

    def test_refresh_rotates_both_tokens(self):
        new = self.refresh(self.tokens["refresh_token"]).json()
        self.assertNotEqual(new["refresh_token"], self.tokens["refresh_token"])
        self.assertNotEqual(new["access_token"], self.tokens["access_token"])
        self.assertEqual(self.get_me(new["access_token"]).status_code, 200)

    def test_reuse_revokes_the_chain_but_not_the_sign_in(self):
        new = self.refresh(self.tokens["refresh_token"]).json()
        reuse = self.refresh(self.tokens["refresh_token"])
        self.assertEqual((reuse.status_code, reuse.json()["error"]), (400, "invalid_grant"))
        self.assertEqual(self.refresh(new["refresh_token"]).status_code, 400)
        self.assertEqual(self.get_me(new["access_token"]).status_code, 401)
        self.code_from_session()  # The front end can try authorize once.

    def test_revoking_is_not_a_sign_out(self):
        other = self.tokens_for(self.user, Browser())
        self.assertEqual(self.revoke(self.tokens["refresh_token"]).status_code, 200)
        self.assertEqual(self.refresh(self.tokens["refresh_token"]).status_code, 400)
        self.assertEqual(self.get_me(self.tokens["access_token"]).status_code, 401)
        self.assertEqual(self.get_me(other["access_token"]).status_code, 200)

    def test_revoking_the_access_token(self):
        self.assertEqual(self.revoke(self.tokens["access_token"]).status_code, 200)
        self.assertEqual(self.get_me(self.tokens["access_token"]).status_code, 401)

    def test_expired_scope_and_client_are_checked(self):
        save(OAuthClient(client_id="other", name="Other", redirect_uris=REDIRECT_URI))
        original = rows(AccessToken).get()
        restore = {name: getattr(original, name) for name in ("expires_at", "scope", "client_id")}
        for change in (
            {"expires_at": clock.now() - timedelta(seconds=1)},
            {"scope": "other"},
            {"client_id": "other"},
        ):
            with self.subTest(change=list(change)):
                rows(AccessToken).update(**change)
                self.assertEqual(self.get_me(self.tokens["access_token"]).status_code, 401)
                rows(AccessToken).update(**restore)
                self.assertEqual(self.get_me(self.tokens["access_token"]).status_code, 200)


class Devices(OAuthTestCase):
    """Two signed-in browsers of the same user, plus another user."""

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.phone = Browser(address="192.0.2.1")
        self.laptop_tokens = self.tokens_for(self.user)
        self.phone_tokens = self.tokens_for(self.user, self.phone)
        self.pending_code = self.code_from_session(self.phone)

        self.other = make_user("other@ente.test", Role.PROMOTER_TUTOR)
        self.other_browser = Browser(address="192.0.2.2")
        self.other_tokens = self.tokens_for(self.other, self.other_browser)

    def assert_redirected_to_sign_in(self, browser):
        response = self.authorize(pkce_pair()[1], browser=browser)
        self.assertEqual(response.status_code, 302, response.content)
        self.assertEqual(urlsplit(response["Location"]).path, "/accedi")

    def assert_tokens_dead(self):
        for tokens in (self.laptop_tokens, self.phone_tokens):
            self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)
            self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
        self.assertEqual(self.exchange(*self.pending_code).status_code, 400)

    def assert_signed_out_everywhere(self):
        self.assert_tokens_dead()
        self.assert_redirected_to_sign_in(self.client)
        self.assert_redirected_to_sign_in(self.phone)
        # Nobody else is touched.
        self.assertEqual(self.get_me(self.other_tokens["access_token"]).status_code, 200)
        self.assertEqual(self.refresh(self.other_tokens["refresh_token"]).status_code, 200)
        self.code_from_session(self.other_browser)


class SignOutTests(Devices):
    def test_with_cookie_and_access_token(self):
        response = self.client.sign_out(self.laptop_tokens["access_token"])
        self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertNotIn(COOKIE, self.client.cookies)
        self.assert_signed_out_everywhere()

    def test_with_the_cookie_only(self):
        self.assertEqual(self.client.sign_out().status_code, 204)
        self.assert_signed_out_everywhere()

    def test_with_the_access_token_only(self):
        response = Browser().sign_out(self.laptop_tokens["access_token"])
        self.assertEqual(response.status_code, 204)
        self.assert_signed_out_everywhere()

    def test_signing_in_again_works(self):
        self.client.sign_out()
        tokens = self.tokens_for(self.user)
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 200)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 200)
        self.assert_redirected_to_sign_in(self.phone)

    def test_without_valid_credentials_it_does_not_pretend_to_succeed(self):
        for name, token in (("nothing", None), ("garbage", "not-a-token")):
            with self.subTest(name):
                self.assert_problem(Browser().sign_out(token), 401, "UNAUTHENTICATED")
        rows(AccessToken).update(expires_at=clock.now() - timedelta(seconds=1))
        self.assert_problem(
            Browser().sign_out(self.laptop_tokens["access_token"]), 401, "UNAUTHENTICATED"
        )
        self.assertEqual(self.refresh(self.laptop_tokens["refresh_token"]).status_code, 200)


class AutomaticSignOutTests(Devices):
    """A deactivation or a new password, however it is written."""

    def reactivate(self):
        rows(User).filter(pk=self.user.pk).update(status=User.Status.ACTIVE)

    def deactivate_with_save(self, *options):
        user = db().get(User, self.user.pk, options=options, populate_existing=True)
        user.status = User.Status.DISABLED
        db().commit()
        self.assert_tokens_dead()
        self.reactivate()
        self.assert_signed_out_everywhere()

    def test_deactivation_with_save(self):
        self.deactivate_with_save()

    def test_deactivation_with_save_of_some_fields(self):
        db().expunge_all()
        self.deactivate_with_save(load_only(User.status))

    def test_deactivation_with_queryset_update(self):
        rows(User).filter(pk=self.user.pk).update(status=User.Status.DISABLED)
        self.assert_tokens_dead()
        self.reactivate()
        self.assert_signed_out_everywhere()

    def test_deactivation_with_bulk_update(self):
        db().execute(update(User), [{"id": self.user.pk, "status": User.Status.DISABLED}])
        db().commit()
        self.assert_tokens_dead()
        self.reactivate()
        self.assert_signed_out_everywhere()

    def test_new_password_with_save(self):
        user = rows(User).get(pk=self.user.pk)
        user.set_password("another long password " + PASSWORD)
        save(user)
        self.assert_signed_out_everywhere()

    def test_new_password_with_queryset_update(self):
        rows(User).filter(pk=self.user.pk).update(password="!unusable")  # noqa: S106
        self.assert_signed_out_everywhere()

    def test_an_instance_read_before_a_sign_out_does_not_revive_it(self):
        session = new_session()
        self.addCleanup(session.close)
        stale = session.get(User, self.user.pk)
        session.commit()
        self.client.sign_out()
        stale.first_name = "Marione"
        session.commit()
        self.assert_signed_out_everywhere()

    def test_other_changes_keep_the_sign_ins(self):
        user = rows(User).get(pk=self.user.pk)
        user.first_name = "Marione"
        save(user)
        rows(User).filter(pk=self.user.pk).update(last_name="Bianchi")
        self.assertEqual(self.get_me(self.laptop_tokens["access_token"]).status_code, 200)
        self.assertEqual(self.refresh(self.phone_tokens["refresh_token"]).status_code, 200)


class RaceTests(OAuthTestCase):
    """A sign-out landing between a validation and the write that follows it."""

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def sign_out_after(self, method):
        original = getattr(oauth.Validator, method)

        def validate_then_sign_out(validator, *args, **kwargs):
            valid = original(validator, *args, **kwargs)
            self.assertTrue(valid)
            # On the session of the request: SQLite has one writer.
            session = validator.session
            sign_out_everywhere(session, session.get(User, self.user.pk))
            return valid

        return mock.patch.object(
            oauth.Validator, method, autospec=True, side_effect=validate_then_sign_out
        )

    def assert_refused(self, response):
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["error"], "invalid_grant")

    def test_sign_out_before_the_tokens_of_a_code_are_saved(self):
        code = self.obtain_code(self.user)
        with self.sign_out_after("confirm_redirect_uri"):
            self.assert_refused(self.exchange(*code))

    def test_sign_out_right_after_the_code_is_validated(self):
        code = self.obtain_code(self.user)
        with self.sign_out_after("validate_code"):
            response = self.exchange(*code)
        self.assertNotIn(b"access_token", response.content)
        self.assert_refused(response)

    def test_sign_out_during_a_refresh(self):
        tokens = self.tokens_for(self.user)
        with self.sign_out_after("validate_refresh_token"):
            self.assert_refused(self.refresh(tokens["refresh_token"]))

    def test_sign_out_while_authorize_is_issuing_a_code(self):
        self.sign_in(self.user.email)
        original = oauth.authorization_redirect

        def sign_out_then_issue(session, request, login):
            sign_out_everywhere(session, session.get(User, self.user.pk))
            return original(session, request, login)

        with mock.patch.object(oauth, "authorization_redirect", sign_out_then_issue):
            code = self.code_from_session()
        self.assert_refused(self.exchange(*code))


class PurgeTests(OAuthTestCase):
    """The ended codes and tokens are purged apart, before a new code is saved."""

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.assertEqual(self.sign_in(self.user.email).status_code, 200)

    def test_committed_before_the_code_is_inserted(self):
        order = []

        def statement(_connection, _cursor, sql, *_):
            words = sql.split()
            if words[0] in ("DELETE", "INSERT"):
                order.append((words[0], words[2].removeprefix("tirocinio_smart_")))

        def committed(_connection):
            order.append("COMMIT")

        for name, listener in (("before_cursor_execute", statement), ("commit", committed)):
            event.listen(engine(), name, listener)
            self.addCleanup(event.remove, engine(), name, listener)
        self.code_from_session()
        purged = [("DELETE", n) for n in ("authorizationcode", "accesstoken", "refreshtoken")]
        start = order.index(purged[0])
        self.assertEqual(
            order[start : start + 5], [*purged, "COMMIT", ("INSERT", "authorizationcode")]
        )

    def test_a_purge_the_database_refuses_does_not_stop_the_code(self):
        failure = OperationalError("DELETE " + PASSWORD, {}, Exception(PASSWORD))
        with (
            mock.patch.object(oauth, "purge_ended", side_effect=failure),
            self.assertLogs("tirocinio_smart.oauth", "WARNING") as logs,
        ):
            code = self.code_from_session()
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            ["Purge of the ended tokens failed: OperationalError"],
        )
        self.assertIsNone(logs.records[0].exc_info)
        self.assertEqual(self.exchange(*code).status_code, 200)


class AtomicityTests(OAuthTestCase):
    """A write the database refuses leaves codes and tokens as they were."""

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def refused(self, request):
        with self.assertLogs(level="ERROR"):
            response = request()
        self.assertEqual(response.status_code, 500, response.content)
        self.assertNotIn(b"access_token", response.content)

    def test_issuing_a_code(self):
        self.sign_in(self.user.email)
        with failing_insert(AuthorizationCode):
            self.refused(lambda: self.authorize(pkce_pair()[1]))
        self.assertFalse(rows(AuthorizationCode).exists())

    def test_exchanging_a_code(self):
        code = self.obtain_code(self.user)
        with failing_insert(RefreshToken):
            self.refused(lambda: self.exchange(*code))
        self.assertFalse(rows(AccessToken).exists())
        self.assertEqual(self.exchange(*code).status_code, 200)

    def test_rotating_a_refresh_token(self):
        tokens = self.tokens_for(self.user)
        with failing_insert(RefreshToken):
            self.refused(lambda: self.refresh(tokens["refresh_token"]))
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 200)
        self.assertEqual(rows(AccessToken).count(), 1)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 200)

    def test_revoking_a_family(self):
        tokens = self.tokens_for(self.user)
        new = self.refresh(tokens["refresh_token"]).json()

        # The access tokens are deleted first, then the refresh tokens are updated: this fails.
        def fail(state):
            if state.is_update and state.statement.entity_description["entity"] is RefreshToken:
                raise RuntimeError

        with listening(AppSession, "do_orm_execute", fail):
            self.refused(lambda: self.refresh(tokens["refresh_token"]))
        self.assertEqual(self.get_me(new["access_token"]).status_code, 200)
        self.assertEqual(rows(RefreshToken).filter(revoked_at=None).count(), 1)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
        self.assertEqual(self.get_me(new["access_token"]).status_code, 401)


class ErrorLogTests(OAuthTestCase):
    """A fault while answering may carry a code, a token or an address: only its type is logged."""

    SECRET = "s3cr3t-code mario@ente.test"  # noqa: S105  (not a secret)

    @contextmanager
    def failing(self):
        error = ValueError(self.SECRET)
        with (
            mock.patch.object(TokenEndpoint, "create_token_response", side_effect=error),
            mock.patch.object(RevocationEndpoint, "create_revocation_response", side_effect=error),
            mock.patch.object(
                AuthorizationEndpoint, "validate_authorization_request", side_effect=error
            ),
        ):
            yield

    def test_token_revocation_and_authorize(self):
        browser = Browser()
        self.sign_in(make_user().email, browser=browser)
        for name, request in (
            ("token", lambda: self.refresh("x")),
            ("revocation", lambda: self.revoke("x")),
            ("authorize", lambda: self.authorize("a" * 43, browser=browser)),
        ):
            with self.subTest(endpoint=name):
                with self.failing(), self.assertLogs(level="DEBUG") as logs:
                    response = request()
                self.assertLess(response.status_code, 500, response.content)
                self.assertNotIn("s3cr3t", str(response.content))
                (record,) = [r for r in logs.records if r.name == "tirocinio_smart.oauth"]
                self.assertEqual(record.getMessage(), "OAuth2 request refused: ValueError")
                self.assertIsNone(record.exc_info)
                output = "\n".join(logs.output)
                self.assertNotIn("s3cr3t", output)
                self.assertNotIn("mario@", output)
