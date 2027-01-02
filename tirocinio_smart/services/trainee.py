"""Operations of the trainee only.

Rows are locked in this order: administrators, host organization, offer, any other user,
trainee profile, internship. A notification locks the row of its recipient and of whoever it
names: whoever holds an organization may be waiting for them.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from tirocinio_smart.db import one, transactional
from tirocinio_smart.models import Internship, TraineeProfile, User
from tirocinio_smart.rules import RuleViolation, clean_skills
from tirocinio_smart.services.common import catalog, internships


def profile_of(session: Session, trainee: User) -> TraineeProfile:
    found = (
        select(TraineeProfile)
        .options(joinedload(TraineeProfile.user), joinedload(TraineeProfile.promoter_tutor))
        .where(TraineeProfile.user_id == trainee.id)
    )
    return one(session, found)


def _lock_profile(session: Session, trainee: User) -> TraineeProfile:
    found = select(TraineeProfile).where(TraineeProfile.user_id == trainee.id)
    return one(session, found.with_for_update())


def _has_open_internship(session: Session, trainee: User) -> bool:
    found = select(Internship.id).where(
        Internship.trainee_id == trainee.id, Internship.status.in_(Internship.OPEN_STATUSES)
    )
    return session.scalar(found.limit(1)) is not None


@transactional
def update_profile(
    session: Session,
    trainee: User,
    promoter_tutor_id: UUID | None,
    hard_skills: list[str],
    soft_skills: list[str],
) -> TraineeProfile:
    # The chosen promoter tutor first: a deactivation cannot happen in the meantime.
    chosen = internships.lock_promoter_tutor(session, promoter_tutor_id)
    profile = _lock_profile(session, trainee)
    if promoter_tutor_id != profile.promoter_tutor_id:
        if _has_open_internship(session, trainee):
            raise RuleViolation("PROMOTER_TUTOR_LOCKED")
        if promoter_tutor_id is not None and chosen is None:
            raise RuleViolation("VALIDATION_ERROR", "promoterTutorId")
        profile.promoter_tutor_id = promoter_tutor_id
    profile.hard_skills = clean_skills(hard_skills)
    profile.soft_skills = clean_skills(soft_skills)
    session.flush()
    return profile_of(session, trainee)


@transactional
def request_internship(session: Session, trainee: User, offer_id: UUID) -> Internship:
    profile = session.scalar(select(TraineeProfile).where(TraineeProfile.user_id == trainee.id))
    if not profile or not profile.promoter_tutor_id:
        raise RuleViolation("PROMOTER_TUTOR_REQUIRED")
    # The organization and the offer before the promoter tutor: who hands offers over holds the
    # organization while notifying the promoter tutors, which locks their rows.
    offer = internships.available_offer(session, offer_id)
    # Locked, so that it cannot be deactivated while the request is sent to it.
    chosen = internships.lock_promoter_tutor(session, profile.promoter_tutor_id)
    profile = _lock_profile(session, trainee)
    if chosen is None or profile.promoter_tutor_id != chosen.pk:
        raise RuleViolation("PROMOTER_TUTOR_REQUIRED")
    if _has_open_internship(session, trainee):
        raise RuleViolation("INTERNSHIP_ALREADY_OPEN")
    created = Internship(
        trainee_id=trainee.id,
        promoter_tutor_id=profile.promoter_tutor_id,
        offer_id=offer.id,
        required_hours=offer.required_hours,
    )
    try:
        with session.begin_nested():
            session.add(created)
    except IntegrityError:
        raise RuleViolation("INTERNSHIP_ALREADY_OPEN") from None
    return internships.internship(session, trainee, str(created.pk))


@transactional
def cancel(session: Session, trainee: User, internship_id: str) -> Internship:
    found = internships.lock_internship(session, trainee, internship_id)
    if found.status not in catalog.PENDING:
        raise RuleViolation("INTERNSHIP_STATE_INVALID")
    found.status = Internship.Status.CANCELLED
    session.flush()
    return internships.internship(session, trainee, internship_id)
