"""Endpoints used by more than one role, and the public ones."""

import asyncio
from datetime import time
from typing import Annotated, Any
from urllib.parse import urlencode

from django.conf import settings
from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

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
    with_connection,
)
from api.errors import ApiError, http_problem
from api.routing import (
    JSON,
    REGISTER,
    DatabaseRoute,
    Paging,
    address,
    protected_router,
)
from api.schemas import common as common_schemas
from api.security import SecuredRoute, authenticated, permit_all, roles_allowed
from tirocinio_smart import models, oauth
from tirocinio_smart.services.common import accounts as accounts_services
from tirocinio_smart.services.common import app_settings as app_settings_services
from tirocinio_smart.services.common import catalog as catalog_services
from tirocinio_smart.services.common import health as health_services
from tirocinio_smart.services.common import internships as internships_services
from tirocinio_smart.services.common import lookups as lookups_services
from tirocinio_smart.services.common import register as register_services
from tirocinio_smart.services.common import temporary_passwords

public = APIRouter(route_class=DatabaseRoute)  # No token in its documentation.
router = protected_router()
# The probes of the platform. `async`, unlike the others: they must answer also when every thread
# is busy, and they do not use the ORM.
health = APIRouter(route_class=SecuredRoute)


@health.get(LIVE_PATH, status_code=204, response_class=Response)
@permit_all(read_token=False)
async def live() -> None:
    """The process answers. Nothing else is looked at."""


@health.get(READY_PATH, status_code=204, response_class=Response)
@permit_all(read_token=False)
async def readiness() -> Response:
    """The process answers and so does the database."""
    return Response(status_code=204) if await health_services.ready() else http_problem(503)


async def _wait_for(email: str) -> None:
    """Waits here, in the event loop, so that no thread is held."""
    delay = await run_in_threadpool(with_connection(accounts_services.login_delay), email)
    if delay:
        await asyncio.sleep(delay)


# They hand over the body, which is declared only here.
async def _slow_down(credentials: common_schemas.LoginInput) -> common_schemas.LoginInput:
    await _wait_for(credentials.email)
    return credentials


async def _slow_down_first(body: common_schemas.FirstPassword) -> common_schemas.FirstPassword:
    await _wait_for(body.email)
    return body


def _wrong_credentials() -> ApiError:
    return ApiError(401, "INVALID_CREDENTIALS", "Email o password non corretti")


def _signed_in(request: Request, response: Response, user: models.User) -> common_schemas.User:
    set_login_cookie(response, accounts_services.start_login(user, request.cookies.get(COOKIE)))
    return presenters.user(user)


@public.get("/api/app-config")
@permit_all(read_token=False)
def get_app_config() -> common_schemas.AppConfig:
    """The features and rules of this installation, also for who has not signed in."""
    return presenters.app_config(app_settings_services.current())


@public.post(LOGIN_PATH, dependencies=[JSON])
@permit_all
def login(
    request: Request,
    response: Response,
    credentials: Annotated[common_schemas.LoginInput, Depends(_slow_down)],
) -> common_schemas.User:
    """Signs in with email and password: the cookie it sets lets `authorize` give a code."""
    user = accounts_services.check_password(
        credentials.email, credentials.password, address(request)
    )
    if user is None:
        raise _wrong_credentials()
    temporary_passwords.refuse_sign_in(user)
    return _signed_in(request, response, user)


@public.post(FIRST_PASSWORD_PATH, dependencies=[JSON])
@permit_all
def choose_first_password(
    request: Request,
    response: Response,
    body: Annotated[common_schemas.FirstPassword, Depends(_slow_down_first)],
) -> common_schemas.User:
    """Replaces a temporary password, and signs in as `login` does."""
    user = temporary_passwords.choose(
        body.email, body.temporary_password, body.new_password, address(request)
    )
    if user is None:
        raise _wrong_credentials()
    return _signed_in(request, response, user)


@public.post(LOGOUT_PATH, status_code=204, response_class=Response)
@permit_all
def logout(request: Request) -> Response:
    """Signs out on every device whoever the cookie or the access token identify."""
    login = accounts_services.find_login(request.cookies.get(COOKIE))
    users = {user.pk: user for user in (login and login.user, request.state.user) if user}
    for user in users.values():
        accounts_services.sign_out_everywhere(user)
    # Without either, nothing was closed, and saying otherwise would leave the tokens alive.
    response = Response(status_code=204) if users else http_problem(401)
    delete_login_cookie(response)
    return response


def _oauth_request(request: Request, form: bytes = b"", user: Any = None) -> oauth.OAuthRequest:
    return oauth.OAuthRequest(
        method=request.method,
        path=request.url.path,
        query=request.url.query,
        form=form,
        secure=request.url.scheme == "https",
        authorization=request.headers.get("authorization"),
        user=user,
    )


