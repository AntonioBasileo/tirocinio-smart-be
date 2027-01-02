"""Attempt counters kept in the database: shared by every process, and not evictable by clients."""

import hashlib
from datetime import timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tirocinio_smart import clock
from tirocinio_smart.db import atomic, transactional
from tirocinio_smart.models import LoginThrottle


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode(errors="surrogatepass")).hexdigest()


def register_attempt(
    session: Session, key: str, limit: int, window_seconds: int, account: str = ""
) -> bool:
    """Count an attempt. False, without counting it, once the limit of the window is reached.
    `account` is the key of the account the attempt is on, so that a reset of it finds this one."""
    now = clock.now()
    with atomic(session):
        session.execute(delete(LoginThrottle).where(LoginThrottle.expires_at <= now))
    with atomic(session):
        locked = select(LoginThrottle).where(LoginThrottle.key == _digest(key)).with_for_update()
        row = session.scalar(locked)
        if row is None:
            try:
                with session.begin_nested():
                    row = LoginThrottle(
                        key=_digest(key),
                        account=_digest(account) if account else "",
                        expires_at=now + timedelta(seconds=window_seconds),
                    )
                    session.add(row)
            except IntegrityError:  # Created meanwhile.
                row = session.scalars(locked).one()
        if row.attempts >= limit:
            return False
        row.attempts += 1
    return True


@transactional
def refund_attempt(session: Session, key: str) -> None:
    """Take back an attempt that turned out to be legitimate."""
    session.execute(
        update(LoginThrottle)
        .where(LoginThrottle.key == _digest(key), LoginThrottle.attempts > 0)
        .values(attempts=LoginThrottle.attempts - 1)
    )


@transactional
def reset_attempts(session: Session, key: str) -> None:
    """Forgets the attempts of this key and, for the key of an account, all those on it."""
    digest = _digest(key)
    session.execute(
        delete(LoginThrottle).where(
            or_(LoginThrottle.key == digest, LoginThrottle.account == digest)
        )
    )


def attempts(session: Session, key: str) -> int:
    """The attempts counted in the current window."""
    found = session.scalar(
        select(LoginThrottle.attempts).where(
            LoginThrottle.key == _digest(key), LoginThrottle.expires_at > clock.now()
        )
    )
    return found or 0
