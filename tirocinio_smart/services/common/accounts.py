"""Sign-in, passwords and sign-out."""

import hashlib
import ipaddress
import secrets
import unicodedata
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session, joinedload

from config import settings
from tirocinio_smart import clock, passwords
from tirocinio_smart.db import atomic, one, transactional
from tirocinio_smart.models import (
    AccessToken,
    AuthorizationCode,
    LoginSession,
    RefreshToken,
    User,
)
from tirocinio_smart.rules import RuleViolation
from tirocinio_smart.throttle import attempts, refund_attempt, register_attempt, reset_attempts
from tirocinio_smart.validators.common import password_errors

WINDOW_SECONDS = 15 * 60


MAX_ATTEMPTS = 5  # Sign-ins per address and account.


MAX_ADDRESS_ATTEMPTS = 50  # Sign-ins per address, over all accounts.


# Over all the addresses an account is slowed down, never blocked: a block would let anyone lock a
# user out.
FREE_ATTEMPTS = 10


DELAY_STEP_SECONDS = 0.5


MAX_DELAY_SECONDS = 5.0


API_SCOPE = "api"


class TooManyAttempts(Exception):
    retry_after = WINDOW_SECONDS


class WeakPassword(Exception):
    def __init__(self, codes: list[str], field: str = "password") -> None:
        super().__init__(codes)
        self.codes = codes
        self.field = field


def check_new_password(password: str, field: str = "password") -> None:
    if codes := password_errors(password):
        raise WeakPassword(codes, field)


def checksum(value: str) -> str:
    """How codes and tokens are looked up without storing them in clear."""
    return hashlib.sha256(value.encode()).hexdigest()


def seconds_left(authenticated_at: datetime) -> int:
    """How long a sign-in with password is still valid, 0 once it has ended."""
    end = authenticated_at + timedelta(seconds=settings.LOGIN_LIFETIME_SECONDS)
    return max(0, int((end - clock.now()).total_seconds()))


def _normalize(email: str) -> str:
    return unicodedata.normalize("NFKC", email).strip().lower()


def _account_key(session: Session, email: str) -> str:
    """The account a normalized email is going to find, however the client spelled it."""
    # The database may match more spellings (accents, under some collations).
    user_id = session.scalar(select(User.id).where(User.email == email))
    return f"user:{user_id}" if user_id else f"email:{email}"


