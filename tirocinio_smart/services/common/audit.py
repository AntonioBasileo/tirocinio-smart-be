"""The line of the server log that says which administrator did what.

A log cannot be cleaned, and nothing about an erased trainee may be left: the lines about a
trainee hold neither their id nor the one of their internship.
"""

import logging
from uuid import UUID

from django.db import transaction

from tirocinio_smart.models import User

logger = logging.getLogger("tirocinio_smart.services.admin.actions")


def record(admin: User, action: str, **ids: UUID | str) -> None:
    """Call it in the transaction of the action: the line is written only if it commits. Only ids:
    never emails, names, trainee codes, reasons nor passwords."""
    details = "".join(f" {name}={value}" for name, value in ids.items())

    def write() -> None:
        logger.warning("Administrator action: admin=%s action=%s%s", admin.pk, action, details)

    # The action is committed: a failure of the log must not turn its answer, which may hold a
    # password shown only once, into an error.
    transaction.on_commit(write, robust=True)
