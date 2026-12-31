"""Endpoints of the student only."""

from fastapi import Request

from api import presenters
from api.routes import common as common_routes
from api.routing import JSON, protected_router, require_role
from api.schemas import common as common_schemas
from api.schemas import student as student_schemas
from tirocinio import models
from tirocinio.services import student as student_services

# Every endpoint of this file asks for the role: a new one too.
router = protected_router(require_role(models.Role.STUDENT))


@router.get("/me/student-profile")
def my_profile(request: Request) -> common_schemas.StudentProfileOutput:
    return presenters.profile(student_services.profile_of(request.state.user))


@router.put("/me/student-profile", dependencies=[JSON])
def update_my_profile(
    request: Request, body: student_schemas.ProfileInput
) -> common_schemas.StudentProfileOutput:
    profile = student_services.update_profile(
        request.state.user, body.professor_id, body.hard_skills, body.soft_skills
    )
    return presenters.profile(profile)


@router.get("/me/recommendations")
def my_recommendations() -> common_schemas.Recommendations:
    return common_routes.no_recommendations()


@router.post("/internships", status_code=201, dependencies=[JSON])
def request_internship(
    request: Request, body: student_schemas.InternshipRequest
) -> common_schemas.InternshipOutput:
    created = student_services.request_internship(request.state.user, body.offer_id)
    return presenters.internship(created)


@router.post("/internships/{internship_id}/cancel")
def cancel_internship(request: Request, internship_id: str) -> common_schemas.InternshipOutput:
    return presenters.internship(student_services.cancel(request.state.user, internship_id))
