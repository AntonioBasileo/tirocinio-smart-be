"""Operations of the promoter tutor only.

Rows are locked in this order: administrators, host organization, offer, any other user,
trainee profile, internship. A notification locks the row of its recipient and of whoever it
names: whoever holds an organization may be waiting for them.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, contains_eager, joinedload

from tirocinio_smart import clock
from tirocinio_smart.db import one, transactional
from tirocinio_smart.models import (
    Internship,
    Proposal,
    RegisterEntry,
    TraineeProfile,
    User,
)
from tirocinio_smart.rules import RuleViolation, is_register_approvable
from tirocinio_smart.services.common import app_settings, internships, lookups, register

TRAINEE_SORT = {"lastName": User.last_name, "firstName": User.first_name}


def list_trainees(
    session: Session, promoter_tutor: User, query: lookups.PageQuery
) -> lookups.Page[TraineeProfile]:
    found = (
        select(TraineeProfile)
        .join(TraineeProfile.user)
        .options(contains_eager(TraineeProfile.user), joinedload(TraineeProfile.promoter_tutor))
        .where(TraineeProfile.promoter_tutor_id == promoter_tutor.id)
    )
    # The columns of the user joined above.
    fields = (User.first_name, User.last_name, TraineeProfile.trainee_code)
    found = lookups.search(found, query.q, fields)
    default = (User.last_name, User.first_name)
    return lookups.page_of(session, found, query, TRAINEE_SORT, default)


@transactional
def propose(
    session: Session,
    promoter_tutor: User,
    trainee_id: UUID,
    offer_id: UUID,
    message: str | None,
) -> Proposal:
    app_settings.require_feature(session, "proposals")
    profile = lookups.followed_trainee(session, promoter_tutor, str(trainee_id))
    offer = internships.available_offer(session, offer_id)
    # Again, and locked: the promoter tutor may have been replaced meanwhile.
    one(
        session,
        select(TraineeProfile.user_id)
        .where(
            TraineeProfile.user_id == profile.user_id,
            TraineeProfile.promoter_tutor_id == promoter_tutor.id,
        )
        .with_for_update(),
    )
    proposal = Proposal(
        trainee_id=profile.user_id,
        promoter_tutor_id=promoter_tutor.id,
        offer_id=offer.id,
        message=message,
    )
    session.add(proposal)
    session.flush()
    return one(session, internships.proposals_with_details().where(Proposal.id == proposal.id))


@transactional
def approve_register(
    session: Session, promoter_tutor: User, internship_id: str, approved_minutes: int
) -> None:
    """Completes the internship, if the promoter tutor has seen the current total."""
    internship = register.writable(session, promoter_tutor, internship_id)
    entries = list(
        session.scalars(select(RegisterEntry).where(RegisterEntry.internship_id == internship.id))
    )
    approved = sum(e.minutes for e in entries if e.status == RegisterEntry.Status.APPROVED)
    statuses = [entry.status for entry in entries]
    if not is_register_approvable(statuses, approved, internship.required_hours * 60):
        raise RuleViolation("REGISTER_NOT_APPROVABLE")
    if approved != approved_minutes:
        raise RuleViolation("REGISTER_CHANGED")
    internship.status = Internship.Status.COMPLETED
    internship.completed_at = clock.now()
    internship.promoter_tutor = promoter_tutor
