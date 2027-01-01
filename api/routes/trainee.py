"""Endpoints of the trainee only."""

from fastapi import Request

from api import presenters
from api.routes import common as common_routes
from api.routing import JSON, protected_router
from api.schemas import common as common_schemas
from api.schemas import trainee as trainee_schemas
from api.security import roles_allowed
from tirocinio_smart import models
from tirocinio_smart.services import trainee as trainee_services

# Every endpoint declares roles_allowed(models.Role.TRAINEE): see api.security.
router = protected_router()


@router.get("/me/trainee-profile")
@roles_allowed(models.Role.TRAINEE)
def my_profile(request: Request) -> common_schemas.TraineeProfileOutput:
    return presenters.profile(trainee_services.profile_of(request.state.user))


@router.put("/me/trainee-profile", dependencies=[JSON])
@roles_allowed(models.Role.TRAINEE)
def update_my_profile(
    request: Request, body: trainee_schemas.ProfileInput
) -> common_schemas.TraineeProfileOutput:
    profile = trainee_services.update_profile(
        request.state.user, body.promoter_tutor_id, body.hard_skills, body.soft_skills
    )
    return presenters.profile(profile)


@router.get("/me/recommendations")
@roles_allowed(models.Role.TRAINEE)
def my_recommendations() -> common_schemas.Recommendations:
    return common_routes.no_recommendations()


@router.post("/internships", status_code=201, dependencies=[JSON])
@roles_allowed(models.Role.TRAINEE)
def request_internship(
    request: Request, body: trainee_schemas.InternshipRequest
) -> common_schemas.InternshipOutput:
    created = trainee_services.request_internship(request.state.user, body.offer_id)
    return presenters.internship(created)


@router.post("/internships/{internship_id}/cancel")
@roles_allowed(models.Role.TRAINEE)
def cancel_internship(request: Request, internship_id: str) -> common_schemas.InternshipOutput:
    return presenters.internship(trainee_services.cancel(request.state.user, internship_id))
