"""The OAuth2 server: Authorization Code with PKCE (S256) and rotating refresh tokens, on oauthlib.

Only the two grants and the revocation are composed here; the endpoints are in
`api/routes/common.py`. The sign-in with password (when it happened and in which epoch of the
user) follows the authorization code and then the chain of refresh tokens, and ends them.

Locks: the row of the user first, then the code or the token, as a sign-out does. Every request is
one transaction, so a code or a refresh token is used once also by two requests in parallel.
"""

import json
import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import (
    parse_qsl,
    quote,
    unquote_plus,
    urlencode,
    urlsplit,
    urlunsplit,
)

from oauthlib.common import urlencoded
from oauthlib.oauth2 import (
    AuthorizationCodeGrant,
    BearerToken,
    FatalClientError,
    InvalidGrantError,
    OAuth2Error,
    RefreshTokenGrant,
    RequestValidator,
)
from oauthlib.oauth2.rfc6749.endpoints import (
    AuthorizationEndpoint,
    RevocationEndpoint,
    TokenEndpoint,
)
from oauthlib.oauth2.rfc6749.grant_types.authorization_code import code_challenge_method_s256
from sqlalchemy import delete, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from config import settings
from tirocinio_smart import clock
from tirocinio_smart.db import atomic, one, transactional
from tirocinio_smart.models import (
    AccessToken,
    AuthorizationCode,
    LoginSession,
    OAuthClient,
    RefreshToken,
    User,
)
from tirocinio_smart.services.common.accounts import API_SCOPE, checksum, seconds_left

logger = logging.getLogger(__name__)

ALLOWED_GRANT_TYPES = ("authorization_code", "refresh_token")
# BASE64URL(SHA256(verifier)), without padding.
CODE_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
MAX_NONCE_LENGTH = 255
MAX_PARAMETERS = 1000
CODE_LIFETIME = timedelta(seconds=60)
ACCESS_TOKEN_SECONDS = 10 * 60

Answer = tuple[int, Mapping[str, str], str]  # Status, headers and body.


def _without_resource(encoded: str) -> str:
    """Drops the `resource` parameters (RFC 8707), which this server does not support. The others
    are left exactly as received."""
    return "&".join(
        pair for pair in encoded.split("&") if unquote_plus(pair.partition("=")[0]) != "resource"
    )


class AuthorizationRefused(Exception):
    """The request cannot be answered on the redirect URI of the client."""


class MalformedRequest(Exception):
    """Too many parameters, one given twice, or a NUL, which some databases cannot compare."""


@dataclass
class OAuthRequest:
    """What the server reads of a request."""

    method: str
    path: str
    query: str = ""
    form: bytes = b""
    authorization: str | None = None

    def __post_init__(self) -> None:
        self.query = _without_resource(self.query)
        # latin-1 maps every byte to itself.
        self.form = _without_resource(self.form.decode("latin-1")).encode("latin-1")

    def get_full_path(self) -> str:
        return f"{self.path}?{self.query}" if self.query else self.path

    @property
    def uri(self) -> str:
        """The path with the query, its characters oauthlib refuses percent-escaped."""
        query = self.query
        for unsafe in set(query) - urlencoded:
            query = query.replace(unsafe, quote(unsafe, safe=""))
        return f"{self.path}?{query}" if query else self.path

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": self.authorization} if self.authorization else {}


def _parameters(encoded: str | bytes) -> dict[str, str]:
    text = encoded.decode("utf-8", errors="replace") if isinstance(encoded, bytes) else encoded
    try:
        pairs = parse_qsl(text, keep_blank_values=True, max_num_fields=MAX_PARAMETERS)
    except ValueError as error:
        raise MalformedRequest from error
    parameters = dict(pairs)
    if len(parameters) != len(pairs) or any("\x00" in name + value for name, value in pairs):
        raise MalformedRequest
    return parameters


def _answer(status: int, body: str, headers: Mapping[str, str] | None = None) -> Answer:
    base = {"Content-Type": "application/json", "Cache-Control": "no-store"}
    return status, base | dict(headers or {}), body


def _error(error: str) -> Answer:
    return _answer(400, json.dumps({"error": error}))


def _trace(error: Exception) -> None:
    """Only the type: the message may hold a code, a token or an address."""
    logger.warning("OAuth2 request refused: %s", type(error).__name__)


def _is_current(user: User, issued: Any) -> bool:
    """Whether the sign-in a code or a refresh token comes from is still valid."""
    return bool(
        user.can_sign_in
        and issued.session_epoch == user.session_epoch
        and seconds_left(issued.authenticated_at)
    )


