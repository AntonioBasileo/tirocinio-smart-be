"""Promoter tutors, proposals and the states of an internship.

Rows are locked in this order: administrators, host organization, offer, any other user,
trainee profile, internship. A notification locks the row of its recipient and of whoever it
names: whoever holds an organization may be waiting for them.
"""

from collections.abc import Iterable
from uuid import UUID

from django.db import transaction
from django.db.models import Q, QuerySet, Sum
from django.utils import timezone

from tirocinio_smart.models import (
    HostOrganization,
    Internship,
    Offer,
    Proposal,
    RegisterEntry,
    Role,
    User,
)
from tirocinio_smart.rules import RuleViolation
from tirocinio_smart.services.common import app_settings, catalog, lookups

INTERNSHIP_SORT = {"requestedAt": "requested_at", "status": "status"}


COUNTED = (RegisterEntry.Status.PENDING, RegisterEntry.Status.APPROVED)


def promoter_tutors() -> QuerySet[User]:
    active = User.objects.filter(role=Role.PROMOTER_TUTOR, status=User.Status.ACTIVE)
    return active.order_by("last_name", "first_name", "pk")


def proposals_with_details() -> QuerySet[Proposal]:
    return Proposal.objects.select_related(
        "trainee",
        "promoter_tutor",
        "offer",
        "offer__host_organization",
        "offer__host_tutor",
    )


def list_proposals(user: User, trainee_id: str | None) -> list[Proposal]:
    """Received by a trainee, or sent by a promoter tutor, also to trainees who have another one
    now."""
    app_settings.require_feature("proposals")
    own = "trainee" if user.role == Role.TRAINEE else "promoter_tutor"
    found = proposals_with_details().filter(**{own: user})
    if trainee_id is not None:  # It only narrows.
        try:
            found = found.filter(trainee_id=UUID(trainee_id))
        except ValueError:
            return []
    return list(found.order_by("-created_at", "pk"))


def available_offer(offer_id: UUID) -> Offer:
    """Locked. An unknown offer answers as one that is not available."""
    try:
        offer = catalog.lock_offer(offer_id)
    except Offer.DoesNotExist:
        raise RuleViolation("OFFER_NOT_AVAILABLE") from None
    if not catalog.is_available(offer):
        raise RuleViolation("OFFER_NOT_AVAILABLE")
    return offer


def _details(found: QuerySet[Internship]) -> QuerySet[Internship]:
    return found.select_related(
        "trainee", "promoter_tutor", "offer", "offer__host_organization", "offer__host_tutor"
    )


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
    fields = [
        "trainee__first_name",
        "trainee__last_name",
        "offer__title",
        "offer__host_organization__name",
    ]
    # A host tutor never receives the trainee code, and must not guess it by searching.
    if user.role != Role.HOST_TUTOR:
        fields.append("trainee__trainee_profile__trainee_code")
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
    if user.role == Role.HOST_TUTOR:
        # Held until the end, so that the offers cannot be handed over while writing.
        HostOrganization.objects.select_for_update().get(pk=user.host_organization_id)
    Internship.objects.select_for_update().get(pk=visible.pk)
    # Checked again now that the locks are held: whoever waited for a hand-over sees it done.
    return lookups.get(lookups.visible_internships(user), visible.pk)


def _decision(user: User, internship_id: str) -> Internship:
    """Locked, and at the step of who is deciding."""
    offer_id = lookups.get(lookups.visible_internships(user), internship_id).offer_id
    offer = catalog.lock_offer(offer_id)
    found = lock_internship(user, internship_id)
    step = (
        Internship.Status.PENDING_HOST
        if user.role == Role.HOST_TUTOR
        else Internship.Status.PENDING_PROMOTER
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
    if user.role == Role.HOST_TUTOR:
        found.status = Internship.Status.PENDING_PROMOTER
    else:  # The activation, by who promotes the internship now.
        found.status = Internship.Status.ACTIVE
        found.promoter_tutor = user
        found.started_at = timezone.now()
    found.save()
    return internship(user, internship_id)


@transaction.atomic
def reject(user: User, internship_id: str, reason: str) -> Internship:
    found = _decision(user, internship_id)
    found.status = Internship.Status.REJECTED
    found.rejected_by = (
        Internship.RejectedBy.PROMOTER
        if user.role == Role.PROMOTER_TUTOR
        else Internship.RejectedBy.HOST
    )
    found.rejection_reason = reason
    found.save()
    return internship(user, internship_id)
