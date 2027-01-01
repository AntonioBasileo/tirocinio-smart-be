"""Endpoints of the promoter tutor only."""

from fastapi import Request
from fastapi.responses import Response

from api import presenters
from api.routes import common as common_routes
from api.routing import JSON, REGISTER, Paging, protected_router
from api.schemas import common as common_schemas
from api.schemas import promoter_tutor as promoter_tutor_schemas
from api.security import roles_allowed
from tirocinio_smart import models
from tirocinio_smart.services import promoter_tutor as promoter_tutor_services
from tirocinio_smart.services.common import lookups as lookups_services

# Every endpoint declares roles_allowed(models.Role.PROMOTER_TUTOR): see api.security.
router = protected_router()


@router.get("/trainees")
@roles_allowed(models.Role.PROMOTER_TUTOR)
def list_trainees(
    request: Request, query: Paging
) -> common_schemas.Page[common_schemas.TraineeProfileOutput]:
    found = promoter_tutor_services.list_trainees(request.state.user, query)
    return presenters.page(found, presenters.profile)


@router.get("/trainees/{trainee_id}")
@roles_allowed(models.Role.PROMOTER_TUTOR)
def get_trainee(request: Request, trainee_id: str) -> common_schemas.TraineeProfileOutput:
    return presenters.profile(lookups_services.followed_trainee(request.state.user, trainee_id))


@router.post("/proposals", status_code=201, dependencies=[JSON])
@roles_allowed(models.Role.PROMOTER_TUTOR)
def propose(
    request: Request, body: promoter_tutor_schemas.ProposalInput
) -> common_schemas.ProposalOutput:
    proposal = promoter_tutor_services.propose(
        request.state.user, body.trainee_id, body.offer_id, body.message
    )
    return presenters.proposal(proposal)


@router.get("/trainees/{trainee_id}/recommendations")
@roles_allowed(models.Role.PROMOTER_TUTOR)
def trainee_recommendations(request: Request, trainee_id: str) -> common_schemas.Recommendations:
    lookups_services.followed_trainee(
        request.state.user, trainee_id
    )  # 404 if not of this promoter tutor.
    return common_routes.no_recommendations()


@router.post(
    REGISTER + "/final-approval",
    status_code=204,
    response_class=Response,
    dependencies=[JSON],
)
@roles_allowed(models.Role.PROMOTER_TUTOR)
def approve_register(
    request: Request, internship_id: str, body: promoter_tutor_schemas.FinalApproval
) -> None:
    promoter_tutor_services.approve_register(
        request.state.user, internship_id, body.approved_minutes
    )
