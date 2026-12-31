"""Entry point of the server: `uvicorn config.asgi:app`."""

import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
# The API imports the models, which need Django to be ready.
django.setup()

from api.main import create_app  # noqa: E402

app = create_app()
