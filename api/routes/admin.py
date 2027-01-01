"""Endpoints of the administrator only."""

from typing import Annotated

from fastapi import Query, Request
from fastapi.responses import Response

from api import presenters
from api.routing import JSON, Paging, protected_router
from api.schemas import admin as admin_schemas
from api.schemas import common as common_schemas
from api.security import roles_allowed
from tirocinio import models
from tirocinio.services import admin as admin_services
from tirocinio.services.common import catalog as catalog_services
from tirocinio.services.common import lookups as lookups_services

# Every endpoint declares roles_allowed(models.Role.ADMIN): see api.security.
router = protected_router()


@router.get("/users")
@roles_allowed(models.Role.ADMIN)
def list_users(
    query: Paging, role: models.Role | None = None
) -> common_schemas.Page[admin_schemas.ManagedUser]:
    return presenters.page(admin_services.list_users(role, query), presenters.managed_user)


@router.post("/users", status_code=201, dependencies=[JSON])
@roles_allowed(models.Role.ADMIN)
def create_user(request: Request, body: admin_schemas.NewUser) -> admin_schemas.UserWithPassword:
    """A student comes with their profile."""
    profile = body.model_dump()
    person = {key: profile.pop(key) for key in ("email", "first_name", "last_name", "role")}
    user, credential = admin_services.create_user(
        request.state.user, **person, profile=profile or None
    )
    return presenters.user_with_password(user, credential)


@router.post("/users/{user_id}/temporary-password")
@roles_allowed(models.Role.ADMIN)
def reset_password(request: Request, user_id: str) -> admin_schemas.UserWithPassword:
    user, credential = admin_services.reset_password(request.state.user, user_id)
    return presenters.user_with_password(user, credential)


@router.post("/users/{user_id}/deactivate", dependencies=[JSON])
@roles_allowed(models.Role.ADMIN)
def deactivate_user(
    request: Request, user_id: str, body: admin_schemas.Deactivation
) -> admin_schemas.ManagedUser:
    user = admin_services.deactivate(request.state.user, user_id, body.replacement_professor_id)
    return presenters.managed_user(user)


@router.post("/users/{user_id}/reactivate")
@roles_allowed(models.Role.ADMIN)
def reactivate_user(request: Request, user_id: str) -> admin_schemas.UserWithPassword:
    user, credential = admin_services.reactivate(request.state.user, user_id)
    return presenters.user_with_password(user, credential)


@router.post(
    "/users/{user_id}/erase",
    status_code=204,
    response_class=Response,
    dependencies=[JSON],
)
@roles_allowed(models.Role.ADMIN)
def erase_student(request: Request, user_id: str, body: admin_schemas.Erasure) -> None:
    """Deletes a student and all their data: it cannot be undone."""
    admin_services.erase_student(request.state.user, user_id, body.confirm_email)


@router.put("/users/{user_id}/student-number", dependencies=[JSON])
@roles_allowed(models.Role.ADMIN)
def set_student_number(
    request: Request, user_id: str, body: admin_schemas.StudentNumber
) -> admin_schemas.ManagedUser:
    user = admin_services.set_student_number(request.state.user, user_id, body.student_number)
    return presenters.managed_user(user)


@router.get("/companies")
@roles_allowed(models.Role.ADMIN)
def list_companies(
    query: Paging,
    agreement_status: Annotated[
        models.Company.AgreementStatus | None, Query(alias="agreementStatus")
    ] = None,
) -> common_schemas.Page[admin_schemas.CompanyOutput]:
    return presenters.page(
        admin_services.list_companies(agreement_status, query), presenters.company
    )


@router.post("/companies", status_code=201, dependencies=[JSON])
@roles_allowed(models.Role.ADMIN)
def create_company(
    request: Request, body: admin_schemas.CompanyInput
) -> admin_schemas.CompanyWithPassword:
    data = body.model_dump(exclude={"delegate"})
    company, credential = admin_services.create_company(
        request.state.user, data, body.delegate.model_dump()
    )
    return presenters.company_with_password(company, credential)


@router.put("/companies/{company_id}/agreement", dependencies=[JSON])
@roles_allowed(models.Role.ADMIN)
def set_agreement(
    request: Request, company_id: str, body: admin_schemas.Agreement
) -> admin_schemas.CompanyOutput:
    company = admin_services.set_agreement(request.state.user, company_id, body.status)
    return presenters.company(company)


@router.put("/companies/{company_id}/delegate", dependencies=[JSON])
@roles_allowed(models.Role.ADMIN)
def replace_delegate(
    request: Request, company_id: str, body: admin_schemas.Delegate
) -> admin_schemas.CompanyWithPassword:
    """The previous delegate loses every access."""
    company, credential = admin_services.replace_delegate(
        request.state.user, company_id, body.model_dump()
    )
    return presenters.company_with_password(company, credential)


@router.get("/companies/{company_id}/pending-requests")
@roles_allowed(models.Role.ADMIN)
def company_pending_requests(request: Request, company_id: str) -> common_schemas.PendingRequests:
    """For the confirmation before an agreement is ended."""
    company = lookups_services.get(admin_services.companies(), company_id)
    count = catalog_services.pending_requests(request.state.user, offer__company=company)
    return common_schemas.PendingRequests(count=count)


@router.put("/settings/internship-hours", dependencies=[JSON])
@roles_allowed(models.Role.ADMIN)
def set_default_hours(
    request: Request, body: common_schemas.HourDefaults
) -> common_schemas.HourDefaultsOutput:
    row = admin_services.set_default_hours(request.state.user, body.bachelor, body.master)
    return common_schemas.HourDefaultsOutput.model_validate(row)


@router.post("/internships/{internship_id}/interrupt", dependencies=[JSON])
@roles_allowed(models.Role.ADMIN)
def interrupt_internship(
    request: Request, internship_id: str, body: admin_schemas.Interruption
) -> common_schemas.InternshipOutput:
    found = admin_services.interrupt(request.state.user, internship_id, body.reason)
    return presenters.internship(found)
