"""Endpoints of the administrator only."""

from typing import Annotated

from fastapi import BackgroundTasks, Query, Request
from fastapi.responses import Response

from api import presenters
from api.routing import JSON, Paging, protected_router, require_role
from api.schemas import admin as admin_schemas
from api.schemas import common as common_schemas
from tirocinio import models
from tirocinio.services import admin as admin_services
from tirocinio.services.common import catalog as catalog_services
from tirocinio.services.common import lookups as lookups_services

# Every endpoint of this file asks for the role: a new one too.
router = protected_router(require_role(models.Role.ADMIN))


@router.get("/users")
def list_users(
    query: Paging, role: models.Role | None = None
) -> common_schemas.Page[admin_schemas.ManagedUser]:
    return presenters.page(admin_services.list_users(role, query), presenters.managed_user)


@router.post("/users/invitations", status_code=201, dependencies=[JSON])
def invite_user(
    request: Request, body: admin_schemas.UserInvitation, tasks: BackgroundTasks
) -> admin_schemas.ManagedUser:
    user, token = admin_services.invite(
        request.state.user, body.email, body.first_name, body.last_name, body.role
    )
    tasks.add_task(admin_services.send_invitation, user.email, token)
    return presenters.managed_user(user)


@router.post(
    "/users/{user_id}/invitation",
    status_code=204,
    response_class=Response,
)
def resend_invitation(request: Request, user_id: str, tasks: BackgroundTasks) -> None:
    invitation = admin_services.reinvite(request.state.user, user_id)
    tasks.add_task(admin_services.send_invitation, *invitation)


@router.post("/users/{user_id}/deactivate", dependencies=[JSON])
def deactivate_user(
    request: Request, user_id: str, body: admin_schemas.Deactivation, tasks: BackgroundTasks
) -> admin_schemas.ManagedUser:
    user, warned = admin_services.deactivate(
        request.state.user, user_id, body.replacement_professor_id
    )
    if warned:
        tasks.add_task(admin_services.send_deactivation, warned)
    return presenters.managed_user(user)


@router.post("/users/{user_id}/reactivate")
def reactivate_user(
    request: Request, user_id: str, tasks: BackgroundTasks
) -> admin_schemas.ManagedUser:
    user, token = admin_services.reactivate(request.state.user, user_id)
    tasks.add_task(admin_services.send_reactivation, user.email, token)
    return presenters.managed_user(user)


@router.post(
    "/users/{user_id}/erase",
    status_code=204,
    response_class=Response,
    dependencies=[JSON],
)
def erase_student(request: Request, user_id: str, body: admin_schemas.Erasure) -> None:
    """Deletes a student and all their data: it cannot be undone."""
    admin_services.erase_student(request.state.user, user_id, body.confirm_email)


@router.put("/users/{user_id}/student-number", dependencies=[JSON])
def set_student_number(
    request: Request, user_id: str, body: admin_schemas.StudentNumber
) -> admin_schemas.ManagedUser:
    user = admin_services.set_student_number(request.state.user, user_id, body.student_number)
    return presenters.managed_user(user)


@router.get("/companies")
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
def create_company(
    request: Request, body: admin_schemas.CompanyInput, tasks: BackgroundTasks
) -> admin_schemas.CompanyOutput:
    data = body.model_dump(exclude={"delegate"})
    company, token = admin_services.create_company(
        request.state.user, data, body.delegate.model_dump()
    )
    tasks.add_task(admin_services.send_invitation, company.delegate.email, token)
    return presenters.company(company)


@router.put("/companies/{company_id}/agreement", dependencies=[JSON])
def set_agreement(
    request: Request, company_id: str, body: admin_schemas.Agreement
) -> admin_schemas.CompanyOutput:
    company = admin_services.set_agreement(request.state.user, company_id, body.status)
    return presenters.company(company)


@router.put("/companies/{company_id}/delegate", dependencies=[JSON])
def replace_delegate(
    request: Request, company_id: str, body: admin_schemas.Delegate, tasks: BackgroundTasks
) -> admin_schemas.CompanyOutput:
    """Invites the new delegate; the previous one loses every access, and is told."""
    company, token, previous = admin_services.replace_delegate(
        request.state.user, company_id, body.model_dump()
    )
    # The warning first: a failure of one email does not stop the other.
    tasks.add_task(admin_services.send_delegate_revocation, previous)
    tasks.add_task(admin_services.send_invitation, company.delegate.email, token)
    return presenters.company(company)


@router.get("/companies/{company_id}/pending-requests")
def company_pending_requests(request: Request, company_id: str) -> common_schemas.PendingRequests:
    """For the confirmation before an agreement is ended."""
    company = lookups_services.get(admin_services.companies(), company_id)
    count = catalog_services.pending_requests(request.state.user, offer__company=company)
    return common_schemas.PendingRequests(count=count)


@router.put("/settings/internship-hours", dependencies=[JSON])
def set_default_hours(
    request: Request, body: common_schemas.HourDefaults
) -> common_schemas.HourDefaultsOutput:
    row = admin_services.set_default_hours(request.state.user, body.bachelor, body.master)
    return common_schemas.HourDefaultsOutput.model_validate(row)


@router.post("/internships/{internship_id}/interrupt", dependencies=[JSON])
def interrupt_internship(
    request: Request, internship_id: str, body: admin_schemas.Interruption
) -> common_schemas.InternshipOutput:
    found = admin_services.interrupt(request.state.user, internship_id, body.reason)
    return presenters.internship(found)


@router.get("/audit-log")
def list_audit_log(
    action: Annotated[list[models.AuditLogEntry.Action] | None, Query()] = None,
    page: Annotated[int, Query(ge=0, le=100_000)] = 0,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> common_schemas.Page[admin_schemas.AuditEntry]:
    """What the administrators did, the latest first. It can only be read."""
    query = lookups_services.PageQuery(page, size)
    return presenters.page(admin_services.list_audit_log(action, query), presenters.audit_entry)
