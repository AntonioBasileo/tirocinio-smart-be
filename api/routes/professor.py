"""Endpoints of the professor only."""

from typing import Annotated

from fastapi import Query, Request
from fastapi.responses import Response

from api import presenters
from api.routes import common as common_routes
from api.routing import JSON, REGISTER, Paging, protected_router, require_role
from api.schemas import common as common_schemas
from api.schemas import professor as professor_schemas
from tirocinio import models
from tirocinio.services import professor as professor_services
from tirocinio.services.common import lookups as lookups_services

# Every endpoint of this file asks for the role: a new one too.
router = protected_router(require_role(models.Role.PROFESSOR))


@router.get("/students")
def list_students(
    request: Request,
    query: Paging,
    degree_level: Annotated[models.DegreeLevel | None, Query(alias="degreeLevel")] = None,
) -> common_schemas.Page[common_schemas.StudentProfileOutput]:
    found = professor_services.list_students(request.state.user, query, degree_level)
    return presenters.page(found, presenters.profile)


@router.get("/students/{student_id}")
def get_student(request: Request, student_id: str) -> common_schemas.StudentProfileOutput:
    return presenters.profile(lookups_services.followed_student(request.state.user, student_id))


@router.post("/proposals", status_code=201, dependencies=[JSON])
def propose(
    request: Request, body: professor_schemas.ProposalInput
) -> common_schemas.ProposalOutput:
    proposal = professor_services.propose(
        request.state.user, body.student_id, body.offer_id, body.message
    )
    return presenters.proposal(proposal)


@router.get("/students/{student_id}/recommendations")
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
def approve_register(
    request: Request, internship_id: str, body: professor_schemas.FinalApproval
) -> None:
    professor_services.approve_register(request.state.user, internship_id, body.approved_minutes)
