"""Promoter tutors, proposals and the states of an internship.

Rows are locked in this order: administrators, host organization, offer, any other user,
trainee profile, internship. A notification locks the row of its recipient and of whoever it
names: whoever holds an organization may be waiting for them.
"""

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import Select, case, func, select
from sqlalchemy.orm import Session, joinedload

from tirocinio_smart import clock
from tirocinio_smart.db import NotFound, one, transactional
from tirocinio_smart.models import (
    HostOrganization,
    Internship,
    Offer,
    Proposal,
    RegisterEntry,
    Role,
    TraineeProfile,
    User,
)
from tirocinio_smart.rules import RuleViolation
from tirocinio_smart.services.common import app_settings, catalog, lookups

INTERNSHIP_SORT = {"requestedAt": Internship.requested_at, "status": Internship.status}


COUNTED = (RegisterEntry.Status.PENDING, RegisterEntry.Status.APPROVED)


def promoter_tutors_query() -> Select[tuple[User]]:
    return (
        select(User)
        .where(User.role == Role.PROMOTER_TUTOR, User.status == User.Status.ACTIVE)
        .order_by(User.last_name, User.first_name, User.id)
    )


def promoter_tutors(session: Session) -> list[User]:
    return list(session.scalars(promoter_tutors_query()))


def lock_promoter_tutor(session: Session, user_id: UUID | None) -> User | None:
    """The active promoter tutor with this id, locked, or None."""
    return session.scalar(promoter_tutors_query().where(User.id == user_id).with_for_update())


def proposals_with_details() -> Select[tuple[Proposal]]:
    return select(Proposal).options(
        joinedload(Proposal.trainee),
        joinedload(Proposal.promoter_tutor),
        joinedload(Proposal.offer).joinedload(Offer.host_organization),
        joinedload(Proposal.offer).joinedload(Offer.host_tutor),
    )


def list_proposals(session: Session, user: User, trainee_id: str | None) -> list[Proposal]:
    """Received by a trainee, or sent by a promoter tutor, also to trainees who have another one
    now."""
    app_settings.require_feature(session, "proposals")
    own = Proposal.trainee_id if user.role == Role.TRAINEE else Proposal.promoter_tutor_id
    found = proposals_with_details().where(own == user.id)
    if trainee_id is not None:  # It only narrows.
        try:
            found = found.where(Proposal.trainee_id == UUID(trainee_id))
        except ValueError:
            return []
    return list(session.scalars(found.order_by(Proposal.created_at.desc(), Proposal.id)))


def available_offer(session: Session, offer_id: UUID) -> Offer:
    """Locked. An unknown offer answers as one that is not available."""
    try:
        offer = catalog.lock_offer(session, offer_id)
    except NotFound:
        raise RuleViolation("OFFER_NOT_AVAILABLE") from None
    if not catalog.is_available(offer):
        raise RuleViolation("OFFER_NOT_AVAILABLE")
    return offer


def _details(found: Select[tuple[Internship]]) -> Select[tuple[Internship]]:
    return found.options(
        joinedload(Internship.trainee),
        joinedload(Internship.promoter_tutor),
        joinedload(Internship.offer).joinedload(Offer.host_organization),
        joinedload(Internship.offer).joinedload(Offer.host_tutor),
    )


def with_minutes(session: Session, found: Iterable[Internship]) -> list[Internship]:
    """Adds `logged_minutes` and `approved_minutes`, with one query for all."""
    found = list(found)
    approved = case((RegisterEntry.status == RegisterEntry.Status.APPROVED, RegisterEntry.minutes))
    logged = case((RegisterEntry.status.in_(COUNTED), RegisterEntry.minutes))
    rows = session.execute(
        select(RegisterEntry.internship_id, func.sum(logged), func.sum(approved))
        .where(RegisterEntry.internship_id.in_([internship.id for internship in found]))
        .group_by(RegisterEntry.internship_id)
    )
    totals = {row[0]: row[1:] for row in rows}
    for internship in found:
        sums = totals.get(internship.id, (0, 0))
        # MySQL returns the sums as decimals.
        internship.logged_minutes = int(sums[0] or 0)
        internship.approved_minutes = int(sums[1] or 0)
    return found


def list_internships(
    session: Session, user: User, query: lookups.PageQuery, statuses: list[str] | None
) -> lookups.Page[Internship]:
    found = _details(lookups.visible_internships(user))
    if statuses:
        found = found.where(Internship.status.in_(statuses))
    fields = [
        (Internship.trainee, User.first_name),
        (Internship.trainee, User.last_name),
        (Internship.offer, Offer.title),
        (Internship.offer, Offer.host_organization, HostOrganization.name),
    ]
    # A host tutor never receives the trainee code, and must not guess it by searching.
    if user.role != Role.HOST_TUTOR:
        fields.append((Internship.trainee, User.trainee_profile, TraineeProfile.trainee_code))
    found = lookups.search(found, query.q, fields)
    default = (Internship.requested_at.desc(),)
    page = lookups.page_of(session, found, query, INTERNSHIP_SORT, default)
    with_minutes(session, page.items)
    return page


def internship(session: Session, user: User, internship_id: str) -> Internship:
    found = lookups.get(session, _details(lookups.visible_internships(user)), internship_id)
    return with_minutes(session, [found])[0]


def lock_internship(session: Session, user: User, internship_id: str) -> Internship:
    """One the user may see, locked until the end of the transaction."""
    visible = lookups.get(session, lookups.visible_internships(user), internship_id)
    if user.role == Role.HOST_TUTOR:
        # Held until the end, so that the offers cannot be handed over while writing.
        catalog.lock_organization(session, user.host_organization_id)
    one(session, select(Internship.id).where(Internship.id == visible.id).with_for_update())
    # Checked again now that the locks are held: whoever waited for a hand-over sees it done.
    return lookups.get(session, lookups.visible_internships(user), visible.pk)


def _decision(session: Session, user: User, internship_id: str) -> Internship:
    """Locked, and at the step of who is deciding."""
    offer_id = lookups.get(session, lookups.visible_internships(user), internship_id).offer_id
    offer = catalog.lock_offer(session, offer_id)
    found = lock_internship(session, user, internship_id)
    step = (
        Internship.Status.PENDING_HOST
        if user.role == Role.HOST_TUTOR
        else Internship.Status.PENDING_PROMOTER
    )
    if found.status != step:
        raise RuleViolation("INTERNSHIP_STATE_INVALID")
    found.offer = offer
    return found


@transactional
def approve(session: Session, user: User, internship_id: str) -> Internship:
    found = _decision(session, user, internship_id)
    # Never approved with a closed offer or without an agreement.
    if not catalog.is_available(found.offer):
        raise RuleViolation("OFFER_NOT_AVAILABLE")
    if user.role == Role.HOST_TUTOR:
        found.status = Internship.Status.PENDING_PROMOTER
    else:  # The activation, by who promotes the internship now.
        found.status = Internship.Status.ACTIVE
        found.promoter_tutor = user
        found.started_at = clock.now()
    session.flush()
    return internship(session, user, internship_id)


@transactional
def reject(session: Session, user: User, internship_id: str, reason: str) -> Internship:
    found = _decision(session, user, internship_id)
    found.status = Internship.Status.REJECTED
    found.rejected_by = (
        Internship.RejectedBy.PROMOTER
        if user.role == Role.PROMOTER_TUTOR
        else Internship.RejectedBy.HOST
    )
    found.rejection_reason = reason
    session.flush()
    return internship(session, user, internship_id)
