"""From the rows of the model to the responses."""

from collections.abc import Callable
from typing import Any

from api.schemas import admin as admin_schemas
from api.schemas import common as common_schemas
from tirocinio_smart import models
from tirocinio_smart.services.common import internships as internships_services
from tirocinio_smart.services.common import lookups as lookups_services
from tirocinio_smart.services.common import temporary_passwords


def page[T](found: lookups_services.Page, present: Callable[[Any], T]) -> common_schemas.Page[T]:
    return common_schemas.Page(
        items=[present(item) for item in found.items],
        page=found.page,
        size=found.size,
        total=found.total,
    )


def user(row: models.User) -> common_schemas.User:
    return common_schemas.User(
        id=row.id,
        email=row.email,
        first_name=row.first_name,
        last_name=row.last_name,
        role=row.role,
        host_organization_id=row.host_organization_id,
    )


def managed_user(row: models.User) -> admin_schemas.ManagedUser:
    profile = getattr(row, "trainee_profile", None) if row.role == models.Role.TRAINEE else None
    return admin_schemas.ManagedUser(
        id=row.id,
        email=row.email,
        first_name=row.first_name,
        last_name=row.last_name,
        role=row.role,
        host_organization_id=row.host_organization_id,
        status=row.status,
        host_organization_name=row.host_organization.name if row.host_organization else None,
        trainee_code=profile.trainee_code if profile else None,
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


def app_config(row: models.AppSettings) -> common_schemas.AppConfig:
    return common_schemas.AppConfig(
        features=common_schemas.Features.model_validate(row),
        rules=common_schemas.Rules.model_validate(row),
    )


def app_settings(row: models.AppSettings) -> common_schemas.AppSettingsOutput:
    config = app_config(row)
    return common_schemas.AppSettingsOutput(
        version=row.version, features=config.features, rules=config.rules
    )


def person(row: models.User) -> common_schemas.PersonRef:
    return common_schemas.PersonRef(id=row.id, first_name=row.first_name, last_name=row.last_name)


def promoter_tutor(row: models.User, with_email: bool) -> common_schemas.PromoterTutor:
    return common_schemas.PromoterTutor(
        id=row.id,
        first_name=row.first_name,
        last_name=row.last_name,
        email=row.email if with_email else None,
    )


def host_organization(row: models.HostOrganization) -> admin_schemas.HostOrganizationOutput:
    return admin_schemas.HostOrganizationOutput(
        id=row.id,
        name=row.name,
        vat_number=row.vat_number,
        city=row.city,
        website=row.website,
        description=row.description,
        agreement_status=row.agreement_status,
    )


def host_organization_with_password(
    row: models.HostOrganization, credential: temporary_passwords.Credential
) -> admin_schemas.HostOrganizationWithPassword:
    return admin_schemas.HostOrganizationWithPassword(
        host_organization=host_organization(row),
        temporary_password=credential.password,
        expires_at=credential.expires_at,
    )


def _host_organization_ref(row: models.HostOrganization) -> common_schemas.HostOrganizationRef:
    return common_schemas.HostOrganizationRef(id=row.id, name=row.name)


def offer(row: models.Offer) -> common_schemas.OfferOutput:
    return common_schemas.OfferOutput(
        id=row.id,
        host_organization=_host_organization_ref(row.host_organization),
        host_tutor=person(row.host_tutor),
        title=row.title,
        description=row.description,
        required_hours=row.required_hours,
        hard_skills=row.hard_skills,
        soft_skills=row.soft_skills,
        location=row.location,
        status=row.status,
    )


def profile(row: models.TraineeProfile) -> common_schemas.TraineeProfileOutput:
    return common_schemas.TraineeProfileOutput(
        id=row.user_id,
        first_name=row.user.first_name,
        last_name=row.user.last_name,
        email=row.user.email,
        trainee_code=row.trainee_code,
        hard_skills=row.hard_skills,
        soft_skills=row.soft_skills,
        promoter_tutor=person(row.promoter_tutor) if row.promoter_tutor else None,
    )


def proposal(row: models.Proposal) -> common_schemas.ProposalOutput:
    return common_schemas.ProposalOutput(
        id=row.id,
        trainee=person(row.trainee),
        promoter_tutor=person(row.promoter_tutor),
        offer=offer(row.offer),
        message=row.message,
        created_at=row.created_at,
    )


def internship(row: models.Internship) -> common_schemas.InternshipOutput:
    """The row comes from tirocinio_smart.services.common.internships, which adds the minutes."""
    return common_schemas.InternshipOutput(
        id=row.id,
        status=row.status,
        trainee=common_schemas.InternshipTrainee(
            id=row.trainee.id,
            first_name=row.trainee.first_name,
            last_name=row.trainee.last_name,
            email=row.trainee.email,
        ),
        promoter_tutor=person(row.promoter_tutor),
        host_tutor=person(row.offer.host_tutor),
        offer=common_schemas.InternshipOffer(id=row.offer.id, title=row.offer.title),
        host_organization=_host_organization_ref(row.offer.host_organization),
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
            approved_at=row.completed_at, promoter_tutor_id=row.promoter_tutor_id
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
    about_host_organization = row.host_organization or (
        row.offer.host_organization if row.offer else None
    )
    return common_schemas.NotificationOutput(
        id=row.id,
        type=row.type,
        internship_id=row.internship_id,
        offer_title=row.offer.title if row.offer else None,
        host_organization_name=about_host_organization.name if about_host_organization else None,
        promoter_tutor=person(row.promoter_tutor) if row.promoter_tutor else None,
        host_tutor=person(row.host_tutor) if row.host_tutor else None,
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
