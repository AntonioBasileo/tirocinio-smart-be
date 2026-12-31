"""Endpoints used by more than one role, and the public ones."""

import asyncio
from datetime import time
from typing import Annotated, Any
from urllib.parse import urlencode

from django.conf import settings
from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from api import presenters
from api.auth import (
    AUTHORIZE_PATH,
    COOKIE,
    INVITATION_ACCEPT_PATH,
    INVITATION_LOOKUP_PATH,
    LOGIN_PATH,
    LOGOUT_PATH,
    REGISTER_PATH,
    RESET_CONFIRM_PATH,
    RESET_REQUEST_PATH,
    REVOKE_PATH,
    TOKEN_PATH,
    VERIFY_EMAIL_PATH,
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
    require_role,
)
from api.schemas import common as common_schemas
from api.schemas import student as student_schemas
from tirocinio import models, oauth
from tirocinio.services import student as student_services
from tirocinio.services.common import accounts as accounts_services
from tirocinio.services.common import catalog as catalog_services
from tirocinio.services.common import internships as internships_services
from tirocinio.services.common import invitations as invitations_services
from tirocinio.services.common import lookups as lookups_services
from tirocinio.services.common import register as register_services

public = APIRouter(route_class=DatabaseRoute)  # Reached without a token.
router = protected_router()


async def _slow_down(credentials: common_schemas.LoginInput) -> common_schemas.LoginInput:
    """Waits here, in the event loop, so that no thread is held. It hands over the body, which is
    declared only here."""
    delay = await run_in_threadpool(
        with_connection(accounts_services.login_delay), credentials.email
    )
    if delay:
        await asyncio.sleep(delay)
    return credentials


@public.post(LOGIN_PATH, dependencies=[JSON])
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
        raise ApiError(401, "INVALID_CREDENTIALS", "Email o password non corretti")
    set_login_cookie(response, accounts_services.start_login(user, request.cookies.get(COOKIE)))
    return presenters.user(user)


@public.post(LOGOUT_PATH, status_code=204, response_class=Response)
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


@public.post(RESET_REQUEST_PATH, status_code=202, dependencies=[JSON])
def request_password_reset(
    request: Request, tasks: BackgroundTasks, reset: common_schemas.PasswordResetRequest
) -> None:
    """The same answer whether the account exists or not."""
    if accounts_services.count_reset_request(reset.email, address(request)):
        tasks.add_task(with_connection(accounts_services.send_password_reset), reset.email)


@public.post(
    RESET_CONFIRM_PATH,
    status_code=204,
    response_class=Response,
    dependencies=[JSON],
)
def confirm_password_reset(
    request: Request, reset: common_schemas.PasswordResetConfirmation
) -> None:
    """Sets the new password and signs the user out everywhere, tokens included."""
    accounts_services.reset_password(reset.token, reset.password, address(request))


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
def token(request: Request, form: Annotated[bytes, Depends(_form)]) -> Response:
    """OAuth2 token endpoint: grants `authorization_code` and `refresh_token`."""
    status, headers, body = oauth.token_answer(_oauth_request(request, form))
    return Response(body, status_code=status, headers=dict(headers))


@public.post(
    REVOKE_PATH, openapi_extra=_form_body("token", "client_id", optional=("token_type_hint",))
)
def revoke_token(request: Request, form: Annotated[bytes, Depends(_form)]) -> Response:
    """OAuth2 revocation endpoint (RFC 7009). It is not a sign-out."""
    status, headers, body = oauth.revocation_answer(_oauth_request(request, form))
    media_type = "application/json" if body else None
    return Response(body, status_code=status, headers=dict(headers), media_type=media_type)


@router.get("/me")
def me(request: Request) -> common_schemas.User:
    return presenters.user(request.state.user)


@router.post("/me/password", status_code=204, response_class=Response, dependencies=[JSON])
def change_password(request: Request, change: common_schemas.PasswordChange) -> Response:
    """Ends every session and token, and sets the cookie of a new sign-in."""
    token = accounts_services.change_password(
        request.state.user, change.current_password, change.new_password
    )
    response = Response(status_code=204)
    set_login_cookie(response, token)
    return response


