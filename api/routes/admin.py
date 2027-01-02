"""Endpoints of the administrator only."""

from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.responses import Response
from sqlalchemy import select

from api import presenters
from api.database import DbSession
from api.routing import JSON, Paging
from api.schemas import admin as admin_schemas
from api.schemas import common as common_schemas
from api.security import CurrentUser, roles_allowed
from tirocinio_smart import models
from tirocinio_smart.services import admin as admin_services
from tirocinio_smart.services.common import app_settings as app_settings_services
from tirocinio_smart.services.common import catalog as catalog_services
from tirocinio_smart.services.common import lookups as lookups_services

# Every endpoint depends on roles_allowed(models.Role.ADMIN): see api.security.
router = APIRouter(prefix="/api")


@router.get("/users", dependencies=[roles_allowed(models.Role.ADMIN)])
def list_users(
    session: DbSession, query: Paging, role: models.Role | None = None
) -> common_schemas.Page[admin_schemas.ManagedUser]:
    return presenters.page(admin_services.list_users(session, role, query), presenters.managed_user)


@router.post("/users", status_code=201, dependencies=[roles_allowed(models.Role.ADMIN), JSON])
def create_user(
    session: DbSession, actor: CurrentUser, body: admin_schemas.NewUser
) -> admin_schemas.UserWithPassword:
    """A trainee comes with their profile."""
    profile = body.model_dump()
    person = {key: profile.pop(key) for key in ("email", "first_name", "last_name", "role")}
    user, credential = admin_services.create_user(session, actor, **person, profile=profile or None)
    return presenters.user_with_password(user, credential)


@router.post("/users/{user_id}/temporary-password", dependencies=[roles_allowed(models.Role.ADMIN)])
def reset_password(
    session: DbSession, actor: CurrentUser, user_id: str
) -> admin_schemas.UserWithPassword:
    user, credential = admin_services.reset_password(session, actor, user_id)
    return presenters.user_with_password(user, credential)


@router.post(
    "/users/{user_id}/deactivate",
    dependencies=[roles_allowed(models.Role.ADMIN), JSON],
    response_model=admin_schemas.ManagedUser,
    responses={204: {"description": "A host tutor never entered: the account is deleted"}},
)
def deactivate_user(
    session: DbSession, actor: CurrentUser, user_id: str, body: admin_schemas.Deactivation
) -> Any:
    user = admin_services.deactivate(
        session,
        actor,
        user_id,
        body.replacement_promoter_tutor_id,
        body.replacement_host_tutor_id,
    )
    return Response(status_code=204) if user is None else presenters.managed_user(user)


@router.post("/users/{user_id}/reactivate", dependencies=[roles_allowed(models.Role.ADMIN)])
def reactivate_user(
    session: DbSession, actor: CurrentUser, user_id: str
) -> admin_schemas.UserWithPassword:
    user, credential = admin_services.reactivate(session, actor, user_id)
    return presenters.user_with_password(user, credential)


@router.post(
    "/users/{user_id}/erase",
    status_code=204,
    response_class=Response,
    dependencies=[roles_allowed(models.Role.ADMIN), JSON],
)
def erase_trainee(
    session: DbSession, actor: CurrentUser, user_id: str, body: admin_schemas.Erasure
) -> None:
    """Deletes a trainee and all their data: it cannot be undone."""
    admin_services.erase_trainee(session, actor, user_id, body.confirm_email)


@router.put("/users/{user_id}/trainee-code", dependencies=[roles_allowed(models.Role.ADMIN), JSON])
def set_trainee_code(
    session: DbSession, actor: CurrentUser, user_id: str, body: admin_schemas.TraineeCode
) -> admin_schemas.ManagedUser:
    user = admin_services.set_trainee_code(session, actor, user_id, body.trainee_code)
    return presenters.managed_user(user)


@router.get("/host-organizations", dependencies=[roles_allowed(models.Role.ADMIN)])
def list_host_organizations(
    session: DbSession,
    query: Paging,
    agreement_status: Annotated[
        models.HostOrganization.AgreementStatus | None, Query(alias="agreementStatus")
    ] = None,
) -> common_schemas.Page[admin_schemas.HostOrganizationOutput]:
    return presenters.page(
        admin_services.list_host_organizations(session, agreement_status, query),
        presenters.host_organization,
    )


