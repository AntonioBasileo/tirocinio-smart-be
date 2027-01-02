"""The line of the server log that says which administrator did what.

A log cannot be cleaned, and nothing about an erased trainee may be left: the lines about a
trainee hold neither their id nor the one of their internship.
"""

import logging
from uuid import UUID

from sqlalchemy.orm import Session

from tirocinio_smart.db import on_commit
from tirocinio_smart.models import User

logger = logging.getLogger("tirocinio_smart.services.admin.actions")


def record(session: Session, admin: User, action: str, **ids: UUID | str) -> None:
    """Call it in the transaction of the action: the line is written only if it commits. Only ids:
    never emails, names, trainee codes, reasons nor passwords."""
    admin_id = admin.pk
    details = "".join(f" {name}={value}" for name, value in ids.items())

    def write() -> None:
        logger.warning("Administrator action: admin=%s action=%s%s", admin_id, action, details)

    # A failure of the log does not turn the committed action, whose answer may hold a password
    # shown only once, into an error (see db.atomic).
    on_commit(session, write)
