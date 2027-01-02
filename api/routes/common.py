"""Endpoints used by more than one role, and the public ones."""

import asyncio
from datetime import time
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from sqlalchemy.orm import Session

from api import presenters
from api.auth import (
    AUTHORIZE_PATH,
    COOKIE,
    FIRST_PASSWORD_PATH,
    LIVE_PATH,
    LOGIN_PATH,
    LOGOUT_PATH,
    READY_PATH,
    REVOKE_PATH,
    TOKEN_PATH,
    delete_login_cookie,
    set_login_cookie,
)
from api.database import DbSession
from api.errors import ApiError, http_problem
from api.routing import JSON, REGISTER, Paging, address
from api.schemas import common as common_schemas
from api.security import CurrentUser, OptionalUser, authenticated, permit_all, roles_allowed
from config import settings
from tirocinio_smart import models, oauth
from tirocinio_smart.services.common import accounts as accounts_services
from tirocinio_smart.services.common import app_settings as app_settings_services
from tirocinio_smart.services.common import catalog as catalog_services
from tirocinio_smart.services.common import health as health_services
from tirocinio_smart.services.common import internships as internships_services
from tirocinio_smart.services.common import lookups as lookups_services
from tirocinio_smart.services.common import register as register_services
from tirocinio_smart.services.common import temporary_passwords

public = APIRouter()  # No token in its documentation.
router = APIRouter(prefix="/api")
# The probes of the platform. `async`, unlike the others: they must answer also when every thread
# is busy, and they open no session.
health = APIRouter()


@health.get(
    LIVE_PATH, status_code=204, response_class=Response, dependencies=[permit_all(read_token=False)]
)
async def live() -> None:
    """The process answers. Nothing else is looked at."""


@health.get(
    READY_PATH,
    status_code=204,
    response_class=Response,
    dependencies=[permit_all(read_token=False)],
)
async def readiness() -> Response:
    """The process answers and so does the database."""
    return Response(status_code=204) if await health_services.ready() else http_problem(503)


def _login_delay(session: Session, email: str) -> float:
    delay = accounts_services.login_delay(session, email)
    session.commit()  # Gives the connection back before the wait.
    return delay


async def _wait_for(session: Session, email: str) -> None:
    """Waits here, in the event loop, so that no thread is held."""
    delay = await run_in_threadpool(_login_delay, session, email)
    if delay:
        await asyncio.sleep(delay)


# They hand over the body, which is declared only here.
async def _slow_down(
    credentials: common_schemas.LoginInput, session: DbSession
) -> common_schemas.LoginInput:
    await _wait_for(session, credentials.email)
    return credentials


async def _slow_down_first(
    body: common_schemas.FirstPassword, session: DbSession
) -> common_schemas.FirstPassword:
    await _wait_for(session, body.email)
    return body


def _wrong_credentials() -> ApiError:
    return ApiError(401, "INVALID_CREDENTIALS", "Email o password non corretti")


def _signed_in(
    session: Session, request: Request, response: Response, user: models.User
) -> common_schemas.User:
    previous = request.cookies.get(COOKIE)
    set_login_cookie(response, accounts_services.start_login(session, user, previous))
    return presenters.user(user)


@public.get("/api/app-config", dependencies=[permit_all(read_token=False)])
def get_app_config(session: DbSession) -> common_schemas.AppConfig:
    """The features and rules of this installation, also for who has not signed in."""
    return presenters.app_config(app_settings_services.current(session))


@public.post(LOGIN_PATH, dependencies=[permit_all(), JSON])
def login(
    session: DbSession,
    request: Request,
    response: Response,
    credentials: Annotated[common_schemas.LoginInput, Depends(_slow_down)],
) -> common_schemas.User:
    """Signs in with email and password: the cookie it sets lets `authorize` give a code."""
    user = accounts_services.check_password(
        session, credentials.email, credentials.password, address(request)
    )
    if user is None:
        raise _wrong_credentials()
    temporary_passwords.refuse_sign_in(user)
    return _signed_in(session, request, response, user)


@public.post(FIRST_PASSWORD_PATH, dependencies=[permit_all(), JSON])
def choose_first_password(
    session: DbSession,
    request: Request,
    response: Response,
    body: Annotated[common_schemas.FirstPassword, Depends(_slow_down_first)],
) -> common_schemas.User:
    """Replaces a temporary password, and signs in as `login` does."""
    user = temporary_passwords.choose(
        session, body.email, body.temporary_password, body.new_password, address(request)
    )
    if user is None:
        raise _wrong_credentials()
    return _signed_in(session, request, response, user)


