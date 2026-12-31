"""Operations of the professor only.

Rows are locked in this order: users, company, offer, student profile, internship. A delegate
and the replacement of a delegate lock the company before the delegate.
"""

from uuid import UUID

from django.db import transaction
from django.utils import timezone

from tirocinio.models import Internship, Proposal, RegisterEntry, StudentProfile, User
from tirocinio.rules import RuleViolation, is_register_approvable
from tirocinio.services.common import internships, lookups, register

STUDENT_SORT = {"lastName": "user__last_name", "firstName": "user__first_name"}


def list_students(
    professor: User, query: lookups.PageQuery, degree_level: str | None
) -> lookups.Page[StudentProfile]:
    found = StudentProfile.objects.select_related("user", "professor").filter(professor=professor)
    if degree_level:
        found = found.filter(degree_level=degree_level)
    found = lookups.search(
        found, query.q, ("user__first_name", "user__last_name", "student_number")
    )
    return lookups.page_of(found, query, STUDENT_SORT, ("user__last_name", "user__first_name"))


@transaction.atomic
def propose(professor: User, student_id: UUID, offer_id: UUID, message: str | None) -> Proposal:
    profile = lookups.followed_student(professor, str(student_id))
    offer = internships.available_offer(offer_id, profile.degree_level)
    # Again, and locked: the professor may have been replaced meanwhile.
    StudentProfile.objects.select_for_update().get(pk=profile.pk, professor=professor)
    proposal = Proposal.objects.create(
        student=profile.user, professor=professor, offer=offer, message=message
    )
    return internships.proposals_with_details().get(pk=proposal.pk)


@transaction.atomic
def approve_register(professor: User, internship_id: str, approved_minutes: int) -> None:
    """Completes the internship, if the professor has seen the current total."""
    internship = register.writable(professor, internship_id)
    entries = list(internship.entries.all())
    approved = sum(e.minutes for e in entries if e.status == RegisterEntry.Status.APPROVED)
    statuses = [entry.status for entry in entries]
    if not is_register_approvable(statuses, approved, internship.required_hours * 60):
        raise RuleViolation("REGISTER_NOT_APPROVABLE")
    if approved != approved_minutes:
        raise RuleViolation("REGISTER_CHANGED")
    internship.status = Internship.Status.COMPLETED
    internship.completed_at = timezone.now()
    internship.professor = professor
    internship.save()
