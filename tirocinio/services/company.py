"""Operations of the company delegate only.

Rows are locked in this order: users, company, offer, student profile, internship. A delegate
and the replacement of a delegate lock the company before the delegate.
"""

from uuid import UUID

from django.db import transaction
from django.utils import timezone

from tirocinio.models import Feedback, Internship, RegisterEntry, User
from tirocinio.rules import RuleViolation
from tirocinio.services.common import internships, register


def _seen_entries(internship: Internship, seen: list[tuple[UUID, int]]) -> list[RegisterEntry]:
    """The entries of this register, still as the company has seen them and waiting. A missing one,
    one of another register or a changed one answer alike."""
    found = {
        entry.pk: entry
        for entry in RegisterEntry.objects.filter(
            internship=internship, pk__in=[entry_id for entry_id, _ in seen]
        )
    }
    for entry_id, version in seen:
        entry = found.get(entry_id)
        if not entry or entry.version != version:
            raise RuleViolation("ENTRY_CHANGED")
        if entry.status == RegisterEntry.Status.APPROVED:
            raise RuleViolation("ENTRY_LOCKED")
        if entry.status != RegisterEntry.Status.PENDING:
            raise RuleViolation("ENTRY_CHANGED")
    return list(found.values())


@transaction.atomic
def approve_entries(user: User, internship_id: str, seen: list[tuple[UUID, int]]) -> None:
    """All or none."""
    now = timezone.now()
    for entry in _seen_entries(register.writable(user, internship_id), seen):
        entry.status = RegisterEntry.Status.APPROVED
        entry.approved_at = now
        entry.version += 1
        entry.save(update_fields=["status", "approved_at", "version"])


@transaction.atomic
def reject_entry(user: User, internship_id: str, entry_id: str, version: int, reason: str) -> None:
    internship = register.writable(user, internship_id)
    try:
        seen = [(UUID(entry_id), version)]
    except ValueError:
        raise RuleViolation("ENTRY_CHANGED") from None
    entry = _seen_entries(internship, seen)[0]
    entry.status = RegisterEntry.Status.REJECTED
    entry.rejection_reason = reason
    entry.version += 1
    entry.save(update_fields=["status", "rejection_reason", "version"])


@transaction.atomic
def add_feedback(company: User, internship_id: str, text: str) -> Feedback:
    internship = internships.lock_internship(company, internship_id)
    if internship.status not in (Internship.Status.ACTIVE, Internship.Status.COMPLETED):
        raise RuleViolation("INTERNSHIP_NOT_ACTIVE")
    return Feedback.objects.create(internship=internship, author=company, text=text)
