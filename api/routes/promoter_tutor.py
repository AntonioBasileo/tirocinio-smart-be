"""Endpoints of the promoter tutor only."""

from fastapi import APIRouter
from fastapi.responses import Response

from api import presenters
from api.database import DbSession
from api.routes import common as common_routes
from api.routing import JSON, REGISTER, Paging
from api.schemas import common as common_schemas
from api.schemas import promoter_tutor as promoter_tutor_schemas
from api.security import CurrentUser, roles_allowed
from tirocinio_smart import models
from tirocinio_smart.services import promoter_tutor as promoter_tutor_services
from tirocinio_smart.services.common import lookups as lookups_services

# Every endpoint depends on roles_allowed(models.Role.PROMOTER_TUTOR): see api.security.
router = APIRouter(prefix="/api")


@router.get("/trainees", dependencies=[roles_allowed(models.Role.PROMOTER_TUTOR)])
def list_trainees(
    session: DbSession, actor: CurrentUser, query: Paging
) -> common_schemas.Page[common_schemas.TraineeProfileOutput]:
    found = promoter_tutor_services.list_trainees(session, actor, query)
    return presenters.page(found, presenters.profile)


@router.get("/trainees/{trainee_id}", dependencies=[roles_allowed(models.Role.PROMOTER_TUTOR)])
def get_trainee(
    session: DbSession, actor: CurrentUser, trainee_id: str
) -> common_schemas.TraineeProfileOutput:
    return presenters.profile(lookups_services.followed_trainee(session, actor, trainee_id))


@router.post(
    "/proposals", status_code=201, dependencies=[roles_allowed(models.Role.PROMOTER_TUTOR), JSON]
)
def propose(
    session: DbSession, actor: CurrentUser, body: promoter_tutor_schemas.ProposalInput
) -> common_schemas.ProposalOutput:
    proposal = promoter_tutor_services.propose(
        session, actor, body.trainee_id, body.offer_id, body.message
    )
    return presenters.proposal(proposal)


@router.get(
    "/trainees/{trainee_id}/recommendations",
    dependencies=[roles_allowed(models.Role.PROMOTER_TUTOR)],
)
def trainee_recommendations(
    session: DbSession, actor: CurrentUser, trainee_id: str
) -> common_schemas.Recommendations:
    lookups_services.followed_trainee(
        session, actor, trainee_id
    )  # 404 if not of this promoter tutor.
    return common_routes.no_recommendations(session)


@router.post(
    REGISTER + "/final-approval",
    status_code=204,
    response_class=Response,
    dependencies=[roles_allowed(models.Role.PROMOTER_TUTOR), JSON],
)
def approve_register(
    session: DbSession,
    actor: CurrentUser,
    internship_id: str,
    body: promoter_tutor_schemas.FinalApproval,
) -> None:
    promoter_tutor_services.approve_register(session, actor, internship_id, body.approved_minutes)