@public.post(LOGOUT_PATH, status_code=204, response_class=Response, dependencies=[permit_all()])
def logout(session: DbSession, actor: OptionalUser, request: Request) -> Response:
    """Signs out on every device whoever the cookie or the access token identify."""
    login = accounts_services.find_login(session, request.cookies.get(COOKIE))
    users = {user.pk: user for user in (login and login.user, actor) if user}
    for user in users.values():
        accounts_services.sign_out_everywhere(session, user)
    # Without either, nothing was closed, and saying otherwise would leave the tokens alive.
    response = Response(status_code=204) if users else http_problem(401)
    delete_login_cookie(response)
    return response


def _oauth_request(request: Request, form: bytes = b"") -> oauth.OAuthRequest:
    return oauth.OAuthRequest(
        method=request.method,
        path=request.url.path,
        query=request.url.query,
        form=form,
        authorization=request.headers.get("authorization"),
    )


@public.get(AUTHORIZE_PATH, status_code=302, response_class=Response, dependencies=[permit_all()])
def authorize(session: DbSession, request: Request) -> Response:
    """OAuth2 authorization endpoint (Authorization Code with PKCE S256)."""
    login = accounts_services.find_login(session, request.cookies.get(COOKIE))
    if login is None:
        # The sign-in page of the front end, which then comes back here.
        here = _oauth_request(request).get_full_path()
        location = f"{settings.LOGIN_PAGE}?{urlencode({'next': here}, safe='/')}"
    else:
        try:
            location = oauth.authorization_redirect(session, _oauth_request(request), login)
        except oauth.AuthorizationRefused as error:
            # A browser showing the answer as a page goes to a fixed page of the front end
            # instead: never to the address received.
            if request.headers.get("sec-fetch-mode") != "navigate":
                raise ApiError(
                    400, "AUTHORIZATION_REFUSED", "Richiesta di accesso non valida"
                ) from error
            location = f"{settings.LOGIN_PAGE}?error=AUTHORIZATION_REFUSED"
    return Response(status_code=302, headers={"Location": location})


async def _form(request: Request) -> bytes:
    """The body of an OAuth2 request, or nothing if it is not a form."""
    content_type = request.headers.get("content-type", "").partition(";")[0]
    if content_type.strip().lower() != "application/x-www-form-urlencoded":
        return b""
    return await request.body()


def _form_body(*required: str, optional: tuple[str, ...] = ()) -> dict[str, Any]:
    """Describes in the documentation a form that the endpoint reads by itself."""
    properties = {name: {"type": "string"} for name in (*required, *optional)}
    schema = {"type": "object", "properties": properties, "required": list(required)}
    content = {"application/x-www-form-urlencoded": {"schema": schema}}
    return {"requestBody": {"content": content}}


@public.post(
    TOKEN_PATH,
    response_model=common_schemas.Token,
    openapi_extra=_form_body(
        "grant_type",
        "client_id",
        optional=("code", "redirect_uri", "code_verifier", "refresh_token"),
    ),
    dependencies=[permit_all()],
)
def token(session: DbSession, request: Request, form: Annotated[bytes, Depends(_form)]) -> Response:
    """OAuth2 token endpoint: grants `authorization_code` and `refresh_token`."""
    status, headers, body = oauth.token_answer(session, _oauth_request(request, form))
    return Response(body, status_code=status, headers=dict(headers))


@public.post(
    REVOKE_PATH,
    openapi_extra=_form_body("token", "client_id", optional=("token_type_hint",)),
    dependencies=[permit_all()],
)
def revoke_token(
    session: DbSession, request: Request, form: Annotated[bytes, Depends(_form)]
) -> Response:
    """OAuth2 revocation endpoint (RFC 7009). It is not a sign-out."""
    status, headers, body = oauth.revocation_answer(session, _oauth_request(request, form))
    media_type = "application/json" if body else None
    return Response(body, status_code=status, headers=dict(headers), media_type=media_type)


@router.get("/me", dependencies=[authenticated()])
def me(actor: CurrentUser) -> common_schemas.User:
    return presenters.user(actor)


@router.post(
    "/me/password", status_code=204, response_class=Response, dependencies=[authenticated(), JSON]
)
def change_password(
    session: DbSession, actor: CurrentUser, change: common_schemas.PasswordChange
) -> Response:
    """Ends every session and token, and sets the cookie of a new sign-in."""
    token = accounts_services.change_password(
        session, actor, change.current_password, change.new_password
    )
    response = Response(status_code=204)
    set_login_cookie(response, token)
    return response


