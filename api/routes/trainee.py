"""Endpoints of the trainee only."""

from fastapi import APIRouter

from api import presenters
from api.database import DbSession
from api.routes import common as common_routes
from api.routing import JSON
from api.schemas import common as common_schemas
from api.schemas import trainee as trainee_schemas
from api.security import CurrentUser, roles_allowed
from tirocinio_smart import models
from tirocinio_smart.services import trainee as trainee_services

# Every endpoint depends on roles_allowed(models.Role.TRAINEE): see api.security.
router = APIRouter(prefix="/api")


@router.get("/me/trainee-profile", dependencies=[roles_allowed(models.Role.TRAINEE)])
def my_profile(session: DbSession, actor: CurrentUser) -> common_schemas.TraineeProfileOutput:
    return presenters.profile(trainee_services.profile_of(session, actor))


@router.put("/me/trainee-profile", dependencies=[roles_allowed(models.Role.TRAINEE), JSON])
def update_my_profile(
    session: DbSession, actor: CurrentUser, body: trainee_schemas.ProfileInput
) -> common_schemas.TraineeProfileOutput:
    profile = trainee_services.update_profile(
        session, actor, body.promoter_tutor_id, body.hard_skills, body.soft_skills
    )
    return presenters.profile(profile)


@router.get("/me/recommendations", dependencies=[roles_allowed(models.Role.TRAINEE)])
def my_recommendations(session: DbSession) -> common_schemas.Recommendations:
    return common_routes.no_recommendations(session)


@router.post(
    "/internships", status_code=201, dependencies=[roles_allowed(models.Role.TRAINEE), JSON]
)
def request_internship(
    session: DbSession, actor: CurrentUser, body: trainee_schemas.InternshipRequest
) -> common_schemas.InternshipOutput:
    created = trainee_services.request_internship(session, actor, body.offer_id)
    return presenters.internship(created)


@router.post(
    "/internships/{internship_id}/cancel", dependencies=[roles_allowed(models.Role.TRAINEE)]
)
def cancel_internship(
    session: DbSession, actor: CurrentUser, internship_id: str
) -> common_schemas.InternshipOutput:
    return presenters.internship(trainee_services.cancel(session, actor, internship_id))