@router.post(
    "/host-organizations", status_code=201, dependencies=[roles_allowed(models.Role.ADMIN), JSON]
)
def create_host_organization(
    session: DbSession, actor: CurrentUser, body: admin_schemas.HostOrganizationInput
) -> admin_schemas.HostOrganizationWithPassword:
    data = body.model_dump(exclude={"tutor"})
    host_organization, credential = admin_services.create_host_organization(
        session, actor, data, body.tutor.model_dump()
    )
    return presenters.host_organization_with_password(host_organization, credential)


@router.put(
    "/host-organizations/{host_organization_id}/agreement",
    dependencies=[roles_allowed(models.Role.ADMIN), JSON],
)
def set_agreement(
    session: DbSession, actor: CurrentUser, host_organization_id: str, body: admin_schemas.Agreement
) -> admin_schemas.HostOrganizationOutput:
    host_organization = admin_services.set_agreement(
        session, actor, host_organization_id, body.status
    )
    return presenters.host_organization(host_organization)


@router.get(
    "/host-organizations/{host_organization_id}/tutors",
    dependencies=[roles_allowed(models.Role.ADMIN)],
)
def list_host_tutors(
    session: DbSession, host_organization_id: str
) -> list[admin_schemas.ManagedUser]:
    found = admin_services.list_host_tutors(session, host_organization_id)
    return [presenters.managed_user(user) for user in found]


@router.post(
    "/host-organizations/{host_organization_id}/tutors",
    status_code=201,
    dependencies=[roles_allowed(models.Role.ADMIN), JSON],
)
def add_host_tutor(
    session: DbSession, actor: CurrentUser, host_organization_id: str, body: admin_schemas.NewPerson
) -> admin_schemas.UserWithPassword:
    user, credential = admin_services.add_host_tutor(
        session, actor, host_organization_id, body.model_dump()
    )
    return presenters.user_with_password(user, credential)


@router.get(
    "/host-organizations/{host_organization_id}/pending-requests",
    dependencies=[roles_allowed(models.Role.ADMIN)],
)
def host_organization_pending_requests(
    session: DbSession, actor: CurrentUser, host_organization_id: str
) -> common_schemas.PendingRequests:
    """For the confirmation before an agreement is ended."""
    host_organization = lookups_services.get(
        session, admin_services.host_organizations(), host_organization_id
    )
    offers = select(models.Offer.id).where(
        models.Offer.host_organization_id == host_organization.id
    )
    of_organization = models.Internship.offer_id.in_(offers)
    count = catalog_services.pending_requests(session, actor, of_organization)
    return common_schemas.PendingRequests(count=count)


@router.get("/settings/app", dependencies=[roles_allowed(models.Role.ADMIN)])
def get_app_settings(session: DbSession) -> common_schemas.AppSettingsOutput:
    return presenters.app_settings(app_settings_services.current(session))


@router.put("/settings/app", dependencies=[roles_allowed(models.Role.ADMIN), JSON])
def set_app_settings(
    session: DbSession, actor: CurrentUser, body: admin_schemas.AppSettingsInput
) -> common_schemas.AppSettingsOutput:
    values = {**body.features.model_dump(), **body.rules.model_dump()}
    row = admin_services.set_app_settings(session, actor, body.version, values)
    return presenters.app_settings(row)


@router.put("/settings/internship-hours", dependencies=[roles_allowed(models.Role.ADMIN), JSON])
def set_default_hours(
    session: DbSession, actor: CurrentUser, body: common_schemas.HourDefaults
) -> common_schemas.HourDefaultsOutput:
    row = admin_services.set_default_hours(session, actor, body.hours)
    return common_schemas.HourDefaultsOutput.model_validate(row)


@router.post(
    "/internships/{internship_id}/interrupt", dependencies=[roles_allowed(models.Role.ADMIN), JSON]
)
def interrupt_internship(
    session: DbSession, actor: CurrentUser, internship_id: str, body: admin_schemas.Interruption
) -> common_schemas.InternshipOutput:
    found = admin_services.interrupt(session, actor, internship_id, body.reason)
    return presenters.internship(found)
