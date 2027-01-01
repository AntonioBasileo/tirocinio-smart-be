"""Shared helpers: users, the clock and the OAuth2 flow."""

import base64
import hashlib
import secrets
from datetime import timedelta
from io import StringIO
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit

from django.core.management import call_command
from django.test import TransactionTestCase
from django.utils import timezone

from tests.browser import Browser
from tirocinio_smart.models import HostOrganization, Role, User

CLIENT_ID = "tirocinio-smart-fe"
REDIRECT_URI = "https://app.example.test/auth/callback"
PASSWORD = secrets.token_urlsafe(16)
FORM = "application/x-www-form-urlencoded"


def make_user(email="mario.rossi@studenti.ente.test", role=Role.TRAINEE, **fields):
    fields.setdefault("status", User.Status.ACTIVE)
    fields.setdefault("first_name", "Mario")
    fields.setdefault("last_name", "Rossi")
    return User.objects.create_user(email, PASSWORD, role=role, **fields)


def make_host_organization(
    email="hr@acme.test", vat_number="01234567890", name="Acme", **tutor_fields
):
    """An organization and its first tutor, who is its `host_tutor` attribute in the tests. The
    organization comes first: a host tutor cannot exist without one."""
    organization = HostOrganization.objects.create(name=name, vat_number=vat_number)
    organization.host_tutor = make_user(
        email, Role.HOST_TUTOR, host_organization=organization, **tutor_fields
    )
    return organization


def pkce_pair():
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def frozen_at(instant):
    """Move the whole application's clock to `instant`."""
    return mock.patch("django.utils.timezone.now", return_value=instant)


def later(**delta):
    return frozen_at(timezone.now() + timedelta(**delta))


class OAuthTestCase(TransactionTestCase):
    """TransactionTestCase: the application reads the database from other threads."""

    client_class = Browser

    def setUp(self):
        call_command("create_frontend_client", REDIRECT_URI, stdout=StringIO())

    def sign_in(self, email, password=PASSWORD, browser=None):
        return (browser or self.client).sign_in(email, password)

    def authorize(self, challenge, browser=None, **overrides):
        params = {
            "client_id": CLIENT_ID,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "scope": "api",
            "state": "xyz",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        } | overrides
        query = urlencode({k: v for k, v in params.items() if v is not None})
        return (browser or self.client).get(f"/api/oauth/authorize?{query}")

    def code_from_session(self, browser=None):
        """A code for an already signed-in browser."""
        verifier, challenge = pkce_pair()
        response = self.authorize(challenge, browser=browser)
        self.assertEqual(response.status_code, 302, response.content)
        self.assertTrue(response["Location"].startswith(REDIRECT_URI), response["Location"])
        return parse_qs(urlsplit(response["Location"]).query)["code"][0], verifier

    def obtain_code(self, user, browser=None):
        self.assertEqual(self.sign_in(user.email, browser=browser).status_code, 200)
        return self.code_from_session(browser)

    def token(self, **data):
        # A separate browser: the token endpoint must not rely on cookies.
        return Browser().post("/api/oauth/token", urlencode(data), FORM)

    def exchange(self, code, verifier=None):
        data = {
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code": code,
            "redirect_uri": REDIRECT_URI,
        }
        if verifier is not None:
            data["code_verifier"] = verifier
        return self.token(**data)

    def refresh(self, refresh_token):
        return self.token(
            grant_type="refresh_token", client_id=CLIENT_ID, refresh_token=refresh_token
        )

    def tokens_for(self, user, browser=None):
        response = self.exchange(*self.obtain_code(user, browser))
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def revoke(self, token):
        data = urlencode({"token": token, "client_id": CLIENT_ID})
        return Browser().post("/api/oauth/revoke_token", data, FORM)

    def get_me(self, access_token):
        return Browser().get("/api/me", {"authorization": f"Bearer {access_token}"})

    def assert_problem(self, response, status, code):
        self.assertEqual(response.status_code, status, response.content)
        self.assertEqual(response["Content-Type"], "application/problem+json")
        self.assertEqual(response.json()["code"], code)
