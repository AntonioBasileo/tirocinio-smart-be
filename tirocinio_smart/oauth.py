"""The OAuth2 server: Authorization Code with PKCE, on the validator and backend of
django-oauth-toolkit. Its views and URLs are not used: the endpoints are in `api/routes/common.py`.

The sign-in with password (when it happened and in which epoch of the user) follows the
authorization code and then the chain of refresh tokens. Whatever lacks it is refused.
"""

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import unquote_plus, urlencode

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, TooManyFieldsSent
from django.db import transaction
from django.http import QueryDict
from django.utils import timezone
from oauth2_provider.exceptions import FatalClientError, OAuthToolkitError
from oauth2_provider.models import get_application_model, get_refresh_token_model
from oauth2_provider.oauth2_backends import get_oauthlib_core
from oauth2_provider.oauth2_validators import OAuth2Validator
from oauthlib.oauth2 import InvalidGrantError

from tirocinio_smart.models import AccessEpoch, CodeLogin, LoginSession, RefreshFamily, User
from tirocinio_smart.services.common.accounts import checksum, seconds_left

logger = logging.getLogger(__name__)

ALLOWED_GRANT_TYPES = {"authorization_code", "refresh_token"}
# BASE64URL(SHA256(verifier)), without padding.
CODE_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
MAX_NONCE_LENGTH = 255  # The column of django-oauth-toolkit.

Answer = tuple[int, Mapping[str, str], str]  # Status, headers and body.


def _without_resource(encoded: str) -> str:
    """Drops the `resource` parameters (RFC 8707), which this server does not support. The others
    are left exactly as received."""
    return "&".join(
        pair for pair in encoded.split("&") if unquote_plus(pair.partition("=")[0]) != "resource"
    )


class AuthorizationRefused(Exception):
    """The request cannot be answered on the redirect URI of the client."""


@dataclass
class OAuthRequest:
    """What the backend of django-oauth-toolkit reads of a request, with its attribute names."""

    method: str
    path: str
    query: str = ""
    form: bytes = b""
    secure: bool = True
    authorization: str | None = None
    user: User | None = None
    META: dict[str, str] = field(init=False)

    def __post_init__(self) -> None:
        self.query = _without_resource(self.query)
        # latin-1 maps every byte to itself.
        self.form = _without_resource(self.form.decode("latin-1")).encode("latin-1")
        self.META = {"HTTP_AUTHORIZATION": self.authorization} if self.authorization else {}

    def get_full_path(self) -> str:
        return f"{self.path}?{self.query}" if self.query else self.path

    def is_secure(self) -> bool:
        return self.secure

    @property
    def GET(self) -> QueryDict:
        return QueryDict(self.query, encoding="utf-8")

    @property
    def POST(self) -> QueryDict:
        return QueryDict(self.form, encoding="utf-8")


def _is_malformed(parameters: QueryDict) -> bool:
    # Some databases cannot even compare a NUL character.
    return any("\x00" in value for _, values in parameters.lists() for value in values)


def _error(error: str) -> Answer:
    headers = {"Content-Type": "application/json", "Cache-Control": "no-store"}
    return 400, headers, json.dumps({"error": error})


def _trace(error: Exception) -> None:
    """Only the type: the message may hold a code, a token or an address."""
    logger.warning("OAuth2 request refused: %s", type(error).__name__)


def token_answer(request: OAuthRequest) -> Answer:
    """The answer of the token endpoint (RFC 6749)."""
    try:
        parameters = request.POST
    except TooManyFieldsSent:
        return _error("invalid_request")
    grant_type = parameters.get("grant_type")
    if not grant_type or _is_malformed(parameters):
        return _error("invalid_request")
    if grant_type not in ALLOWED_GRANT_TYPES:
        return _error("unsupported_grant_type")
    try:
        _, headers, body, status = get_oauthlib_core().create_token_response(request)
    except ObjectDoesNotExist:
        # A sign-out removed the code or the token while they were being exchanged.
        return _error("invalid_grant")
    except ValueError as error:  # A query that cannot be decoded, or a fault of the server.
        _trace(error)
        return _error("invalid_request")
    return status, headers, body


def revocation_answer(request: OAuthRequest) -> Answer:
    """The same for the revocation endpoint (RFC 7009)."""
    try:
        if _is_malformed(request.POST):
            return _error("invalid_request")
    except TooManyFieldsSent:
        return _error("invalid_request")
    try:
        _, headers, body, status = get_oauthlib_core().create_revocation_response(request)
    except ValueError as error:  # A query that cannot be decoded, or a fault of the server.
        _trace(error)
        return _error("invalid_request")
    return status, headers, body or ""


def _error_redirect(error: OAuthToolkitError) -> str:
    """The redirect URI with the error, once the client and the URI have been verified."""
    oauthlib_error = error.oauthlib_error
    redirect_uri = oauthlib_error.redirect_uri
    if not redirect_uri:
        raise AuthorizationRefused
    separator = "&" if "?" in redirect_uri else "?"
    issuer = urlencode({"iss": settings.OAUTH2_PROVIDER["OIDC_ISS_ENDPOINT"]})
    return f"{redirect_uri}{separator}{oauthlib_error.urlencoded}&{issuer}"


