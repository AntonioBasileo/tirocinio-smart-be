"""Temporary passwords: how a new, reactivated or forgetful user gets in.

The system generates one, the administrator sees it once and hands it over, and its owner must
replace it before anything else: until then no cookie, code nor token is issued. It is never stored
in clear, logged or shown again.
"""

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from tirocinio_smart import clock
from tirocinio_smart.db import atomic, one, transactional
from tirocinio_smart.models import User
from tirocinio_smart.rules import RuleViolation
from tirocinio_smart.services.common import accounts

LIFETIME = timedelta(days=7)
# Without the characters that are easily mistaken for one another: 0 and O, 1, l and I, o.
ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
LENGTH = 16


@dataclass(frozen=True)
class Credential:
    password: str = field(repr=False)
    expires_at: datetime


@transactional
def issue(session: Session, user: User) -> Credential:
    """Gives the user a new temporary password, which ends every sign-in and token."""
    password = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    expires_at = clock.now() + LIFETIME
    user.set_password(password)
    # After set_password, which takes any new password as chosen by its owner.
    user.temporary_password_expires_at = expires_at
    accounts.sign_out_everywhere(session, user)
    return Credential(password, expires_at)


def _refuse_expired(user: User) -> None:
    if user.temporary_password_expires_at <= clock.now():
        raise RuleViolation("TEMPORARY_PASSWORD_EXPIRED")


def refuse_sign_in(user: User) -> None:
    """Call it after the password has been checked, so that it tells nothing to who does not know
    it."""
    if user.must_change_password:
        _refuse_expired(user)
        raise RuleViolation("PASSWORD_CHANGE_REQUIRED")


def choose(session: Session, email: str, temporary: str, new: str, address: str) -> User | None:
    """Replaces a temporary password with the one chosen by its owner. None for wrong credentials.
    The attempts are limited as those of the sign-in."""
    user = accounts.check_password(session, email, temporary, address)
    if user is None:
        return None
    # Taken now: the locked read below refreshes this same object.
    epoch = user.session_epoch
    with atomic(session):
        locked = one(session, select(User).where(User.id == user.id).with_for_update())
        # Changed meanwhile: another temporary password, a deactivation or a twin request.
        if not (locked.is_active and locked.session_epoch == epoch):
            return None
        if not locked.must_change_password:
            raise RuleViolation("PASSWORD_ALREADY_CHOSEN")
        _refuse_expired(locked)
        if new == temporary:
            raise accounts.WeakPassword(["password_unchanged"], "newPassword")
        accounts.check_new_password(new, "newPassword")
        locked.set_password(new)
        accounts.sign_out_everywhere(session, locked)
    return locked