@public.get(AUTHORIZE_PATH, status_code=302, response_class=Response)
@permit_all
def authorize(request: Request) -> Response:
    """OAuth2 authorization endpoint (Authorization Code with PKCE S256)."""
    login = accounts_services.find_login(request.cookies.get(COOKIE))
    if login is None:
        # The sign-in page of the front end, which then comes back here.
        here = _oauth_request(request).get_full_path()
        location = f"{settings.LOGIN_PAGE}?{urlencode({'next': here}, safe='/')}"
    else:
        try:
            location = oauth.authorization_redirect(_oauth_request(request, user=login.user), login)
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
)
@permit_all
def token(request: Request, form: Annotated[bytes, Depends(_form)]) -> Response:
    """OAuth2 token endpoint: grants `authorization_code` and `refresh_token`."""
    status, headers, body = oauth.token_answer(_oauth_request(request, form))
    return Response(body, status_code=status, headers=dict(headers))


@public.post(
    REVOKE_PATH, openapi_extra=_form_body("token", "client_id", optional=("token_type_hint",))
)
@permit_all
def revoke_token(request: Request, form: Annotated[bytes, Depends(_form)]) -> Response:
    """OAuth2 revocation endpoint (RFC 7009). It is not a sign-out."""
    status, headers, body = oauth.revocation_answer(_oauth_request(request, form))
    media_type = "application/json" if body else None
    return Response(body, status_code=status, headers=dict(headers), media_type=media_type)


@router.get("/me")
@authenticated
def me(request: Request) -> common_schemas.User:
    return presenters.user(request.state.user)


@router.post("/me/password", status_code=204, response_class=Response, dependencies=[JSON])
@authenticated
def change_password(request: Request, change: common_schemas.PasswordChange) -> Response:
    """Ends every session and token, and sets the cookie of a new sign-in."""
    token = accounts_services.change_password(
        request.state.user, change.current_password, change.new_password
    )
    response = Response(status_code=204)
    set_login_cookie(response, token)
    return response


@router.get("/offers")
@authenticated
def list_offers(
    request: Request,
    query: Paging,
    host_organization_id: Annotated[str | None, Query(alias="hostOrganizationId")] = None,
    status: models.Offer.Status | None = None,
) -> common_schemas.Page[common_schemas.OfferOutput]:
    found = catalog_services.list_offers(request.state.user, query, host_organization_id, status)
    return presenters.page(found, presenters.offer)


@router.get("/offers/{offer_id}")
@authenticated
def get_offer(request: Request, offer_id: str) -> common_schemas.OfferOutput:
    return presenters.offer(
        lookups_services.get(catalog_services.visible_offers(request.state.user), offer_id)
    )


@router.get("/offers/{offer_id}/pending-requests")
@roles_allowed(models.Role.HOST_TUTOR, models.Role.ADMIN)
def offer_pending_requests(request: Request, offer_id: str) -> common_schemas.PendingRequests:
    """For the confirmation before an offer is closed. A host tutor counts only what they see."""
    offer = lookups_services.get(catalog_services.visible_offers(request.state.user), offer_id)
    count = catalog_services.pending_requests(request.state.user, offer=offer)
    return common_schemas.PendingRequests(count=count)


@router.post("/offers", status_code=201, dependencies=[JSON])
@roles_allowed(models.Role.HOST_TUTOR, models.Role.ADMIN)
def create_offer(request: Request, body: common_schemas.OfferInput) -> common_schemas.OfferOutput:
    data = body.model_dump(exclude={"host_tutor_id"})
    return presenters.offer(
        catalog_services.create_offer(request.state.user, body.host_tutor_id, data)
    )


@router.put("/offers/{offer_id}", dependencies=[JSON])
@roles_allowed(models.Role.HOST_TUTOR, models.Role.ADMIN)
def update_offer(
    request: Request, offer_id: str, body: common_schemas.OfferInput
) -> common_schemas.OfferOutput:
    data = body.model_dump(exclude={"host_tutor_id"})
    return presenters.offer(
        catalog_services.update_offer(request.state.user, offer_id, body.host_tutor_id, data)
    )


@router.get("/settings/internship-hours")
@authenticated
def get_default_hours() -> common_schemas.HourDefaultsOutput:
    return common_schemas.HourDefaultsOutput.model_validate(catalog_services.default_hours())


@router.get("/promoter-tutors")
@roles_allowed(models.Role.TRAINEE, models.Role.ADMIN)
def list_promoter_tutors(request: Request) -> list[common_schemas.PromoterTutor]:
    """The email, to tell apart people with the same name, only for the administrator."""
    with_email = request.state.user.role == models.Role.ADMIN
    return [
        presenters.promoter_tutor(user, with_email)
        for user in internships_services.promoter_tutors()
    ]


