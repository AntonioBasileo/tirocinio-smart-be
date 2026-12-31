"""Models of the student only."""

from django.db import models

from tirocinio.models.common import UUIDModel


class PendingRegistration(UUIDModel):
    """A sign-up waiting for the link to be followed: the account does not exist yet, so it holds
    neither the email nor a student number. Only the hash of the token is stored."""

    email = models.EmailField(db_index=True)
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField(db_index=True)
