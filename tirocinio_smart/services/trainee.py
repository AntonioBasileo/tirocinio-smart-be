"""Operations of the trainee only.

Rows are locked in this order: administrators, host organization, offer, any other user,
trainee profile, internship. A notification locks the row of its recipient and of whoever it
names: whoever holds an organization may be waiting for them.
"""

from uuid import UUID

from django.db import IntegrityError, transaction

from tirocinio_smart.models import Internship, TraineeProfile, User
from tirocinio_smart.rules import RuleViolation, clean_skills
from tirocinio_smart.services.common import catalog, internships


def profile_of(trainee: User) -> TraineeProfile:
    return TraineeProfile.objects.select_related("user", "promoter_tutor").get(user=trainee)


@transaction.atomic
def update_profile(
    trainee: User, promoter_tutor_id: UUID | None, hard_skills: list[str], soft_skills: list[str]
) -> TraineeProfile:
    # The chosen promoter tutor first: a deactivation cannot happen in the meantime.
    chosen = list(internships.promoter_tutors().select_for_update().filter(pk=promoter_tutor_id))
    profile = TraineeProfile.objects.select_for_update().get(user=trainee)
    if promoter_tutor_id != profile.promoter_tutor_id:
        if Internship.objects.filter(trainee=trainee, status__in=Internship.OPEN_STATUSES).exists():
            raise RuleViolation("PROMOTER_TUTOR_LOCKED")
        if promoter_tutor_id is not None and not chosen:
            raise RuleViolation("VALIDATION_ERROR", "promoterTutorId")
        profile.promoter_tutor_id = promoter_tutor_id
    profile.hard_skills = clean_skills(hard_skills)
    profile.soft_skills = clean_skills(soft_skills)
    profile.save(update_fields=["promoter_tutor", "hard_skills", "soft_skills"])
    return profile_of(trainee)


@transaction.atomic
def request_internship(trainee: User, offer_id: UUID) -> Internship:
    profile = TraineeProfile.objects.filter(user=trainee).first()
    if not profile or not profile.promoter_tutor_id:
        raise RuleViolation("PROMOTER_TUTOR_REQUIRED")
    # The organization and the offer before the promoter tutor: who hands offers over holds the
    # organization while notifying the promoter tutors, which locks their rows.
    offer = internships.available_offer(offer_id)
    # Locked, so that it cannot be deactivated while the request is sent to it.
    chosen = list(
        internships.promoter_tutors().select_for_update().filter(pk=profile.promoter_tutor_id)
    )
    profile = TraineeProfile.objects.select_for_update().get(user=trainee)
    if not chosen or profile.promoter_tutor_id != chosen[0].pk:
        raise RuleViolation("PROMOTER_TUTOR_REQUIRED")
    if Internship.objects.filter(trainee=trainee, status__in=Internship.OPEN_STATUSES).exists():
        raise RuleViolation("INTERNSHIP_ALREADY_OPEN")
    try:
        with transaction.atomic():
            created = Internship.objects.create(
                trainee=trainee,
                promoter_tutor_id=profile.promoter_tutor_id,
                offer=offer,
                required_hours=offer.required_hours,
            )
    except IntegrityError:
        raise RuleViolation("INTERNSHIP_ALREADY_OPEN") from None
    return internships.internship(trainee, str(created.pk))


@transaction.atomic
def cancel(trainee: User, internship_id: str) -> Internship:
    found = internships.lock_internship(trainee, internship_id)
    if found.status not in catalog.PENDING:
        raise RuleViolation("INTERNSHIP_STATE_INVALID")
    found.status = Internship.Status.CANCELLED
    found.save()
    return internships.internship(trainee, internship_id)
