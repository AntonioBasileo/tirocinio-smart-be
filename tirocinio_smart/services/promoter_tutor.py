"""Operations of the promoter tutor only.

Rows are locked in this order: administrators, host organization, offer, any other user,
trainee profile, internship. A notification locks the row of its recipient and of whoever it
names: whoever holds an organization may be waiting for them.
"""

from uuid import UUID

from django.db import transaction
from django.utils import timezone

from tirocinio_smart.models import Internship, Proposal, RegisterEntry, TraineeProfile, User
from tirocinio_smart.rules import RuleViolation, is_register_approvable
from tirocinio_smart.services.common import app_settings, internships, lookups, register

TRAINEE_SORT = {"lastName": "user__last_name", "firstName": "user__first_name"}


def list_trainees(promoter_tutor: User, query: lookups.PageQuery) -> lookups.Page[TraineeProfile]:
    found = TraineeProfile.objects.select_related("user", "promoter_tutor").filter(
        promoter_tutor=promoter_tutor
    )
    found = lookups.search(found, query.q, ("user__first_name", "user__last_name", "trainee_code"))
    return lookups.page_of(found, query, TRAINEE_SORT, ("user__last_name", "user__first_name"))


@transaction.atomic
def propose(
    promoter_tutor: User, trainee_id: UUID, offer_id: UUID, message: str | None
) -> Proposal:
    app_settings.require_feature("proposals")
    profile = lookups.followed_trainee(promoter_tutor, str(trainee_id))
    offer = internships.available_offer(offer_id)
    # Again, and locked: the promoter tutor may have been replaced meanwhile.
    TraineeProfile.objects.select_for_update().get(pk=profile.pk, promoter_tutor=promoter_tutor)
    proposal = Proposal.objects.create(
        trainee=profile.user, promoter_tutor=promoter_tutor, offer=offer, message=message
    )
    return internships.proposals_with_details().get(pk=proposal.pk)


@transaction.atomic
def approve_register(promoter_tutor: User, internship_id: str, approved_minutes: int) -> None:
    """Completes the internship, if the promoter tutor has seen the current total."""
    internship = register.writable(promoter_tutor, internship_id)
    entries = list(internship.entries.all())
    approved = sum(e.minutes for e in entries if e.status == RegisterEntry.Status.APPROVED)
    statuses = [entry.status for entry in entries]
    if not is_register_approvable(statuses, approved, internship.required_hours * 60):
        raise RuleViolation("REGISTER_NOT_APPROVABLE")
    if approved != approved_minutes:
        raise RuleViolation("REGISTER_CHANGED")
    internship.status = Internship.Status.COMPLETED
    internship.completed_at = timezone.now()
    internship.promoter_tutor = promoter_tutor
    internship.save()
