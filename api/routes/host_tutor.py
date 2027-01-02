"""Endpoints of the host tutor only."""

from fastapi import APIRouter
from fastapi.responses import Response

from api import presenters
from api.database import DbSession
from api.routing import JSON, REGISTER
from api.schemas import common as common_schemas
from api.schemas import host_tutor as host_tutor_schemas
from api.security import CurrentUser, roles_allowed
from tirocinio_smart import models
from tirocinio_smart.services import host_tutor as host_tutor_services

# Every endpoint depends on roles_allowed(models.Role.HOST_TUTOR): see api.security.
router = APIRouter(prefix="/api")


@router.post(
    REGISTER + "/approvals",
    status_code=204,
    response_class=Response,
    dependencies=[roles_allowed(models.Role.HOST_TUTOR), JSON],
)
def approve_entries(
    session: DbSession, actor: CurrentUser, internship_id: str, body: host_tutor_schemas.Approvals
) -> None:
    seen = [(entry.id, entry.version) for entry in body.entries]
    host_tutor_services.approve_entries(session, actor, internship_id, seen)


@router.post(
    REGISTER + "/entries/{entry_id}/reject",
    status_code=204,
    response_class=Response,
    dependencies=[roles_allowed(models.Role.HOST_TUTOR), JSON],
)
def reject_entry(
    session: DbSession,
    actor: CurrentUser,
    internship_id: str,
    entry_id: str,
    body: host_tutor_schemas.EntryRejection,
) -> None:
    host_tutor_services.reject_entry(
        session, actor, internship_id, entry_id, body.version, body.reason
    )


@router.post(
    "/internships/{internship_id}/feedback",
    status_code=201,
    dependencies=[roles_allowed(models.Role.HOST_TUTOR), JSON],
)
def add_feedback(
    session: DbSession,
    actor: CurrentUser,
    internship_id: str,
    body: host_tutor_schemas.FeedbackInput,
) -> common_schemas.FeedbackOutput:
    return presenters.feedback(
        host_tutor_services.add_feedback(session, actor, internship_id, body.text)
    )
