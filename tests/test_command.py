"""The create_frontend_client command."""

from unittest import TestCase

from tests.orm import rows
from tests.support import CLIENT_ID, REDIRECT_URI, reset_database, run_command
from tirocinio_smart.models import OAuthClient


class CreateFrontendClientTests(TestCase):
    def setUp(self):
        reset_database()

    def create(self, *uris):
        return run_command("create_frontend_client", *uris)

    def refused(self, *uris):
        with self.assertRaises(SystemExit) as raised:
            self.create(*uris)
        self.assertTrue(str(raised.exception.code).startswith("Error: "), raised.exception.code)

    def test_creates_the_client_of_the_front_end_without_a_secret(self):
        self.create(REDIRECT_URI)
        client = rows(OAuthClient).get()
        self.assertEqual(client.client_id, CLIENT_ID)
        self.assertEqual(client.redirect_uris, REDIRECT_URI)
        # A public client: there is nowhere to write a secret, nor another grant.
        columns = set(OAuthClient.__table__.columns.keys())
        self.assertFalse({c for c in columns if "secret" in c or "grant" in c})

    def test_running_again_updates_the_same_client(self):
        self.create(REDIRECT_URI)
        first = rows(OAuthClient).get().client_id
        other = "https://other.example.test/cb"
        self.create(REDIRECT_URI, other)
        client = rows(OAuthClient).get()
        self.assertEqual(client.client_id, first)
        self.assertEqual(client.redirect_uris, f"{REDIRECT_URI} {other}")

    def test_http_redirect_is_refused_outside_debug(self):
        self.refused("http://localhost:4200/auth/callback")
        self.assertFalse(rows(OAuthClient).exists())

    def test_refused_update_keeps_the_previous_redirect(self):
        self.create(REDIRECT_URI)
        self.refused("not-a-uri")
        self.assertEqual(rows(OAuthClient).get().redirect_uris, REDIRECT_URI)
