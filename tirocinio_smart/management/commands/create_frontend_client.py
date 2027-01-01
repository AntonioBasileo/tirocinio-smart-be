"""Registers (or updates) the OAuth2 client of the Angular application."""

from argparse import ArgumentParser
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from oauth2_provider.models import get_application_model


class Command(BaseCommand):
    help = "Create or update the public OAuth2 client of the front end."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("redirect_uris", nargs="+", metavar="REDIRECT_URI")

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        model = get_application_model()
        client_id = settings.FRONTEND_CLIENT_ID
        client = model.objects.filter(client_id=client_id).first() or model(client_id=client_id)
        client.name = "Tirocinio Smart (front end)"
        client.client_type = model.CLIENT_PUBLIC
        client.authorization_grant_type = model.GRANT_AUTHORIZATION_CODE
        client.redirect_uris = " ".join(options["redirect_uris"])
        client.client_secret = ""
        client.skip_authorization = True  # First-party application: no consent screen.
        try:
            client.full_clean()
        except ValidationError as error:
            raise CommandError("; ".join(error.messages)) from error
        client.save()
        self.stdout.write(f"Client {client_id} saved")