@public.post(REGISTER_PATH, status_code=202, dependencies=[JSON])
def sign_up(
    request: Request, tasks: BackgroundTasks, body: student_schemas.RegistrationRequest
) -> None:
    """The same answer for every email: everything else happens afterwards."""
    if student_services.count_request(body.email, address(request)):
        tasks.add_task(with_connection(student_services.send_verification), body.email)


@public.post(VERIFY_EMAIL_PATH, status_code=204, response_class=Response, dependencies=[JSON])
def verify_email(request: Request, body: student_schemas.Verification) -> None:
    """Creates the account of the student. It does not sign in."""
    student_services.complete(**body.model_dump(), address=address(request))


@public.post(INVITATION_LOOKUP_PATH, dependencies=[JSON])
def lookup_invitation(
    request: Request, body: common_schemas.InvitationToken
) -> common_schemas.Invitation:
    user = invitations_services.invited_user(body.token, address(request))
    company = getattr(user, "company", None)
    return common_schemas.Invitation(
        email=user.email,
        role=user.role,
        first_name=user.first_name,
        last_name=user.last_name,
        company_name=company.name if company else None,
    )


@public.post(INVITATION_ACCEPT_PATH, status_code=204, response_class=Response, dependencies=[JSON])
def accept_invitation(request: Request, body: common_schemas.InvitationAcceptance) -> None:
    invitations_services.accept_invitation(
        body.token, body.first_name, body.last_name, body.password, address(request)
    )


OFFER_EDITORS = require_role(models.Role.COMPANY, models.Role.ADMIN)


@router.get("/offers")
def list_offers(
    request: Request,
    query: Paging,
    degree_level: Annotated[models.DegreeLevel | None, Query(alias="degreeLevel")] = None,
    company_id: Annotated[str | None, Query(alias="companyId")] = None,
    status: models.Offer.Status | None = None,
) -> common_schemas.Page[common_schemas.OfferOutput]:
    found = catalog_services.list_offers(
        request.state.user, query, degree_level, company_id, status
    )
    return presenters.page(found, presenters.offer)


@router.get("/offers/{offer_id}")
def get_offer(request: Request, offer_id: str) -> common_schemas.OfferOutput:
    return presenters.offer(
        lookups_services.get(catalog_services.visible_offers(request.state.user), offer_id)
    )


@router.get("/offers/{offer_id}/pending-requests", dependencies=[OFFER_EDITORS])
def offer_pending_requests(request: Request, offer_id: str) -> common_schemas.PendingRequests:
    """For the confirmation before an offer is closed. A company only counts what it can see."""
    offer = lookups_services.get(catalog_services.visible_offers(request.state.user), offer_id)
    count = catalog_services.pending_requests(request.state.user, offer=offer)
    return common_schemas.PendingRequests(count=count)


@router.post("/offers", status_code=201, dependencies=[OFFER_EDITORS, JSON])
def create_offer(request: Request, body: common_schemas.OfferInput) -> common_schemas.OfferOutput:
    data = body.model_dump(exclude={"company_id"})
    return presenters.offer(
        catalog_services.create_offer(request.state.user, body.company_id, data)
    )


@router.put("/offers/{offer_id}", dependencies=[OFFER_EDITORS, JSON])
def update_offer(
    request: Request, offer_id: str, body: common_schemas.OfferInput
) -> common_schemas.OfferOutput:
    data = body.model_dump(exclude={"company_id"})
    return presenters.offer(catalog_services.update_offer(request.state.user, offer_id, data))


@router.get("/settings/internship-hours")
def get_default_hours() -> common_schemas.HourDefaultsOutput:
    return common_schemas.HourDefaultsOutput.model_validate(catalog_services.default_hours())


PROPOSAL_READERS = require_role(models.Role.STUDENT, models.Role.PROFESSOR)


PROFESSOR_LIST_READERS = require_role(models.Role.STUDENT, models.Role.ADMIN)


