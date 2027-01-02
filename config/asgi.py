"""Entry point of the server: `uvicorn config.asgi:app`."""

import logging.config

from api.main import create_app
from config import settings

logging.config.dictConfig(settings.LOGGING)

app = create_app()
