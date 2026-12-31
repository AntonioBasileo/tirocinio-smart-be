"""The invitations, as seen by who receives them."""

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from tirocinio.models import OneTimeToken, User
from tirocinio.services.common import accounts

MAX_TOKEN_ATTEMPTS = 100  # Lookups and acceptances per address, every window.


def _pending_invitations() -> QuerySet[OneTimeToken]:
    return OneTimeToken.objects.filter(
        purpose=OneTimeToken.Purpose.INVITATION,
        used_at__isnull=True,
        expires_at__gt=timezone.now(),
        user__status=User.Status.INVITED,
    )


def _invitation(token: str, address: str) -> OneTimeToken:
    accounts.limit(f"invitation:{accounts.network_of(address)}", MAX_TOKEN_ATTEMPTS)
    record = None
    if token.isascii():
        record = (
            _pending_invitations()
            .select_related("user", "user__company")
            .filter(token_hash=accounts.checksum(token))
            .first()
        )
    if not record:
        raise accounts.InvalidToken
    return record


def invited_user(token: str, address: str) -> User:
    return _invitation(token, address).user


def accept_invitation(
    token: str, first_name: str, last_name: str, password: str, address: str
) -> None:
    record = _invitation(token, address)
    accounts.check_new_password(password, record.user)
    with transaction.atomic():
        # Gone if the delegate of a company has been replaced meanwhile.
        user = User.objects.select_for_update().filter(pk=record.user_id).first()
        # Conditional, so that only one of two simultaneous requests uses the token.
        unused = OneTimeToken.objects.filter(pk=record.pk, used_at__isnull=True)
        if (
            not user
            or user.status != User.Status.INVITED
            or not unused.update(used_at=timezone.now())
        ):
            raise accounts.InvalidToken
        user.first_name, user.last_name = first_name, last_name
        user.status = User.Status.ACTIVE
        user.set_password(password)
        user.save(update_fields=["first_name", "last_name", "status", "password"])
