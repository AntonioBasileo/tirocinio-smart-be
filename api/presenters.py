"""From the rows of the model to the responses."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from api.schemas import admin as admin_schemas
from api.schemas import common as common_schemas
from tirocinio import models
from tirocinio.services.common import internships as internships_services
from tirocinio.services.common import lookups as lookups_services
from tirocinio.services.common import temporary_passwords


def page[T](found: lookups_services.Page, present: Callable[[Any], T]) -> common_schemas.Page[T]:
    return common_schemas.Page(
        items=[present(item) for item in found.items],
        page=found.page,
        size=found.size,
        total=found.total,
    )


def _company_id(row: models.User) -> UUID | None:
    company = getattr(row, "company", None) if row.role == models.Role.COMPANY else None
    return company.id if company else None


def user(row: models.User) -> common_schemas.User:
    return common_schemas.User(
        id=row.id,
        email=row.email,
        first_name=row.first_name,
        last_name=row.last_name,
        role=row.role,
        company_id=_company_id(row),
    )


def managed_user(row: models.User) -> admin_schemas.ManagedUser:
    profile = getattr(row, "student_profile", None) if row.role == models.Role.STUDENT else None
    return admin_schemas.ManagedUser(
        id=row.id,
        email=row.email,
        first_name=row.first_name,
        last_name=row.last_name,
        role=row.role,
        company_id=_company_id(row),
        status=row.status,
        student_number=profile.student_number if profile else None,
        must_change_password=row.must_change_password,
        temporary_password_expires_at=row.temporary_password_expires_at,
    )


def user_with_password(
    row: models.User, credential: temporary_passwords.Credential
) -> admin_schemas.UserWithPassword:
    return admin_schemas.UserWithPassword(
        user=managed_user(row),
        temporary_password=credential.password,
        expires_at=credential.expires_at,
    )


def person(row: models.User) -> common_schemas.PersonRef:
    return common_schemas.PersonRef(id=row.id, first_name=row.first_name, last_name=row.last_name)


def professor(row: models.User, with_email: bool) -> common_schemas.Professor:
    return common_schemas.Professor(
        id=row.id,
        first_name=row.first_name,
        last_name=row.last_name,
        email=row.email if with_email else None,
    )


def company(row: models.Company) -> admin_schemas.CompanyOutput:
    return admin_schemas.CompanyOutput(
        id=row.id,
        name=row.name,
        vat_number=row.vat_number,
        city=row.city,
        website=row.website,
        description=row.description,
        agreement_status=row.agreement_status,
        delegate=managed_user(row.delegate),
    )


def company_with_password(
    row: models.Company, credential: temporary_passwords.Credential
) -> admin_schemas.CompanyWithPassword:
    return admin_schemas.CompanyWithPassword(
        company=company(row),
        temporary_password=credential.password,
        expires_at=credential.expires_at,
    )


def _company_ref(row: models.Company) -> common_schemas.CompanyRef:
    return common_schemas.CompanyRef(id=row.id, name=row.name)


def offer(row: models.Offer) -> common_schemas.OfferOutput:
    return common_schemas.OfferOutput(
        id=row.id,
        company=_company_ref(row.company),
        title=row.title,
        description=row.description,
        degree_level=row.degree_level,
        required_hours=row.required_hours,
        hard_skills=row.hard_skills,
        soft_skills=row.soft_skills,
        location=row.location,
        status=row.status,
    )


def profile(row: models.StudentProfile) -> common_schemas.StudentProfileOutput:
    return common_schemas.StudentProfileOutput(
        id=row.user_id,
        first_name=row.user.first_name,
        last_name=row.user.last_name,
        email=row.user.email,
        student_number=row.student_number,
        degree_level=row.degree_level,
        hard_skills=row.hard_skills,
        soft_skills=row.soft_skills,
        professor=person(row.professor) if row.professor else None,
    )


def proposal(row: models.Proposal) -> common_schemas.ProposalOutput:
    return common_schemas.ProposalOutput(
        id=row.id,
        student=person(row.student),
        professor=person(row.professor),
        offer=offer(row.offer),
        message=row.message,
        created_at=row.created_at,
    )


def internship(row: models.Internship) -> common_schemas.InternshipOutput:
    """The row comes from tirocinio.services.common.internships, which adds the minutes."""
    return common_schemas.InternshipOutput(
        id=row.id,
        status=row.status,
        student=common_schemas.InternshipStudent(
            id=row.student.id,
            first_name=row.student.first_name,
            last_name=row.student.last_name,
            email=row.student.email,
        ),
        professor=person(row.professor),
        offer=common_schemas.InternshipOffer(
            id=row.offer.id, title=row.offer.title, degree_level=row.offer.degree_level
        ),
        company=_company_ref(row.offer.company),
        required_hours=row.required_hours,
        logged_minutes=row.logged_minutes,
        approved_minutes=row.approved_minutes,
        requested_at=row.requested_at,
        started_at=row.started_at,
        completed_at=row.completed_at,
        rejection_reason=row.rejection_reason,
        rejected_by=row.rejected_by or None,
        interrupted_at=row.interrupted_at,
        interruption_reason=row.interruption_reason,
    )


def entry(row: models.RegisterEntry) -> common_schemas.Entry:
    author = row.created_by
    return common_schemas.Entry(
        id=row.id,
        version=row.version,
        date=row.date,
        start_time=row.start_time.strftime("%H:%M"),
        end_time=row.end_time.strftime("%H:%M"),
        activity=row.activity,
        minutes=row.minutes,
        status=row.status,
        rejection_reason=row.rejection_reason,
        created_by=common_schemas.EntryAuthor(
            id=author.id,
            first_name=author.first_name,
            last_name=author.last_name,
            role=author.role,
        ),
        approved_at=row.approved_at,
    )


def register(
    row: models.Internship, entries: list[models.RegisterEntry]
) -> common_schemas.Register:
    final = None
    if row.status == models.Internship.Status.COMPLETED and row.completed_at:
        final = common_schemas.FinalApprovalOutput(
            approved_at=row.completed_at, professor_id=row.professor_id
        )
    return common_schemas.Register(
        internship_id=row.id,
        required_minutes=row.required_hours * 60,
        logged_minutes=sum(e.minutes for e in entries if e.status in internships_services.COUNTED),
        approved_minutes=sum(
            e.minutes for e in entries if e.status == models.RegisterEntry.Status.APPROVED
        ),
        final_approval=final,
        entries=[entry(e) for e in entries],
    )


def notification(row: models.Notification) -> common_schemas.NotificationOutput:
    about_company = row.company or (row.offer.company if row.offer else None)
    return common_schemas.NotificationOutput(
        id=row.id,
        type=row.type,
        internship_id=row.internship_id,
        offer_title=row.offer.title if row.offer else None,
        company_name=about_company.name if about_company else None,
        professor=person(row.professor) if row.professor else None,
        administrator=person(row.administrator) if row.administrator else None,
        actor=person(row.actor) if row.actor else None,
        created_at=row.created_at,
        read_at=row.read_at,
    )


def feedback(row: models.Feedback) -> common_schemas.FeedbackOutput:
    return common_schemas.FeedbackOutput(
        id=row.id,
        text=row.text,
        created_at=row.created_at,
        author=common_schemas.Author(
            first_name=row.author.first_name, last_name=row.author.last_name
        ),
    )