def purge_ended(session: Session) -> None:
    """Forgets the codes and tokens that can no longer be used. Call it in a transaction."""
    now = clock.now()
    ended = now - timedelta(seconds=settings.LOGIN_LIFETIME_SECONDS)
    session.execute(delete(AuthorizationCode).where(AuthorizationCode.expires_at <= now))
    session.execute(delete(AccessToken).where(AccessToken.expires_at <= now))
    # The used ones stay as long as the sign-in, to recognize them if presented again.
    session.execute(delete(RefreshToken).where(RefreshToken.authenticated_at <= ended))


def _tidy(session: Session) -> None:
    """The purge of a new authorization, in a transaction of its own: together with the insert of
    the code, whose foreign key locks the user, it could deadlock with a refresh of the same user.
    A purge the database refuses is left to the next one."""
    try:
        with atomic(session):
            purge_ended(session)
    except OperationalError as error:
        logger.warning("Purge of the ended tokens failed: %s", type(error).__name__)


class Validator(RequestValidator):
    """What oauthlib asks about clients, codes and tokens. One for each request."""

    def __init__(self, session: Session) -> None:
        self.session = session

    # Client.

    def _client(self, client_id: str | None, request: Any) -> OAuthClient | None:
        client = (
            self.session.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id))
            if client_id
            else None
        )
        request.client = client
        return client

    def validate_client_id(self, client_id, request, *args, **kwargs):
        return self._client(client_id, request) is not None

    def client_authentication_required(self, request, *args, **kwargs):
        # The clients are public, named by client_id: a secret, or an unknown client, is refused.
        # A Basic header is not read.
        if request.client_id and request.client_secret:
            return True
        return self._client(request.client_id, request) is None

    def authenticate_client(self, request, *args, **kwargs):
        return False

    def authenticate_client_id(self, client_id, request, *args, **kwargs):
        return self._client(client_id, request) is not None

    def validate_grant_type(self, client_id, grant_type, client, request, *args, **kwargs):
        return grant_type in ALLOWED_GRANT_TYPES

    def validate_response_type(self, client_id, response_type, client, request, *args, **kwargs):
        return response_type == "code"

    # Redirect URI and scopes.

    def validate_redirect_uri(self, client_id, redirect_uri, request, *args, **kwargs):
        """Exactly one of those registered, character by character."""
        scheme = redirect_uri.partition(":")[0].lower()
        return (
            redirect_uri in request.client.redirect_uris.split()
            and scheme in settings.REDIRECT_URI_SCHEMES
        )

    def get_default_redirect_uri(self, client_id, request, *args, **kwargs):
        registered = request.client.redirect_uris.split()
        return registered[0] if len(registered) == 1 else None

    def get_default_scopes(self, client_id, request, *args, **kwargs):
        return [API_SCOPE]

    def validate_scopes(self, client_id, scopes, client, request, *args, **kwargs):
        return set(scopes) <= {API_SCOPE}

    def is_pkce_required(self, client_id, request):
        return True

    # Authorization code.

    def save_authorization_code(self, client_id, code, request, *args, **kwargs):
        self.session.add(
            AuthorizationCode(
                checksum=checksum(code["code"]),
                user_id=request.user.id,
                client_id=client_id,
                redirect_uri=request.redirect_uri,
                code_challenge=request.code_challenge,
                code_challenge_method=request.code_challenge_method,
                scope=" ".join(request.scopes),
                expires_at=clock.now() + CODE_LIFETIME,
                session_epoch=request.session_epoch,
                authenticated_at=request.authenticated_at,
            )
        )
        self.session.flush()

    def _lock_user(self, user_id: uuid.UUID) -> User:
        return one(self.session, select(User).where(User.id == user_id).with_for_update())

    def _lock_owned(self, model: type, token: str, client_id: str) -> tuple[User | None, Any]:
        """The user of a code or token of this client and the row itself, locked in this order."""
        found = (model.checksum == checksum(token), model.client_id == client_id)
        user_id = self.session.scalar(select(model.user_id).where(*found))
        if user_id is None:
            return None, None
        user = self._lock_user(user_id)
        return user, self.session.scalar(select(model).where(*found).with_for_update())

    def validate_code(self, client_id, code, client, request, *args, **kwargs):
        user, grant = self._lock_owned(AuthorizationCode, code, client.client_id)
        if grant is None or grant.expires_at <= clock.now() or not _is_current(user, grant):
            return False
        request.grant = grant
        request.user = user
        request.scopes = grant.scope.split()
        request.authenticated_at = grant.authenticated_at
        request.session_epoch = grant.session_epoch
        return True

    def get_code_challenge(self, code, request):
        return request.grant.code_challenge

    def get_code_challenge_method(self, code, request):
        return request.grant.code_challenge_method

    def confirm_redirect_uri(self, client_id, code, redirect_uri, client, request, *args, **kwargs):
        return redirect_uri == request.grant.redirect_uri

    def invalidate_authorization_code(self, client_id, code, request, *args, **kwargs):
        removed = self.session.execute(
            delete(AuthorizationCode).where(AuthorizationCode.checksum == checksum(code))
        )
        if removed.rowcount != 1:  # Used meanwhile.
            raise InvalidGrantError(request=request)

    # Tokens.

    def save_bearer_token(self, token, request, *args, **kwargs):
        now = clock.now()
        # Locked and read again: a sign-out may have happened since the validation.
        user = self._lock_user(request.user.id)
        left = seconds_left(request.authenticated_at)
        if not (user.can_sign_in and user.session_epoch == request.session_epoch and left):
            raise InvalidGrantError(request=request)
        # No access token outlives the sign-in: the response carries the shortened duration.
        token["expires_in"] = min(token["expires_in"], left)
        # Seconds until the password is asked again, for the front end to warn the user.
        token["login_expires_in"] = left
        family = uuid.uuid4()
        if request.grant_type == "refresh_token":
            used = request.used_token
            family = used.family
            rotated = self.session.execute(
                update(RefreshToken)
                .where(RefreshToken.checksum == used.checksum, RefreshToken.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            if rotated.rowcount != 1:  # Rotated meanwhile.
                raise InvalidGrantError(request=request)
            self.session.execute(
                delete(AccessToken).where(AccessToken.checksum == used.access_checksum)
            )
        access_checksum = checksum(token["access_token"])
        owner = {
            "user_id": user.id,
            "client_id": request.client.client_id,
            "scope": token["scope"],
            "session_epoch": user.session_epoch,
        }
        self.session.add(
            AccessToken(
                checksum=access_checksum,
                expires_at=now + timedelta(seconds=token["expires_in"]),
                **owner,
            )
        )
        self.session.add(
            RefreshToken(
                checksum=checksum(token["refresh_token"]),
                family=family,
                access_checksum=access_checksum,
                authenticated_at=request.authenticated_at,
                **owner,
            )
        )
        self.session.flush()

    def _revoke_family(self, family: uuid.UUID) -> None:
        issued = select(RefreshToken.access_checksum).where(RefreshToken.family == family)
        self.session.execute(
            delete(AccessToken).where(AccessToken.checksum.in_(list(self.session.scalars(issued))))
        )
        self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.family == family, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=clock.now())
        )

    def validate_refresh_token(self, refresh_token, client, request, *args, **kwargs):
        user, row = self._lock_owned(RefreshToken, refresh_token, client.client_id)
        if row is None:
            return False
        if row.revoked_at is not None:
            # Used a second time, so maybe stolen: the whole chain ends. Committed at once, so
            # that no later error of this request can roll it back.
            self._revoke_family(row.family)
            self.session.commit()
            return False
        if not _is_current(user, row):
            return False
        request.used_token = row
        request.user = user
        request.authenticated_at = row.authenticated_at
        request.session_epoch = row.session_epoch
        return True

    def get_original_scopes(self, refresh_token, request, *args, **kwargs):
        return request.used_token.scope

    def rotate_refresh_token(self, request):
        return True

    # Revocation.

    def _revoke_access(self, row: AccessToken) -> None:
        """With its refresh token, which could otherwise get another access token."""
        self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.access_checksum == row.checksum, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=clock.now())
        )
        self.session.delete(row)

    def _revoke_refresh(self, row: RefreshToken) -> None:
        """With the access token issued with it."""
        if row.revoked_at is None:
            row.revoked_at = clock.now()
            self.session.execute(
                delete(AccessToken).where(AccessToken.checksum == row.access_checksum)
            )

    def revoke_token(self, token, token_type_hint, request, *args, **kwargs):
        kinds = [(AccessToken, self._revoke_access), (RefreshToken, self._revoke_refresh)]
        if token_type_hint == "refresh_token":  # noqa: S105
            kinds.reverse()
        for model, revoke in kinds:
            _, row = self._lock_owned(model, token, request.client.client_id)
            if row is not None:
                revoke(row)
                self.session.flush()
                return


