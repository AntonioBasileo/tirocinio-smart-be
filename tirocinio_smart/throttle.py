"""Attempt counters kept in the database: shared by every process, and not evictable by clients."""

import hashlib
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from tirocinio_smart.models import LoginThrottle


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode(errors="surrogatepass")).hexdigest()


def register_attempt(key: str, limit: int, window_seconds: int, account: str = "") -> bool:
    """Count an attempt. False, without counting it, once the limit of the window is reached.
    `account` is the key of the account the attempt is on, so that a reset of it finds this one."""
    now = timezone.now()
    expires_at = now + timedelta(seconds=window_seconds)
    LoginThrottle.objects.filter(expires_at__lte=now).delete()
    with transaction.atomic():
        row, _ = LoginThrottle.objects.select_for_update().get_or_create(
            key=_digest(key),
            defaults={"expires_at": expires_at, "account": _digest(account) if account else ""},
        )
        if row.attempts >= limit:
            return False
        row.attempts += 1
        row.save(update_fields=["attempts"])
    return True


def refund_attempt(key: str) -> None:
    """Take back an attempt that turned out to be legitimate."""
    LoginThrottle.objects.filter(key=_digest(key), attempts__gt=0).update(
        attempts=F("attempts") - 1
    )


def reset_attempts(key: str) -> None:
    """Forgets the attempts of this key and, for the key of an account, all those on it."""
    digest = _digest(key)
    LoginThrottle.objects.filter(Q(key=digest) | Q(account=digest)).delete()


def attempts(key: str) -> int:
    """The attempts counted in the current window."""
    row = LoginThrottle.objects.filter(key=_digest(key), expires_at__gt=timezone.now()).first()
    return row.attempts if row else 0
