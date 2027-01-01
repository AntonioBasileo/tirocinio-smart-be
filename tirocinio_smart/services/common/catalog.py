"""Offers, their pending requests and the default hours.

Rows are locked in this order: administrators, host organization, offer, any other user,
trainee profile, internship. A notification locks the row of its recipient and of whoever it
names: whoever holds an organization may be waiting for them.
"""

from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import QuerySet

from tirocinio_smart.models import (
    HostOrganization,
    Internship,
    InternshipHoursSettings,
    Notification,
    Offer,
    Role,
    TraineeProfile,
    User,
)
from tirocinio_smart.rules import RuleViolation, clean_skills
from tirocinio_smart.services.common import audit, lookups
from tirocinio_smart.services.common.notifications import notify

OFFER_SORT = {"title": "title", "requiredHours": "required_hours"}


PENDING = (Internship.Status.PENDING_HOST, Internship.Status.PENDING_PROMOTER)


def remove_pending(**of: Any) -> None:
    """A request still waiting is deleted when its offer closes or the agreement ends, and its
    trainee is told, in the same transaction. The active internships go on."""
    waiting = list(Internship.objects.select_for_update().filter(status__in=PENDING, **of))
    Notification.objects.bulk_create(
        Notification(
            user_id=internship.trainee_id,
            type=Notification.Type.INTERNSHIP_REQUEST_REMOVED,
            offer_id=internship.offer_id,
        )
        for internship in waiting
    )
    Internship.objects.filter(pk__in=[internship.pk for internship in waiting]).delete()


def pending_requests(user: User, **of: Any) -> int:
    """How many waiting requests would be deleted, among those the user may see."""
    return lookups.visible_internships(user).filter(status__in=PENDING, **of).count()


def is_available(offer: Offer) -> bool:
    return (
        offer.status == Offer.Status.OPEN
        and offer.host_organization.agreement_status == HostOrganization.AgreementStatus.ACTIVE
    )


def visible_offers(user: User) -> QuerySet[Offer]:
    found = Offer.objects.select_related("host_organization", "host_tutor")
    if user.role == Role.ADMIN:
        return found
    if user.role == Role.HOST_TUTOR:
        return found.filter(host_tutor=user)
    return found.filter(
        status=Offer.Status.OPEN,
        host_organization__agreement_status=HostOrganization.AgreementStatus.ACTIVE,
    )


def list_offers(
    user: User,
    query: lookups.PageQuery,
    host_organization_id: str | None,
    status: str | None,
) -> lookups.Page[Offer]:
    found = visible_offers(user)
    if status:
        found = found.filter(status=status)
    if host_organization_id:
        try:
            found = found.filter(host_organization_id=UUID(host_organization_id))
        except ValueError:
            found = found.none()
    found = lookups.search(found, query.q, ("title", "host_organization__name", "skills_search"))
    return lookups.page_of(found, query, OFFER_SORT, ("title",))


def lock_offer(offer_id: UUID) -> Offer:
    """The offer and its host organization, locked until the end of the transaction."""
    host_organization_id = Offer.objects.values_list("host_organization_id", flat=True).get(
        pk=offer_id
    )
    host_organization = HostOrganization.objects.select_for_update().get(pk=host_organization_id)
    offer = Offer.objects.select_for_update().get(pk=offer_id)
    offer.host_organization = host_organization
    return offer


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    data["hard_skills"] = clean_skills(data["hard_skills"])
    data["soft_skills"] = clean_skills(data["soft_skills"])
    return data


def active_tutors(organization: HostOrganization) -> QuerySet[User]:
    return User.objects.filter(
        role=Role.HOST_TUTOR, status=User.Status.ACTIVE, host_organization=organization
    )


