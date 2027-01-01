"""Temporary passwords: how a new, reactivated or forgetful user gets in.

The system generates one, the administrator sees it once and hands it over, and its owner must
replace it before anything else: until then no cookie, code nor token is issued. It is never stored
in clear, logged or shown again.
"""

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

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


def issue(user: User) -> Credential:
    """Gives the user a new temporary password, which ends every sign-in and token. Call it in a
    transaction."""
    password = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    expires_at = timezone.now() + LIFETIME
    user.set_password(password)
    user.save(update_fields=["password"])
    # After the save, which takes any new password as chosen by its owner.
    User.objects.filter(pk=user.pk).update(temporary_password_expires_at=expires_at)
    user.temporary_password_expires_at = expires_at
    return Credential(password, expires_at)


def _refuse_expired(user: User) -> None:
    if user.temporary_password_expires_at <= timezone.now():
        raise RuleViolation("TEMPORARY_PASSWORD_EXPIRED")


def refuse_sign_in(user: User) -> None:
    """Call it after the password has been checked, so that it tells nothing to who does not know
    it."""
    if user.must_change_password:
        _refuse_expired(user)
        raise RuleViolation("PASSWORD_CHANGE_REQUIRED")


def choose(email: str, temporary: str, new: str, address: str) -> User | None:
    """Replaces a temporary password with the one chosen by its owner. None for wrong credentials.
    The attempts are limited as those of the sign-in."""
    user = accounts.check_password(email, temporary, address)
    if user is None:
        return None
    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=user.pk)
        # Changed meanwhile: another temporary password, a deactivation or a twin request.
        if not (locked.is_active and locked.session_epoch == user.session_epoch):
            return None
        if not locked.must_change_password:
            raise RuleViolation("PASSWORD_ALREADY_CHOSEN")
        _refuse_expired(locked)
        if new == temporary:
            raise accounts.WeakPassword(["password_unchanged"], "newPassword")
        accounts.check_new_password(new, locked, "newPassword")
        locked.set_password(new)
        locked.save(update_fields=["password"])
    return locked