def _bearer(validator: Validator) -> BearerToken:
    return BearerToken(validator, expires_in=ACCESS_TOKEN_SECONDS)


def _code_grant(validator: Validator) -> AuthorizationCodeGrant:
    grant = AuthorizationCodeGrant(validator)
    # S256 only. A request without a method means "plain" (RFC 7636), so it is refused too.
    grant._code_challenge_methods = {"S256": code_challenge_method_s256}
    return grant


def token_answer(session: Session, request: OAuthRequest) -> Answer:
    """The answer of the token endpoint (RFC 6749)."""
    try:
        parameters = _parameters(request.form)
    except MalformedRequest:
        return _error("invalid_request")
    grant_type = parameters.get("grant_type")
    if not grant_type:
        return _error("invalid_request")
    if grant_type not in ALLOWED_GRANT_TYPES:
        return _error("unsupported_grant_type")
    validator = Validator(session)
    endpoint = TokenEndpoint(
        default_grant_type="authorization_code",
        default_token_type=_bearer(validator),
        grant_types={
            "authorization_code": _code_grant(validator),
            "refresh_token": RefreshTokenGrant(validator),
        },
    )
    try:
        with atomic(session):
            headers, body, status = endpoint.create_token_response(
                request.uri, "POST", urlencode(parameters), request.headers
            )
    except OAuth2Error as error:  # Raised while saving: nothing has been saved.
        return _answer(error.status_code, error.json, error.headers)
    except ValueError as error:  # A query that cannot be decoded, or a fault of the server.
        _trace(error)
        return _error("invalid_request")
    return status, headers, body


