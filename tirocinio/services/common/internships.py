"""Professors, proposals and the states of an internship.

Rows are locked in this order: users, company, offer, student profile, internship. A delegate
and the replacement of a delegate lock the company before the delegate.
"""

from collections.abc import Iterable
from uuid import UUID

from django.db import transaction
from django.db.models import Q, QuerySet, Sum
from django.utils import timezone

from tirocinio.models import Company, Internship, Offer, Proposal, RegisterEntry, Role, User
from tirocinio.rules import RuleViolation
from tirocinio.services.common import catalog, lookups

INTERNSHIP_SORT = {"requestedAt": "requested_at", "status": "status"}


COUNTED = (RegisterEntry.Status.PENDING, RegisterEntry.Status.APPROVED)


def professors() -> QuerySet[User]:
    active = User.objects.filter(role=Role.PROFESSOR, status=User.Status.ACTIVE)
    return active.order_by("last_name", "first_name", "pk")


def proposals_with_details() -> QuerySet[Proposal]:
    return Proposal.objects.select_related("student", "professor", "offer", "offer__company")


def list_proposals(user: User, student_id: str | None) -> list[Proposal]:
    """Received by a student, or sent by a professor, also to who has another professor now."""
    own = "student" if user.role == Role.STUDENT else "professor"
    found = proposals_with_details().filter(**{own: user})
    if student_id is not None:  # It only narrows.
        try:
            found = found.filter(student_id=UUID(student_id))
        except ValueError:
            return []
    return list(found.order_by("-created_at", "pk"))


def available_offer(offer_id: UUID, degree_level: str) -> Offer:
    """Locked. An unknown offer answers as one that is not available."""
    try:
        offer = catalog.lock_offer(offer_id)
    except Offer.DoesNotExist:
        raise RuleViolation("OFFER_NOT_AVAILABLE") from None
    if not catalog.is_available(offer):
        raise RuleViolation("OFFER_NOT_AVAILABLE")
    if offer.degree_level != degree_level:
        raise RuleViolation("DEGREE_LEVEL_MISMATCH")
    return offer


def _details(found: QuerySet[Internship]) -> QuerySet[Internship]:
    return found.select_related("student", "professor", "offer", "offer__company")


def with_minutes(found: Iterable[Internship]) -> list[Internship]:
    """Adds `logged_minutes` and `approved_minutes`, with one query for all."""
    found = list(found)
    totals = {
        row["internship_id"]: row
        for row in RegisterEntry.objects.filter(internship__in=found)
        .order_by()  # The default ordering would split the groups.
        .values("internship_id")
        .annotate(
            logged=Sum("minutes", filter=Q(status__in=COUNTED)),
            approved=Sum("minutes", filter=Q(status=RegisterEntry.Status.APPROVED)),
        )
    }
    for internship in found:
        row = totals.get(internship.pk, {})
        # MySQL returns the sums as decimals.
        internship.logged_minutes = int(row.get("logged") or 0)
        internship.approved_minutes = int(row.get("approved") or 0)
    return found


def list_internships(
    user: User, query: lookups.PageQuery, statuses: list[str] | None
) -> lookups.Page[Internship]:
    found = _details(lookups.visible_internships(user))
    if statuses:
        found = found.filter(status__in=statuses)
    fields = ["student__first_name", "student__last_name", "offer__title", "offer__company__name"]
    # A company never receives the student number, and must not guess it by searching.
    if user.role != Role.COMPANY:
        fields.append("student__student_profile__student_number")
    found = lookups.search(found, query.q, fields)
    page = lookups.page_of(found, query, INTERNSHIP_SORT, ("-requested_at",))
    with_minutes(page.items)
    return page


def internship(user: User, internship_id: str) -> Internship:
    found = lookups.get(_details(lookups.visible_internships(user)), internship_id)
    return with_minutes([found])[0]


def lock_internship(user: User, internship_id: str) -> Internship:
    """One the user may see, locked until the end of the transaction."""
    visible = lookups.get(lookups.visible_internships(user), internship_id)
    if user.role == Role.COMPANY:
        # Held until the end, so that the delegate cannot be replaced while writing.
        Company.objects.select_for_update().get(delegate=user)
    Internship.objects.select_for_update().get(pk=visible.pk)
    # Checked again now that the locks are held: whoever waited for a hand-over sees it done.
    return lookups.get(lookups.visible_internships(user), visible.pk)


def _decision(user: User, internship_id: str) -> Internship:
    """Locked, and at the step of who is deciding."""
    offer_id = lookups.get(lookups.visible_internships(user), internship_id).offer_id
    offer = catalog.lock_offer(offer_id)
    found = lock_internship(user, internship_id)
    step = (
        Internship.Status.PENDING_PROFESSOR
        if user.role == Role.PROFESSOR
        else Internship.Status.PENDING_COMPANY
    )
    if found.status != step:
        raise RuleViolation("INTERNSHIP_STATE_INVALID")
    found.offer = offer
    return found


@transaction.atomic
def approve(user: User, internship_id: str) -> Internship:
    found = _decision(user, internship_id)
    # Never approved with a closed offer or without an agreement.
    if not catalog.is_available(found.offer):
        raise RuleViolation("OFFER_NOT_AVAILABLE")
    if user.role == Role.PROFESSOR:
        found.status = Internship.Status.PENDING_COMPANY
        found.professor = user
        found.professor_approved_at = timezone.now()
    else:
        found.status = Internship.Status.ACTIVE
        found.started_at = timezone.now()
    found.save()
    return internship(user, internship_id)


@transaction.atomic
def reject(user: User, internship_id: str, reason: str) -> Internship:
    found = _decision(user, internship_id)
    found.status = Internship.Status.REJECTED
    found.rejected_by = user.role
    found.rejection_reason = reason
    found.save()
    return internship(user, internship_id)