@router.get("/professors", dependencies=[PROFESSOR_LIST_READERS])
def list_professors(request: Request) -> list[common_schemas.Professor]:
    """The email, to tell apart people with the same name, only for the administrator."""
    with_email = request.state.user.role == models.Role.ADMIN
    return [presenters.professor(user, with_email) for user in internships_services.professors()]


@router.get("/proposals", dependencies=[PROPOSAL_READERS])
def list_proposals(
    request: Request,
    student_id: Annotated[str | None, Query(alias="studentId")] = None,
) -> list[common_schemas.ProposalOutput]:
    found = internships_services.list_proposals(request.state.user, student_id)
    return [presenters.proposal(row) for row in found]


def no_recommendations() -> common_schemas.Recommendations:
    """The AI part is not developed yet."""
    return common_schemas.Recommendations(status="UNAVAILABLE", generated_at=None, items=[])


DECIDERS = require_role(models.Role.PROFESSOR, models.Role.COMPANY)


@router.get("/internships")
def list_internships(
    request: Request,
    query: Paging,
    status: Annotated[list[models.Internship.Status] | None, Query()] = None,
) -> common_schemas.Page[common_schemas.InternshipOutput]:
    found = internships_services.list_internships(request.state.user, query, status)
    return presenters.page(found, presenters.internship)


@router.get("/internships/{internship_id}")
def get_internship(request: Request, internship_id: str) -> common_schemas.InternshipOutput:
    return presenters.internship(internships_services.internship(request.state.user, internship_id))


@router.post("/internships/{internship_id}/approve", dependencies=[DECIDERS])
def approve_internship(request: Request, internship_id: str) -> common_schemas.InternshipOutput:
    return presenters.internship(internships_services.approve(request.state.user, internship_id))


@router.post("/internships/{internship_id}/reject", dependencies=[DECIDERS, JSON])
def reject_internship(
    request: Request, internship_id: str, body: common_schemas.Rejection
) -> common_schemas.InternshipOutput:
    found = internships_services.reject(request.state.user, internship_id, body.reason)
    return presenters.internship(found)


REGISTER_READERS = require_role(models.Role.STUDENT, models.Role.PROFESSOR, models.Role.COMPANY)


REGISTER_WRITERS = require_role(models.Role.STUDENT, models.Role.PROFESSOR)


def _entry_fields(body: common_schemas.EntryInput) -> tuple[Any, time, time, str]:
    start, end = time.fromisoformat(body.start_time), time.fromisoformat(body.end_time)
    return body.date, start, end, body.activity


@router.get(REGISTER, dependencies=[REGISTER_READERS])
def get_register(request: Request, internship_id: str) -> common_schemas.Register:
    return presenters.register(*register_services.read_register(request.state.user, internship_id))


@router.post(REGISTER + "/entries", status_code=201, dependencies=[REGISTER_WRITERS, JSON])
def add_entry(
    request: Request, internship_id: str, body: common_schemas.EntryInput
) -> common_schemas.Entry:
    entry = register_services.add_entry(request.state.user, internship_id, *_entry_fields(body))
    return presenters.entry(entry)


@router.put(REGISTER + "/entries/{entry_id}", dependencies=[REGISTER_WRITERS, JSON])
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
    dependencies=[REGISTER_WRITERS],
)
def delete_entry(request: Request, internship_id: str, entry_id: str) -> None:
    register_services.delete_entry(request.state.user, internship_id, entry_id)


FEEDBACK_READERS = require_role(models.Role.COMPANY, models.Role.PROFESSOR)


@router.get("/notifications")
def list_notifications(request: Request) -> list[common_schemas.NotificationOutput]:
    return [
        presenters.notification(n) for n in register_services.notifications_of(request.state.user)
    ]


@router.post("/notifications/{notification_id}/read", status_code=204, response_class=Response)
def read_notification(request: Request, notification_id: str) -> None:
    register_services.mark_read(request.state.user, notification_id)


@router.get("/internships/{internship_id}/feedback", dependencies=[FEEDBACK_READERS])
def list_feedback(request: Request, internship_id: str) -> list[common_schemas.FeedbackOutput]:
    found = register_services.feedback_of(request.state.user, internship_id)
    return [presenters.feedback(row) for row in found]