def network_of(address: str) -> str:
    """The address, or its /64 network for IPv6: a single customer usually has all of it."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ipaddress.ip_network((ip, 64), strict=False)) if ip.version == 6 else str(ip)


def limit(session: Session, key: str, maximum: int, account: str = "") -> None:
    """Counts an attempt of this window, and refuses it beyond the maximum."""
    if not register_attempt(session, key, maximum, WINDOW_SECONDS, account):
        raise TooManyAttempts


def login_delay(session: Session, email: str) -> float:
    """How long to wait before checking a password of this account."""
    key = _account_key(session, _normalize(email))
    excess = attempts(session, key) - FREE_ATTEMPTS
    return min(max(0, excess) * DELAY_STEP_SECONDS, MAX_DELAY_SECONDS)


def _authenticate(session: Session, email: str, password: str) -> User | None:
    user = session.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None:
        passwords.spend_time(password)  # The time of the answer must not tell who exists.
        return None
    return user if user.check_password(password) and user.is_active else None


def _upgrade_hash(session: Session, user: User, password: str) -> None:
    """Hashes again, at today's cost, a password just verified. It is the same password: the
    sign-ins stay, and so does the expiry of a temporary one."""
    if not passwords.is_outdated(user.password):
        return
    statement = (
        update(User)
        # Not over a password that somebody else has set meanwhile.
        .where(User.id == user.id, User.password == user.password)
        # The epoch is named so that it is not raised (models.common).
        .values(password=passwords.hash_password(password), session_epoch=User.session_epoch)
    )
    with atomic(session):
        session.execute(statement)


def check_password(session: Session, email: str, password: str, address: str) -> User | None:
    """The active user with these credentials, or None. Limits the attempts, unless they succeed."""
    email = _normalize(email)
    network = network_of(address)
    address_key = f"address:{network}"
    # Checked first, so that a blocked address cannot create more counters.
    limit(session, address_key, MAX_ADDRESS_ATTEMPTS)
    account_key = _account_key(session, email)
    pair_key = f"account:{network}|{account_key}"
    # Counted before checking the password, so parallel requests cannot skip the limit.
    limit(session, pair_key, MAX_ATTEMPTS, account_key)
    register_attempt(session, account_key, 1_000_000, WINDOW_SECONDS)  # See login_delay.

    user = _authenticate(session, email, password)  # None also for inactive users.
    if user:
        _upgrade_hash(session, user, password)
        reset_attempts(session, pair_key)
        refund_attempt(session, address_key)
        refund_attempt(session, account_key)
    return user


@transactional
def start_login(session: Session, user: User, previous: str | None = None) -> str:
    """Records a sign-in with password and returns the secret for its cookie."""
    token = secrets.token_urlsafe(32)
    now = clock.now()
    session.execute(
        delete(LoginSession).where(
            or_(LoginSession.expires_at <= now, LoginSession.digest == checksum(previous or ""))
        )
    )
    session.add(
        LoginSession(
            digest=checksum(token),
            user_id=user.id,
            session_epoch=user.session_epoch,
            authenticated_at=now,
            expires_at=now + timedelta(seconds=settings.LOGIN_LIFETIME_SECONDS),
        )
    )
    user.last_login = now
    return token


def find_login(session: Session, token: str | None) -> LoginSession | None:
    """The sign-in of a cookie, if it is still valid."""
    if not token:
        return None
    login = session.scalar(
        select(LoginSession)
        .options(joinedload(LoginSession.user))
        .where(LoginSession.digest == checksum(token))
    )
    if (
        login
        and login.user.can_sign_in
        and login.session_epoch == login.user.session_epoch
        and seconds_left(login.authenticated_at)
    ):
        return login
    return None


def user_for_access_token(session: Session, raw_token: str) -> User | None:
    """The active user of a valid access token."""
    token = session.scalar(
        select(AccessToken)
        .options(joinedload(AccessToken.user))
        .where(
            AccessToken.checksum == checksum(raw_token),
            AccessToken.client_id == settings.FRONTEND_CLIENT_ID,
        )
    )
    if not (
        token
        and token.expires_at > clock.now()
        and API_SCOPE in token.scope.split()
        and token.user.can_sign_in
        and token.session_epoch == token.user.session_epoch
    ):
        return None
    return token.user


@transactional
def sign_out_everywhere(session: Session, user: User) -> None:
    """Ends every sign-in, code and token of the user. Safe to repeat."""
    # First the epoch: it invalidates everything, also what is being issued right now, and it keeps
    # the user row locked until the end (see tirocinio_smart.oauth.Validator.save_bearer_token).
    session.execute(
        update(User).where(User.id == user.id).values(session_epoch=User.session_epoch + 1)
    )
    session.refresh(user, ["session_epoch"])
    # Then what is left is removed.
    for model in (LoginSession, AuthorizationCode, RefreshToken, AccessToken):
        session.execute(delete(model).where(model.user_id == user.id))


def change_password(session: Session, user: User, current: str, new: str) -> str:
    """Sets the new password, ends every sign-in and token, and returns the secret of the cookie of
    a new sign-in."""
    # Taken now: the locked read below refreshes this same object.
    epoch = user.session_epoch
    key = f"password:{user.pk}"
    limit(session, key, MAX_ATTEMPTS, f"user:{user.pk}")
    with atomic(session):
        locked = one(session, select(User).where(User.id == user.id).with_for_update())
        # A sign-out may have happened since the token was checked.
        if not (locked.is_active and locked.session_epoch == epoch):
            raise RuleViolation("FORBIDDEN")
        if not locked.check_password(current):
            raise RuleViolation("WRONG_PASSWORD")
        check_new_password(new, "newPassword")
        locked.set_password(new)
        sign_out_everywhere(session, locked)
    reset_attempts(session, key)
    return start_login(session, locked)
