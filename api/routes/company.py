"""Endpoints of the company delegate only."""

from fastapi import Request
from fastapi.responses import Response

from api import presenters
from api.routing import JSON, REGISTER, protected_router
from api.schemas import common as common_schemas
from api.schemas import company as company_schemas
from api.security import roles_allowed
from tirocinio import models
from tirocinio.services import company as company_services

# Every endpoint declares roles_allowed(models.Role.COMPANY): see api.security.
router = protected_router()


@router.post(
    REGISTER + "/approvals",
    status_code=204,
    response_class=Response,
    dependencies=[JSON],
)
@roles_allowed(models.Role.COMPANY)
def approve_entries(request: Request, internship_id: str, body: company_schemas.Approvals) -> None:
    seen = [(entry.id, entry.version) for entry in body.entries]
    company_services.approve_entries(request.state.user, internship_id, seen)


@router.post(
    REGISTER + "/entries/{entry_id}/reject",
    status_code=204,
    response_class=Response,
    dependencies=[JSON],
)
@roles_allowed(models.Role.COMPANY)
def reject_entry(
    request: Request, internship_id: str, entry_id: str, body: company_schemas.EntryRejection
) -> None:
    company_services.reject_entry(
        request.state.user, internship_id, entry_id, body.version, body.reason
    )


@router.post("/internships/{internship_id}/feedback", status_code=201, dependencies=[JSON])
@roles_allowed(models.Role.COMPANY)
def add_feedback(
    request: Request, internship_id: str, body: company_schemas.FeedbackInput
) -> common_schemas.FeedbackOutput:
    return presenters.feedback(
        company_services.add_feedback(request.state.user, internship_id, body.text)
    )
