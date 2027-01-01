"""Endpoints of the student only."""

from fastapi import Request

from api import presenters
from api.routes import common as common_routes
from api.routing import JSON, protected_router
from api.schemas import common as common_schemas
from api.schemas import student as student_schemas
from api.security import roles_allowed
from tirocinio import models
from tirocinio.services import student as student_services

# Every endpoint declares roles_allowed(models.Role.STUDENT): see api.security.
router = protected_router()


@router.get("/me/student-profile")
@roles_allowed(models.Role.STUDENT)
def my_profile(request: Request) -> common_schemas.StudentProfileOutput:
    return presenters.profile(student_services.profile_of(request.state.user))


@router.put("/me/student-profile", dependencies=[JSON])
@roles_allowed(models.Role.STUDENT)
def update_my_profile(
    request: Request, body: student_schemas.ProfileInput
) -> common_schemas.StudentProfileOutput:
    profile = student_services.update_profile(
        request.state.user, body.professor_id, body.hard_skills, body.soft_skills
    )
    return presenters.profile(profile)


@router.get("/me/recommendations")
@roles_allowed(models.Role.STUDENT)
def my_recommendations() -> common_schemas.Recommendations:
    return common_routes.no_recommendations()


@router.post("/internships", status_code=201, dependencies=[JSON])
@roles_allowed(models.Role.STUDENT)
def request_internship(
    request: Request, body: student_schemas.InternshipRequest
) -> common_schemas.InternshipOutput:
    created = student_services.request_internship(request.state.user, body.offer_id)
    return presenters.internship(created)


@router.post("/internships/{internship_id}/cancel")
@roles_allowed(models.Role.STUDENT)
def cancel_internship(request: Request, internship_id: str) -> common_schemas.InternshipOutput:
    return presenters.internship(student_services.cancel(request.state.user, internship_id))