@router.get("/offers", dependencies=[authenticated()])
def list_offers(
    session: DbSession,
    actor: CurrentUser,
    query: Paging,
    host_organization_id: Annotated[str | None, Query(alias="hostOrganizationId")] = None,
    status: models.Offer.Status | None = None,
) -> common_schemas.Page[common_schemas.OfferOutput]:
    found = catalog_services.list_offers(session, actor, query, host_organization_id, status)
    return presenters.page(found, presenters.offer)


@router.get("/offers/{offer_id}", dependencies=[authenticated()])
def get_offer(session: DbSession, actor: CurrentUser, offer_id: str) -> common_schemas.OfferOutput:
    return presenters.offer(
        lookups_services.get(session, catalog_services.visible_offers(actor), offer_id)
    )


@router.get(
    "/offers/{offer_id}/pending-requests",
    dependencies=[roles_allowed(models.Role.HOST_TUTOR, models.Role.ADMIN)],
)
def offer_pending_requests(
    session: DbSession, actor: CurrentUser, offer_id: str
) -> common_schemas.PendingRequests:
    """For the confirmation before an offer is closed. A host tutor counts only what they see."""
    offer = lookups_services.get(session, catalog_services.visible_offers(actor), offer_id)
    of_offer = models.Internship.offer_id == offer.id
    count = catalog_services.pending_requests(session, actor, of_offer)
    return common_schemas.PendingRequests(count=count)


@router.post(
    "/offers",
    status_code=201,
    dependencies=[roles_allowed(models.Role.HOST_TUTOR, models.Role.ADMIN), JSON],
)
def create_offer(
    session: DbSession, actor: CurrentUser, body: common_schemas.OfferInput
) -> common_schemas.OfferOutput:
    data = body.model_dump(exclude={"host_tutor_id"})
    return presenters.offer(catalog_services.create_offer(session, actor, body.host_tutor_id, data))


@router.put(
    "/offers/{offer_id}",
    dependencies=[roles_allowed(models.Role.HOST_TUTOR, models.Role.ADMIN), JSON],
)
def update_offer(
    session: DbSession, actor: CurrentUser, offer_id: str, body: common_schemas.OfferInput
) -> common_schemas.OfferOutput:
    data = body.model_dump(exclude={"host_tutor_id"})
    return presenters.offer(
        catalog_services.update_offer(session, actor, offer_id, body.host_tutor_id, data)
    )


@router.get("/settings/internship-hours", dependencies=[authenticated()])
def get_default_hours(session: DbSession) -> common_schemas.HourDefaultsOutput:
    return common_schemas.HourDefaultsOutput.model_validate(catalog_services.default_hours(session))


@router.get(
    "/promoter-tutors", dependencies=[roles_allowed(models.Role.TRAINEE, models.Role.ADMIN)]
)
def list_promoter_tutors(
    session: DbSession, actor: CurrentUser
) -> list[common_schemas.PromoterTutor]:
    """The email, to tell apart people with the same name, only for the administrator."""
    with_email = actor.role == models.Role.ADMIN
    return [
        presenters.promoter_tutor(user, with_email)
        for user in internships_services.promoter_tutors(session)
    ]


@router.get(
    "/proposals", dependencies=[roles_allowed(models.Role.TRAINEE, models.Role.PROMOTER_TUTOR)]
)
def list_proposals(
    session: DbSession,
    actor: CurrentUser,
    trainee_id: Annotated[str | None, Query(alias="traineeId")] = None,
) -> list[common_schemas.ProposalOutput]:
    found = internships_services.list_proposals(session, actor, trainee_id)
    return [presenters.proposal(row) for row in found]


def no_recommendations(session: Session) -> common_schemas.Recommendations:
    """The AI part is not developed yet."""
    app_settings_services.require_feature(session, "recommendations")
    return common_schemas.Recommendations(status="UNAVAILABLE", generated_at=None, items=[])


@router.get("/internships", dependencies=[authenticated()])
def list_internships(
    session: DbSession,
    actor: CurrentUser,
    query: Paging,
    status: Annotated[list[models.Internship.Status] | None, Query()] = None,
) -> common_schemas.Page[common_schemas.InternshipOutput]:
    found = internships_services.list_internships(session, actor, query, status)
    return presenters.page(found, presenters.internship)


@router.get("/internships/{internship_id}", dependencies=[authenticated()])
def get_internship(
    session: DbSession, actor: CurrentUser, internship_id: str
) -> common_schemas.InternshipOutput:
    return presenters.internship(internships_services.internship(session, actor, internship_id))