@router.get("/proposals")
@roles_allowed(models.Role.TRAINEE, models.Role.PROMOTER_TUTOR)
def list_proposals(
    request: Request,
    trainee_id: Annotated[str | None, Query(alias="traineeId")] = None,
) -> list[common_schemas.ProposalOutput]:
    found = internships_services.list_proposals(request.state.user, trainee_id)
    return [presenters.proposal(row) for row in found]


def no_recommendations() -> common_schemas.Recommendations:
    """The AI part is not developed yet."""
    app_settings_services.require_feature("recommendations")
    return common_schemas.Recommendations(status="UNAVAILABLE", generated_at=None, items=[])


@router.get("/internships")
@authenticated
def list_internships(
    request: Request,
    query: Paging,
    status: Annotated[list[models.Internship.Status] | None, Query()] = None,
) -> common_schemas.Page[common_schemas.InternshipOutput]:
    found = internships_services.list_internships(request.state.user, query, status)
    return presenters.page(found, presenters.internship)


@router.get("/internships/{internship_id}")
@authenticated
def get_internship(request: Request, internship_id: str) -> common_schemas.InternshipOutput:
    return presenters.internship(internships_services.internship(request.state.user, internship_id))


@router.post("/internships/{internship_id}/approve")
@roles_allowed(models.Role.PROMOTER_TUTOR, models.Role.HOST_TUTOR)
def approve_internship(request: Request, internship_id: str) -> common_schemas.InternshipOutput:
    return presenters.internship(internships_services.approve(request.state.user, internship_id))


@router.post("/internships/{internship_id}/reject", dependencies=[JSON])
@roles_allowed(models.Role.PROMOTER_TUTOR, models.Role.HOST_TUTOR)
def reject_internship(
    request: Request, internship_id: str, body: common_schemas.Rejection
) -> common_schemas.InternshipOutput:
    found = internships_services.reject(request.state.user, internship_id, body.reason)
    return presenters.internship(found)


def _entry_fields(body: common_schemas.EntryInput) -> tuple[Any, time, time, str]:
    start, end = time.fromisoformat(body.start_time), time.fromisoformat(body.end_time)
    return body.date, start, end, body.activity


@router.get(REGISTER)
@roles_allowed(models.Role.TRAINEE, models.Role.PROMOTER_TUTOR, models.Role.HOST_TUTOR)
def get_register(request: Request, internship_id: str) -> common_schemas.Register:
    return presenters.register(*register_services.read_register(request.state.user, internship_id))


@router.post(REGISTER + "/entries", status_code=201, dependencies=[JSON])
@roles_allowed(models.Role.TRAINEE, models.Role.PROMOTER_TUTOR)
def add_entry(
    request: Request, internship_id: str, body: common_schemas.EntryInput
) -> common_schemas.Entry:
    entry = register_services.add_entry(request.state.user, internship_id, *_entry_fields(body))
    return presenters.entry(entry)


@router.put(REGISTER + "/entries/{entry_id}", dependencies=[JSON])
@roles_allowed(models.Role.TRAINEE, models.Role.PROMOTER_TUTOR)
def change_entry(
    request: Request, internship_id: str, entry_id: str, body: common_schemas.EntryInput
) -> common_schemas.Entry:
    entry = register_services.change_entry(
        request.state.user, internship_id, entry_id, *_entry_fields(body)
    )
    return presenters.entry(entry)


@router.delete(
    REGISTER + "/entries/{entry_id}",
    status_code=204,
    response_class=Response,
)
@roles_allowed(models.Role.TRAINEE, models.Role.PROMOTER_TUTOR)
def delete_entry(request: Request, internship_id: str, entry_id: str) -> None:
    register_services.delete_entry(request.state.user, internship_id, entry_id)


@router.get("/notifications")
@authenticated
def list_notifications(
    request: Request, query: Paging, read: bool | None = None
) -> common_schemas.Page[common_schemas.NotificationOutput]:
    found = register_services.notifications_of(request.state.user, read, query)
    return presenters.page(found, presenters.notification)


@router.get("/notifications/unread-count")
@authenticated
def count_unread_notifications(request: Request) -> common_schemas.UnreadCount:
    return common_schemas.UnreadCount(count=register_services.unread_count(request.state.user))


@router.post("/notifications/read-all", status_code=204, response_class=Response)
@authenticated
def read_all_notifications(request: Request) -> None:
    register_services.mark_all_read(request.state.user)


@router.post("/notifications/{notification_id}/read", status_code=204, response_class=Response)
@authenticated
def read_notification(request: Request, notification_id: str) -> None:
    register_services.mark_read(request.state.user, notification_id)


@router.get("/internships/{internship_id}/feedback")
@roles_allowed(models.Role.HOST_TUTOR, models.Role.PROMOTER_TUTOR)
def list_feedback(request: Request, internship_id: str) -> list[common_schemas.FeedbackOutput]:
    found = register_services.feedback_of(request.state.user, internship_id)
    return [presenters.feedback(row) for row in found]