def revocation_answer(session: Session, request: OAuthRequest) -> Answer:
    """The same for the revocation endpoint (RFC 7009)."""
    try:
        parameters = _parameters(request.form)
    except MalformedRequest:
        return _error("invalid_request")
    endpoint = RevocationEndpoint(Validator(session))
    try:
        with atomic(session):
            headers, body, status = endpoint.create_revocation_response(
                request.uri, "POST", urlencode(parameters), request.headers
            )
    except ValueError as error:  # A query that cannot be decoded, or a fault of the server.
        _trace(error)
        return _error("invalid_request")
    return status, headers, body or ""


def _with_issuer(location: str) -> str:
    """Names the server in every answer on the redirect URI (RFC 9207)."""
    parts = urlsplit(location)
    kept = [
        pair
        for pair in parts.query.split("&")
        if pair and unquote_plus(pair.partition("=")[0]) != "iss"
    ]
    kept.append(urlencode({"iss": settings.FRONTEND_URL}))
    return urlunsplit(parts._replace(query="&".join(kept)))


def _explain(error: OAuth2Error, parameters: dict[str, str]) -> None:
    """The errors oauthlib words too generically: the implicit grant, which this client may not
    use, and PKCE without S256."""
    if parameters.get("response_type") == "token":
        error.error, error.description = "unauthorized_client", ""
    elif (
        parameters.get("code_challenge_method", "plain") == "plain"
        and error.description == "Transform algorithm not supported."
    ):
        error.description = 'Unsupported "plain" code_challenge_method; use "S256".'


def authorization_redirect(session: Session, request: OAuthRequest, login: LoginSession) -> str:
    """Where to send the browser of a signed-in user: the redirect URI with a code or an error.

    There is no consent screen: only the front end gets a code.
    """
    try:
        parameters = _parameters(request.query)
    except MalformedRequest as error:
        raise AuthorizationRefused from error
    # form_post would answer with an HTML page.
    if parameters.get("response_mode", "query") != "query":
        raise AuthorizationRefused
    validator = Validator(session)
    endpoint = AuthorizationEndpoint(
        default_response_type="code",
        default_token_type=_bearer(validator),
        response_types={"code": _code_grant(validator)},
    )
    try:
        # Raises without saving anything if the client or the redirect URI are not right.
        scopes, credentials = endpoint.validate_authorization_request(
            request.uri, "GET", headers=request.headers
        )
        if credentials["client_id"] != settings.FRONTEND_CLIENT_ID:
            raise AuthorizationRefused
        challenge = parameters.get("code_challenge", "")
        nonce = parameters.get("nonce", "")
        if not CODE_CHALLENGE.fullmatch(challenge) or len(nonce) > MAX_NONCE_LENGTH:
            raise AuthorizationRefused
        del credentials["request"]
        credentials |= {
            "user": login.user,
            "authenticated_at": login.authenticated_at,
            "session_epoch": login.session_epoch,
        }
        _tidy(session)
        with atomic(session):
            headers, _, _ = endpoint.create_authorization_response(
                request.uri, "GET", scopes=scopes, credentials=credentials
            )
    except FatalClientError as error:
        raise AuthorizationRefused from error
    except ValueError as error:  # A query that cannot be decoded, or a fault of the server.
        _trace(error)
        raise AuthorizationRefused from error
    except OAuth2Error as error:  # The client and the redirect URI have been verified.
        if not error.redirect_uri:
            raise AuthorizationRefused from error
        _explain(error, parameters)
        separator = "&" if "?" in error.redirect_uri else "?"
        return _with_issuer(f"{error.redirect_uri}{separator}{error.urlencoded}")
    return _with_issuer(headers["Location"])


@transactional
def register_client(session: Session, redirect_uris: list[str]) -> None:
    """Creates or updates the client of the front end."""
    client_id = settings.FRONTEND_CLIENT_ID
    client = session.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id))
    if client is None:
        client = OAuthClient(client_id=client_id)
        session.add(client)
    client.name = "Tirocinio Smart (front end)"
    client.redirect_uris = " ".join(redirect_uris)
