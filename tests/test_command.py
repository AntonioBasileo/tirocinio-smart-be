"""The create_frontend_client command."""

from io import StringIO

from django.core.management import CommandError, call_command
from django.test import TestCase
from oauth2_provider.models import get_application_model

from tests.support import CLIENT_ID, REDIRECT_URI


class CreateFrontendClientTests(TestCase):
    def run_command(self, *uris):
        call_command("create_frontend_client", *uris, stdout=StringIO())

    def test_creates_a_public_authorization_code_client(self):
        self.run_command(REDIRECT_URI)
        client = get_application_model().objects.get()
        self.assertEqual(client.client_id, CLIENT_ID)
        self.assertEqual(client.client_type, "public")
        self.assertEqual(client.authorization_grant_type, "authorization-code")
        self.assertEqual(client.redirect_uris, REDIRECT_URI)
        self.assertTrue(client.skip_authorization)

    def test_running_again_updates_the_same_client(self):
        self.run_command(REDIRECT_URI)
        first = get_application_model().objects.get().pk
        other = "https://other.example.test/cb"
        self.run_command(REDIRECT_URI, other)
        client = get_application_model().objects.get()
        self.assertEqual(client.pk, first)
        self.assertEqual(client.redirect_uris, f"{REDIRECT_URI} {other}")

    def test_http_redirect_is_refused_outside_debug(self):
        with self.assertRaises(CommandError):
            self.run_command("http://localhost:4200/auth/callback")
        self.assertFalse(get_application_model().objects.exists())

    def test_refused_update_keeps_the_previous_redirect(self):
        self.run_command(REDIRECT_URI)
        with self.assertRaises(CommandError):
            self.run_command("not-a-uri")
        self.assertEqual(get_application_model().objects.get().redirect_uris, REDIRECT_URI)
