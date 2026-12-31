"""Entry point of the server: `uvicorn config.asgi:app`."""

import logging
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
# The API imports the models, which need Django to be ready.
django.setup()

from django.conf import settings  # noqa: E402

from api.main import create_app  # noqa: E402

if not (settings.DEBUG or settings.EMAIL_HOST):
    logging.getLogger(__name__).warning(
        "DJANGO_EMAIL_HOST is not set: no email is sent, so passwords cannot be recovered"
    )

app = create_app()