def authorization_redirect(request: OAuthRequest, login: LoginSession) -> str:
    """Where to send the browser of a signed-in user: the redirect URI with a code or an error.

    There is no consent screen: only the front end, registered to skip it, gets a code.
    """
    try:
        parameters = request.GET
    except TooManyFieldsSent as error:
        raise AuthorizationRefused from error
    # form_post would answer with an HTML page.
    if _is_malformed(parameters) or parameters.get("response_mode", "query") != "query":
        raise AuthorizationRefused
    core = get_oauthlib_core()
    try:
        scopes, credentials = core.validate_authorization_request(request)
        client = get_application_model().objects.get(client_id=credentials["client_id"])
        if client.client_id != settings.FRONTEND_CLIENT_ID or not client.skip_authorization:
            raise AuthorizationRefused
        challenge = parameters.get("code_challenge", "")
        nonce = parameters.get("nonce", "")
        if not CODE_CHALLENGE.fullmatch(challenge) or len(nonce) > MAX_NONCE_LENGTH:
            raise AuthorizationRefused
        credentials["authenticated_at"] = login.authenticated_at.isoformat()
        credentials["session_epoch"] = login.session_epoch
        uri, *_ = core.create_authorization_response(request, scopes, credentials, True)
    except FatalClientError as error:
        raise AuthorizationRefused from error
    except ValueError as error:  # A query that cannot be decoded, or a fault of the server.
        _trace(error)
        raise AuthorizationRefused from error
    except OAuthToolkitError as error:
        return _error_redirect(error)
    return uri


def _purge_ended() -> None:
    now = timezone.now()
    ended = now - timedelta(seconds=settings.LOGIN_LIFETIME_SECONDS)
    CodeLogin.objects.filter(authenticated_at__lte=ended).delete()
    RefreshFamily.objects.filter(authenticated_at__lte=ended).delete()
    AccessEpoch.objects.filter(expires_at__lte=now).delete()


def _is_current(user: User, login: CodeLogin | RefreshFamily | None) -> bool:
    return bool(
        user.can_sign_in
        and login
        and login.session_epoch == user.session_epoch
        and seconds_left(login.authenticated_at)
    )


class Validator(OAuth2Validator):
    """Refuses inactive users and ends every token with the sign-in it comes from."""

    def save_authorization_code(
        self, client_id: str, code: dict, request: Any, *args: Any, **kwargs: Any
    ) -> None:
        # authenticated_at and session_epoch come from authorization_redirect().
        with transaction.atomic():
            super().save_authorization_code(client_id, code, request, *args, **kwargs)
            _purge_ended()
            CodeLogin.objects.create(
                code_checksum=checksum(code["code"]),
                session_epoch=request.session_epoch,
                authenticated_at=datetime.fromisoformat(request.authenticated_at),
            )

    def validate_code(
        self, client_id: str, code: str, client: Any, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        if not super().validate_code(client_id, code, client, request, *args, **kwargs):
            return False
        login = CodeLogin.objects.filter(code_checksum=checksum(code)).first()
        if not _is_current(request.user, login):
            return False
        request.authenticated_at = login.authenticated_at
        request.session_epoch = login.session_epoch
        return True

    def validate_refresh_token(
        self, refresh_token: str, client: Any, request: Any, *args: Any, **kwargs: Any
    ) -> bool:
        if not super().validate_refresh_token(
            refresh_token, client, request, *args, **kwargs
        ) or not (request.user):
            return False
        family = RefreshFamily.objects.filter(
            family=request.refresh_token_instance.token_family
        ).first()
        if not _is_current(request.user, family):
            return False
        request.authenticated_at = family.authenticated_at
        request.session_epoch = family.session_epoch
        return True

    def save_bearer_token(self, token: dict, request: Any, *args: Any, **kwargs: Any) -> None:
        with transaction.atomic():
            # Locked and checked again: a sign-out may have happened since the validation.
            user = User.objects.select_for_update().get(pk=request.user.pk)
            left = seconds_left(request.authenticated_at)
            if not (user.can_sign_in and user.session_epoch == request.session_epoch and left):
                raise InvalidGrantError(request=request)
            # No access token outlives the sign-in: the response carries the shortened duration.
            token["expires_in"] = min(token["expires_in"], left)
            # Seconds until the password is asked again, for the front end to warn the user.
            token["login_expires_in"] = left
            super().save_bearer_token(token, request, *args, **kwargs)
            AccessEpoch.objects.create(
                token_checksum=checksum(token["access_token"]),
                session_epoch=user.session_epoch,
                expires_at=timezone.now() + timedelta(seconds=token["expires_in"]),
            )
            if request.grant_type == "authorization_code":
                issued = get_refresh_token_model().objects.get(
                    token_checksum=checksum(token["refresh_token"])
                )
                RefreshFamily.objects.create(
                    family=issued.token_family,
                    session_epoch=user.session_epoch,
                    authenticated_at=request.authenticated_at,
                )