@router.post(
    "/internships/{internship_id}/approve",
    dependencies=[roles_allowed(models.Role.PROMOTER_TUTOR, models.Role.HOST_TUTOR)],
)
def approve_internship(
    session: DbSession, actor: CurrentUser, internship_id: str
) -> common_schemas.InternshipOutput:
    return presenters.internship(internships_services.approve(session, actor, internship_id))


@router.post(
    "/internships/{internship_id}/reject",
    dependencies=[roles_allowed(models.Role.PROMOTER_TUTOR, models.Role.HOST_TUTOR), JSON],
)
def reject_internship(
    session: DbSession, actor: CurrentUser, internship_id: str, body: common_schemas.Rejection
) -> common_schemas.InternshipOutput:
    found = internships_services.reject(session, actor, internship_id, body.reason)
    return presenters.internship(found)


def _entry_fields(body: common_schemas.EntryInput) -> tuple[Any, time, time, str]:
    start, end = time.fromisoformat(body.start_time), time.fromisoformat(body.end_time)
    return body.date, start, end, body.activity


@router.get(
    REGISTER,
    dependencies=[
        roles_allowed(models.Role.TRAINEE, models.Role.PROMOTER_TUTOR, models.Role.HOST_TUTOR)
    ],
)
def get_register(
    session: DbSession, actor: CurrentUser, internship_id: str
) -> common_schemas.Register:
    return presenters.register(*register_services.read_register(session, actor, internship_id))


@router.post(
    REGISTER + "/entries",
    status_code=201,
    dependencies=[roles_allowed(models.Role.TRAINEE, models.Role.PROMOTER_TUTOR), JSON],
)
def add_entry(
    session: DbSession, actor: CurrentUser, internship_id: str, body: common_schemas.EntryInput
) -> common_schemas.Entry:
    entry = register_services.add_entry(session, actor, internship_id, *_entry_fields(body))
    return presenters.entry(entry)


@router.put(
    REGISTER + "/entries/{entry_id}",
    dependencies=[roles_allowed(models.Role.TRAINEE, models.Role.PROMOTER_TUTOR), JSON],
)
def change_entry(
    session: DbSession,
    actor: CurrentUser,
    internship_id: str,
    entry_id: str,
    body: common_schemas.EntryInput,
) -> common_schemas.Entry:
    entry = register_services.change_entry(
        session, actor, internship_id, entry_id, *_entry_fields(body)
    )
    return presenters.entry(entry)


@router.delete(
    REGISTER + "/entries/{entry_id}",
    status_code=204,
    response_class=Response,
    dependencies=[roles_allowed(models.Role.TRAINEE, models.Role.PROMOTER_TUTOR)],
)
def delete_entry(session: DbSession, actor: CurrentUser, internship_id: str, entry_id: str) -> None:
    register_services.delete_entry(session, actor, internship_id, entry_id)


@router.get("/notifications", dependencies=[authenticated()])
def list_notifications(
    session: DbSession, actor: CurrentUser, query: Paging, read: bool | None = None
) -> common_schemas.Page[common_schemas.NotificationOutput]:
    found = register_services.notifications_of(session, actor, read, query)
    return presenters.page(found, presenters.notification)


@router.get("/notifications/unread-count", dependencies=[authenticated()])
def count_unread_notifications(
    session: DbSession, actor: CurrentUser
) -> common_schemas.UnreadCount:
    return common_schemas.UnreadCount(count=register_services.unread_count(session, actor))


@router.post(
    "/notifications/read-all",
    status_code=204,
    response_class=Response,
    dependencies=[authenticated()],
)
def read_all_notifications(session: DbSession, actor: CurrentUser) -> None:
    register_services.mark_all_read(session, actor)


@router.post(
    "/notifications/{notification_id}/read",
    status_code=204,
    response_class=Response,
    dependencies=[authenticated()],
)
def read_notification(session: DbSession, actor: CurrentUser, notification_id: str) -> None:
    register_services.mark_read(session, actor, notification_id)


@router.get(
    "/internships/{internship_id}/feedback",
    dependencies=[roles_allowed(models.Role.HOST_TUTOR, models.Role.PROMOTER_TUTOR)],
)
def list_feedback(
    session: DbSession, actor: CurrentUser, internship_id: str
) -> list[common_schemas.FeedbackOutput]:
    found = register_services.feedback_of(session, actor, internship_id)
    return [presenters.feedback(row) for row in found]
