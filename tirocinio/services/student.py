"""Operations of the student only.

Rows are locked in this order: users, company, offer, student profile, internship. A delegate
and the replacement of a delegate lock the company before the delegate.
"""

from uuid import UUID

from django.db import IntegrityError, transaction

from tirocinio.models import Internship, StudentProfile, User
from tirocinio.rules import RuleViolation, clean_skills
from tirocinio.services.common import catalog, internships


def profile_of(student: User) -> StudentProfile:
    return StudentProfile.objects.select_related("user", "professor").get(user=student)


@transaction.atomic
def update_profile(
    student: User, professor_id: UUID | None, hard_skills: list[str], soft_skills: list[str]
) -> StudentProfile:
    # The chosen professor first: a deactivation cannot happen in the meantime.
    chosen = list(internships.professors().select_for_update().filter(pk=professor_id))
    profile = StudentProfile.objects.select_for_update().get(user=student)
    if professor_id != profile.professor_id:
        if Internship.objects.filter(student=student, status__in=Internship.OPEN_STATUSES).exists():
            raise RuleViolation("PROFESSOR_LOCKED")
        if professor_id is not None and not chosen:
            raise RuleViolation("VALIDATION_ERROR", "professorId")
        profile.professor_id = professor_id
    profile.hard_skills = clean_skills(hard_skills)
    profile.soft_skills = clean_skills(soft_skills)
    profile.save(update_fields=["professor", "hard_skills", "soft_skills"])
    return profile_of(student)


@transaction.atomic
def request_internship(student: User, offer_id: UUID) -> Internship:
    profile = StudentProfile.objects.filter(user=student).first()
    if not profile or not profile.professor_id:
        raise RuleViolation("PROFESSOR_REQUIRED")
    # Locked first, in the same order as a deactivation.
    chosen = list(internships.professors().select_for_update().filter(pk=profile.professor_id))
    offer = internships.available_offer(offer_id, profile.degree_level)
    profile = StudentProfile.objects.select_for_update().get(user=student)
    if not chosen or profile.professor_id != chosen[0].pk:
        raise RuleViolation("PROFESSOR_REQUIRED")
    if Internship.objects.filter(student=student, status__in=Internship.OPEN_STATUSES).exists():
        raise RuleViolation("INTERNSHIP_ALREADY_OPEN")
    try:
        with transaction.atomic():
            created = Internship.objects.create(
                student=student,
                professor_id=profile.professor_id,
                offer=offer,
                required_hours=offer.required_hours,
            )
    except IntegrityError:
        raise RuleViolation("INTERNSHIP_ALREADY_OPEN") from None
    return internships.internship(student, str(created.pk))


@transaction.atomic
def cancel(student: User, internship_id: str) -> Internship:
    found = internships.lock_internship(student, internship_id)
    if found.status not in catalog.PENDING:
        raise RuleViolation("INTERNSHIP_STATE_INVALID")
    found.status = Internship.Status.CANCELLED
    found.save()
    return internships.internship(student, internship_id)