def announce_hand_over(offer_ids: list[UUID], organization: HostOrganization, tutor: User) -> None:
    """The offers now have this host tutor: tells them, and who has an open internship on one of
    those offers, trainee and promoter tutor. Call it in the transaction of the change."""
    open_ones = Internship.objects.filter(
        offer_id__in=offer_ids, status__in=Internship.OPEN_STATUSES
    )
    trainees = set(open_ones.values_list("trainee_id", flat=True))
    # Their promoter tutor now, never the one recorded in the internship.
    followers = TraineeProfile.objects.filter(
        user_id__in=trainees, promoter_tutor__status=User.Status.ACTIVE
    )
    recipients = trainees | set(followers.values_list("promoter_tutor_id", flat=True))
    notify(
        recipients,
        Notification.Type.HOST_TUTOR_CHANGED,
        host_organization=organization,
        host_tutor=tutor,
    )
    notify([tutor.pk], Notification.Type.OFFERS_ASSIGNED, host_organization=organization)


@transaction.atomic
def create_offer(user: User, host_tutor_id: UUID | None, data: dict[str, Any]) -> Offer:
    """The offer of a host tutor is theirs, whatever `host_tutor_id` says. The administrator names
    the tutor, and with it the organization."""
    if user.role == Role.HOST_TUTOR:
        host_tutor_id = user.pk
        organization_id = user.host_organization_id
    else:
        organization_id = (
            User.objects.filter(pk=host_tutor_id, role=Role.HOST_TUTOR)
            .values_list("host_organization_id", flat=True)
            .first()
        )
        if organization_id is None:
            raise RuleViolation("HOST_TUTOR_REQUIRED", "hostTutorId")
    # Held until the end, so that the tutor cannot be deactivated while given the offer.
    organization = HostOrganization.objects.select_for_update().get(pk=organization_id)
    tutor = active_tutors(organization).filter(pk=host_tutor_id).first()
    if tutor is None:
        if user.role == Role.HOST_TUTOR:
            raise RuleViolation("FORBIDDEN")  # Deactivated meanwhile.
        raise RuleViolation("HOST_TUTOR_REQUIRED", "hostTutorId")
    if organization.agreement_status != HostOrganization.AgreementStatus.ACTIVE:
        raise RuleViolation("AGREEMENT_INACTIVE")
    offer = Offer.objects.create(host_organization=organization, host_tutor=tutor, **_clean(data))
    if user.role == Role.ADMIN:
        audit.record(
            user,
            "create_offer",
            offer=offer.pk,
            host_organization=organization.pk,
            host_tutor=tutor.pk,
        )
    return offer


@transaction.atomic
def update_offer(
    user: User, offer_id: str, host_tutor_id: UUID | None, data: dict[str, Any]
) -> Offer:
    """The host organization of an offer never changes. Only the administrator gives it to another
    tutor, of the same organization; for a host tutor `host_tutor_id` is ignored."""
    offer = lock_offer(lookups.get(visible_offers(user), offer_id).pk)
    # Checked again now that the organization is locked: the offer may have been handed over.
    lookups.get(visible_offers(user), offer.pk)
    data = _clean(data)
    changed = any(getattr(offer, name) != value for name, value in data.items())
    for name, value in data.items():
        setattr(offer, name, value)
    tutor = None
    if user.role == Role.ADMIN and host_tutor_id not in (None, offer.host_tutor_id):
        tutor = active_tutors(offer.host_organization).filter(pk=host_tutor_id).first()
        if tutor is None:
            raise RuleViolation("VALIDATION_ERROR", "hostTutorId")
        offer.host_tutor = tutor
    offer.save()
    if (changed or tutor) and user.role == Role.ADMIN:
        given = {"host_tutor": tutor.pk} if tutor else {}
        audit.record(
            user,
            "update_offer",
            offer=offer.pk,
            host_organization=offer.host_organization_id,
            **given,
        )
    if offer.status == Offer.Status.CLOSED:
        remove_pending(offer=offer)
    if tutor:  # After the removal: a removed request is not an open internship.
        announce_hand_over([offer.pk], offer.host_organization, tutor)
    return offer


def default_hours() -> InternshipHoursSettings:
    return InternshipHoursSettings.objects.filter(pk=1).first() or InternshipHoursSettings()
