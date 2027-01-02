"""Who is told what: the rows of the notifications."""

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from tirocinio_smart.models import Notification


def notify(
    session: Session, recipients: Iterable[UUID], kind: Notification.Type, **about: Any
) -> None:
    """Call it in the transaction of what it tells about."""
    session.add_all(
        [Notification(user_id=recipient, type=kind, **about) for recipient in recipients]
    )
    session.flush()
