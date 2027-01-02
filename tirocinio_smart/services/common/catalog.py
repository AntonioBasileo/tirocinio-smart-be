"""Offers, their pending requests and the default hours.

Rows are locked in this order: administrators, host organization, offer, any other user,
trainee profile, internship. A notification locks the row of its recipient and of whoever it
names: whoever holds an organization may be waiting for them.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Select, delete, false, func, select
from sqlalchemy.orm import Session, joinedload

from tirocinio_smart.db import one, transactional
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

OFFER_SORT = {"title": Offer.title, "requiredHours": Offer.required_hours}


PENDING = (Internship.Status.PENDING_HOST, Internship.Status.PENDING_PROMOTER)


def remove_pending(session: Session, *of: ColumnElement[bool]) -> None:
    """A request still waiting is deleted when its offer closes or the agreement ends, and its
    trainee is told, in the same transaction. The active internships go on."""
    waiting = list(
        session.scalars(
            select(Internship).where(Internship.status.in_(PENDING), *of).with_for_update()
        )
    )
    session.add_all(
        [
            Notification(
                user_id=internship.trainee_id,
                type=Notification.Type.INTERNSHIP_REQUEST_REMOVED,
                offer_id=internship.offer_id,
            )
            for internship in waiting
        ]
    )
    session.flush()
    session.execute(
        delete(Internship).where(Internship.id.in_([internship.id for internship in waiting]))
    )


def pending_requests(session: Session, user: User, *of: ColumnElement[bool]) -> int:
    """How many waiting requests would be deleted, among those the user may see."""
    found = lookups.visible_internships(user).where(Internship.status.in_(PENDING), *of)
    return session.scalar(select(func.count()).select_from(found.subquery())) or 0


def is_available(offer: Offer) -> bool:
    return (
        offer.status == Offer.Status.OPEN
        and offer.host_organization.agreement_status == HostOrganization.AgreementStatus.ACTIVE
    )


def visible_offers(user: User) -> Select[tuple[Offer]]:
    found = select(Offer).options(joinedload(Offer.host_organization), joinedload(Offer.host_tutor))
    if user.role == Role.ADMIN:
        return found
    if user.role == Role.HOST_TUTOR:
        return found.where(Offer.host_tutor_id == user.id)
    return found.where(
        Offer.status == Offer.Status.OPEN,
        Offer.host_organization.has(
            HostOrganization.agreement_status == HostOrganization.AgreementStatus.ACTIVE
        ),
    )


def list_offers(
    session: Session,
    user: User,
    query: lookups.PageQuery,
    host_organization_id: str | None,
    status: str | None,
) -> lookups.Page[Offer]:
    found = visible_offers(user)
    if status:
        found = found.where(Offer.status == status)
    if host_organization_id:
        try:
            found = found.where(Offer.host_organization_id == UUID(host_organization_id))
        except ValueError:
            found = found.where(false())
    fields = (Offer.title, (Offer.host_organization, HostOrganization.name), Offer.skills_search)
    found = lookups.search(found, query.q, fields)
    return lookups.page_of(session, found, query, OFFER_SORT, (Offer.title,))


def lock_organization(session: Session, organization_id: UUID | str) -> HostOrganization:
    """Locked until the end of the transaction."""
    found = select(HostOrganization).with_for_update()
    return lookups.get(session, found, organization_id)


def lock_offer(session: Session, offer_id: UUID) -> Offer:
    """The offer and its host organization, locked until the end of the transaction."""
    host_organization_id = one(
        session, select(Offer.host_organization_id).where(Offer.id == offer_id)
    )
    lock_organization(session, host_organization_id)
    return one(session, select(Offer).where(Offer.id == offer_id).with_for_update())


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    data["hard_skills"] = clean_skills(data["hard_skills"])
    data["soft_skills"] = clean_skills(data["soft_skills"])
    return data


def active_tutors(organization: HostOrganization) -> Select[tuple[User]]:
    return select(User).where(
        User.role == Role.HOST_TUTOR,
        User.status == User.Status.ACTIVE,
        User.host_organization_id == organization.id,
    )


def announce_hand_over(
    session: Session, offer_ids: list[UUID], organization: HostOrganization, tutor: User
) -> None:
    """The offers now have this host tutor: tells them, and who has an open internship on one of
    those offers, trainee and promoter tutor. Call it in the transaction of the change."""
    trainees = set(
        session.scalars(
            select(Internship.trainee_id).where(
                Internship.offer_id.in_(offer_ids),
                Internship.status.in_(Internship.OPEN_STATUSES),
            )
        )
    )
    # Their promoter tutor now, never the one recorded in the internship.
    followers = session.scalars(
        select(TraineeProfile.promoter_tutor_id).where(
            TraineeProfile.user_id.in_(trainees),
            TraineeProfile.promoter_tutor.has(User.status == User.Status.ACTIVE),
        )
    )
    notify(
        session,
        trainees | set(followers),
        Notification.Type.HOST_TUTOR_CHANGED,
        host_organization_id=organization.id,
        host_tutor_id=tutor.id,
    )
    notify(
        session,
        [tutor.id],
        Notification.Type.OFFERS_ASSIGNED,
        host_organization_id=organization.id,
    )


@transactional
def create_offer(
    session: Session, user: User, host_tutor_id: UUID | None, data: dict[str, Any]
) -> Offer:
    """The offer of a host tutor is theirs, whatever `host_tutor_id` says. The administrator names
    the tutor, and with it the organization."""
    if user.role == Role.HOST_TUTOR:
        host_tutor_id = user.pk
        organization_id = user.host_organization_id
    else:
        organization_id = session.scalar(
            select(User.host_organization_id).where(
                User.id == host_tutor_id, User.role == Role.HOST_TUTOR
            )
        )
        if organization_id is None:
            raise RuleViolation("HOST_TUTOR_REQUIRED", "hostTutorId")
    # Held until the end, so that the tutor cannot be deactivated while given the offer.
    organization = lock_organization(session, organization_id)
    tutor = session.scalar(active_tutors(organization).where(User.id == host_tutor_id))
    if tutor is None:
        if user.role == Role.HOST_TUTOR:
            raise RuleViolation("FORBIDDEN")  # Deactivated meanwhile.
        raise RuleViolation("HOST_TUTOR_REQUIRED", "hostTutorId")
    if organization.agreement_status != HostOrganization.AgreementStatus.ACTIVE:
        raise RuleViolation("AGREEMENT_INACTIVE")
    offer = Offer(host_organization=organization, host_tutor=tutor, **_clean(data))
    session.add(offer)
    session.flush()
    if user.role == Role.ADMIN:
        audit.record(
            session,
            user,
            "create_offer",
            offer=offer.pk,
            host_organization=organization.pk,
            host_tutor=tutor.pk,
        )
    return offer


@transactional
def update_offer(
    session: Session,
    user: User,
    offer_id: str,
    host_tutor_id: UUID | None,
    data: dict[str, Any],
) -> Offer:
    """The host organization of an offer never changes. Only the administrator gives it to another
    tutor, of the same organization; for a host tutor `host_tutor_id` is ignored."""
    offer = lock_offer(session, lookups.get(session, visible_offers(user), offer_id).pk)
    # Checked again now that the organization is locked: the offer may have been handed over.
    lookups.get(session, visible_offers(user), offer.pk)
    data = _clean(data)
    changed = any(getattr(offer, name) != value for name, value in data.items())
    for name, value in data.items():
        setattr(offer, name, value)
    tutor = None
    if user.role == Role.ADMIN and host_tutor_id not in (None, offer.host_tutor_id):
        tutor = session.scalar(
            active_tutors(offer.host_organization).where(User.id == host_tutor_id)
        )
        if tutor is None:
            raise RuleViolation("VALIDATION_ERROR", "hostTutorId")
        offer.host_tutor = tutor
    session.flush()
    if (changed or tutor) and user.role == Role.ADMIN:
        given = {"host_tutor": tutor.pk} if tutor else {}
        audit.record(
            session,
            user,
            "update_offer",
            offer=offer.pk,
            host_organization=offer.host_organization_id,
            **given,
        )
    if offer.status == Offer.Status.CLOSED:
        remove_pending(session, Internship.offer_id == offer.id)
    if tutor:  # After the removal: a removed request is not an open internship.
        announce_hand_over(session, [offer.pk], offer.host_organization, tutor)
    return offer


def default_hours(session: Session) -> InternshipHoursSettings:
    found = session.scalar(select(InternshipHoursSettings).where(InternshipHoursSettings.id == 1))
    return found or InternshipHoursSettings()
