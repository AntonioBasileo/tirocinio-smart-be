"""Endpoints of the professor only."""

from typing import Annotated

from fastapi import Query, Request
from fastapi.responses import Response

from api import presenters
from api.routes import common as common_routes
from api.routing import JSON, REGISTER, Paging, protected_router
from api.schemas import common as common_schemas
from api.schemas import professor as professor_schemas
from api.security import roles_allowed
from tirocinio import models
from tirocinio.services import professor as professor_services
from tirocinio.services.common import lookups as lookups_services

# Every endpoint declares roles_allowed(models.Role.PROFESSOR): see api.security.
router = protected_router()


@router.get("/students")
@roles_allowed(models.Role.PROFESSOR)
def list_students(
    request: Request,
    query: Paging,
    degree_level: Annotated[models.DegreeLevel | None, Query(alias="degreeLevel")] = None,
) -> common_schemas.Page[common_schemas.StudentProfileOutput]:
    found = professor_services.list_students(request.state.user, query, degree_level)
    return presenters.page(found, presenters.profile)


@router.get("/students/{student_id}")
@roles_allowed(models.Role.PROFESSOR)
def get_student(request: Request, student_id: str) -> common_schemas.StudentProfileOutput:
    return presenters.profile(lookups_services.followed_student(request.state.user, student_id))


@router.post("/proposals", status_code=201, dependencies=[JSON])
@roles_allowed(models.Role.PROFESSOR)
def propose(
    request: Request, body: professor_schemas.ProposalInput
) -> common_schemas.ProposalOutput:
    proposal = professor_services.propose(
        request.state.user, body.student_id, body.offer_id, body.message
    )
    return presenters.proposal(proposal)


@router.get("/students/{student_id}/recommendations")
@roles_allowed(models.Role.PROFESSOR)
def student_recommendations(request: Request, student_id: str) -> common_schemas.Recommendations:
    lookups_services.followed_student(
        request.state.user, student_id
    )  # 404 if not of this professor.
    return common_routes.no_recommendations()


@router.post(
    REGISTER + "/final-approval",
    status_code=204,
    response_class=Response,
    dependencies=[JSON],
)
@roles_allowed(models.Role.PROFESSOR)
def approve_register(
    request: Request, internship_id: str, body: professor_schemas.FinalApproval
) -> None:
    professor_services.approve_register(request.state.user, internship_id, body.approved_minutes)
