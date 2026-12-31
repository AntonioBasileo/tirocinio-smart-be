"""Sign-in, passwords and their recovery, sign-out."""

import hashlib
import ipaddress
import logging
import secrets
import unicodedata
from datetime import datetime, timedelta
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth.models import update_last_login
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_grant_model, get_refresh_token_model

from tirocinio.models import (
    AccessEpoch,
    LoginSession,
    OneTimeToken,
    User,
)
from tirocinio.rules import RuleViolation
from tirocinio.throttle import attempts, refund_attempt, register_attempt, reset_attempts

logger = logging.getLogger(__name__)


WINDOW_SECONDS = 15 * 60


MAX_ATTEMPTS = 5  # Sign-ins per address and account.


MAX_ADDRESS_ATTEMPTS = 50  # Sign-ins per address, over all accounts.


# Over all the addresses an account is slowed down, never blocked: a block would let anyone lock a
# user out.
FREE_ATTEMPTS = 10


DELAY_STEP_SECONDS = 0.5


MAX_DELAY_SECONDS = 5.0


MAX_RESET_REQUESTS = 10  # Per address.


MAX_RESET_EMAILS = 3  # Per account: beyond it, the answer is the same but nothing is sent.


MAX_RESET_CONFIRMATIONS = 20  # Per address.


RESET_LIFETIME = timedelta(hours=1)


class TooManyAttempts(Exception):
    retry_after = WINDOW_SECONDS


class InvalidToken(Exception):
    """A token that does not exist, has expired or has already been used."""


class WeakPassword(Exception):
    def __init__(self, codes: list[str], field: str = "password") -> None:
        super().__init__(codes)
        self.codes = codes
        self.field = field


def check_new_password(password: str, user: User, field: str = "password") -> None:
    try:
        validate_password(password, user)
    except ValidationError as error:
        raise WeakPassword([item.code for item in error.error_list], field) from error


def checksum(value: str) -> str:
    """How codes and tokens are looked up without storing them in clear."""
    return hashlib.sha256(value.encode()).hexdigest()


def seconds_left(authenticated_at: datetime) -> int:
    """How long a sign-in with password is still valid, 0 once it has ended."""
    end = authenticated_at + timedelta(seconds=settings.LOGIN_LIFETIME_SECONDS)
    return max(0, int((end - timezone.now()).total_seconds()))


def _normalize(email: str) -> str:
    return unicodedata.normalize("NFKC", email).strip().lower()


def _account_key(email: str) -> str:
    """The account a normalized email is going to find, however the client spelled it."""
    # The database may match more spellings (accents, under some collations).
    user = User.objects.filter(email=email).only("pk").first()
    return f"user:{user.pk}" if user else f"email:{email}"


def network_of(address: str) -> str:
    """The address, or its /64 network for IPv6: a single customer usually has all of it."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ipaddress.ip_network((ip, 64), strict=False)) if ip.version == 6 else str(ip)


def limit(key: str, maximum: int) -> None:
    """Counts an attempt of this window, and refuses it beyond the maximum."""
    if not register_attempt(key, maximum, WINDOW_SECONDS):
        raise TooManyAttempts


def login_delay(email: str) -> float:
    """How long to wait before checking a password of this account."""
    excess = attempts(_account_key(_normalize(email))) - FREE_ATTEMPTS
    return min(max(0, excess) * DELAY_STEP_SECONDS, MAX_DELAY_SECONDS)


def check_password(email: str, password: str, address: str) -> User | None:
    """The active user with these credentials, or None. Limits the attempts, unless they succeed."""
    email = _normalize(email)
    network = network_of(address)
    address_key = f"address:{network}"
    # Checked first, so that a blocked address cannot create more counters.
    limit(address_key, MAX_ADDRESS_ATTEMPTS)
    account_key = _account_key(email)
    pair_key = f"account:{network}|{account_key}"
    # Counted before checking the password, so parallel requests cannot skip the limit.
    limit(pair_key, MAX_ATTEMPTS)
    register_attempt(account_key, 1_000_000, WINDOW_SECONDS)  # Only counted, see login_delay.

    user = authenticate(username=email, password=password)  # None also for inactive users.
    if user:
        reset_attempts(pair_key)
        refund_attempt(address_key)
        refund_attempt(account_key)
    return user


def start_login(user: User, previous: str | None = None) -> str:
    """Records a sign-in with password and returns the secret for its cookie."""
    token = secrets.token_urlsafe(32)
    now = timezone.now()
    ended = Q(expires_at__lte=now)
    LoginSession.objects.filter(ended | Q(digest=checksum(previous or ""))).delete()
    LoginSession.objects.create(
        digest=checksum(token),
        user=user,
        session_epoch=user.session_epoch,
        authenticated_at=now,
        expires_at=now + timedelta(seconds=settings.LOGIN_LIFETIME_SECONDS),
    )
    update_last_login(None, user)
    return token


def find_login(token: str | None) -> LoginSession | None:
    """The sign-in of a cookie, if it is still valid."""
    if not token:
        return None
    login = LoginSession.objects.select_related("user").filter(digest=checksum(token)).first()
    if (
        login
        and login.user.is_active
        and login.session_epoch == login.user.session_epoch
        and seconds_left(login.authenticated_at)
    ):
        return login
    return None


def user_for_access_token(raw_token: str) -> User | None:
    """The active user of a valid access token. `user.company` is already loaded."""
    token_checksum = checksum(raw_token)
    token = (
        get_access_token_model()
        .objects.select_related("user", "user__company")
        .filter(token_checksum=token_checksum, application__client_id=settings.FRONTEND_CLIENT_ID)
        .first()
    )
    if not (token and token.is_valid(["api"]) and token.user and token.user.is_active):
        return None
    current = AccessEpoch.objects.filter(
        token_checksum=token_checksum, session_epoch=token.user.session_epoch
    )
    return token.user if current.exists() else None


@transaction.atomic
def sign_out_everywhere(user: User) -> None:
    """Ends every sign-in, code and token of the user. Safe to repeat."""
    # First the epoch: it invalidates everything, also what is being issued right now, and it keeps
    # the user row locked until the end (see tirocinio.oauth.Validator.save_bearer_token).
    User.objects.filter(pk=user.pk).update(session_epoch=F("session_epoch") + 1)
    user.refresh_from_db(fields=["session_epoch"])
    # Then what is left is removed.
    LoginSession.objects.filter(user=user).delete()
    owned = {"user": user, "application__client_id": settings.FRONTEND_CLIENT_ID}
    get_grant_model().objects.filter(**owned).delete()
    refresh_tokens = get_refresh_token_model().objects.filter(revoked__isnull=True, **owned)
    # Read again after each pass: a concurrent rotation may have added a successor.
    while live := list(refresh_tokens.all()):
        for token in live:
            token.revoke()
    get_access_token_model().objects.filter(**owned).delete()


def count_reset_request(email: str, address: str) -> bool:
    """Limits the requests of a password reset. Whether an email may be sent, which the answer must
    not reveal. It does the same work whether the account exists or not."""
    limit(f"reset:{network_of(address)}", MAX_RESET_REQUESTS)
    key = f"reset-email:{_account_key(_normalize(email))}"
    return register_attempt(key, MAX_RESET_EMAILS, WINDOW_SECONDS)


def send_password_reset(email: str) -> None:
    """Emails a link to the active user with this address, if any. Run after the answer, so that its
    duration does not tell whether the account exists."""
    try:
        user = User.objects.filter(email=_normalize(email), status=User.Status.ACTIVE).first()
        if not user:
            return
        token = secrets.token_urlsafe(32)
        with transaction.atomic():
            # Only the last link works.
            OneTimeToken.objects.filter(
                user=user, purpose=OneTimeToken.Purpose.PASSWORD_RESET
            ).delete()
            OneTimeToken.objects.create(
                user=user,
                purpose=OneTimeToken.Purpose.PASSWORD_RESET,
                token_hash=checksum(token),
                session_epoch=user.session_epoch,
                expires_at=timezone.now() + RESET_LIFETIME,
            )
        # The address of the front end comes from the configuration, never from the request.
        link = f"{settings.FRONTEND_URL}/reimposta-password#token={quote(token, safe='')}"
        send_mail(
            "Reimposta la password di Tirocinio Smart",
            "Per scegliere una nuova password apri questo link, valido per un'ora:\n\n"
            f"{link}\n\nSe non l'hai chiesto tu, ignora questa email.",
            None,  # DEFAULT_FROM_EMAIL
            [user.email],  # The stored address, not the one received.
        )
    except Exception as error:
        # Only the type: the message of a mail error holds the address.
        logger.error("Password reset email not sent: %s", type(error).__name__)


def reset_password(token: str, password: str, address: str) -> None:
    """Sets the password with a token received by email, and signs the user out everywhere."""
    network = network_of(address)
    limit(f"reset-confirm:{network}", MAX_RESET_CONFIRMATIONS)
    if not token.isascii():
        raise InvalidToken
    now = timezone.now()
    unused = OneTimeToken.objects.filter(
        purpose=OneTimeToken.Purpose.PASSWORD_RESET, used_at__isnull=True, expires_at__gt=now
    )
    record = unused.select_related("user").filter(token_hash=checksum(token)).first()
    # A new epoch (sign-out, deactivation, new password) cancels the link.
    if not (record and record.user.is_active and record.session_epoch == record.user.session_epoch):
        raise InvalidToken
    check_new_password(password, record.user)
    with transaction.atomic():
        # Conditional, so that only one of two simultaneous requests uses the token.
        if not unused.filter(pk=record.pk).update(used_at=now):
            raise InvalidToken
        user = User.objects.select_for_update().get(pk=record.user_id)
        if not (user.is_active and user.session_epoch == record.session_epoch):
            raise InvalidToken
        user.set_password(password)
        user.save(update_fields=["password"])
    # Who had forgotten the password may have run out of attempts.
    reset_attempts(f"account:{network}|user:{user.pk}")


def change_password(user: User, current: str, new: str) -> str:
    """Sets the new password, ends every sign-in and token, and returns the secret of the cookie of
    a new sign-in."""
    key = f"password:{user.pk}"
    limit(key, MAX_ATTEMPTS)
    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=user.pk)
        # A sign-out may have happened since the token was checked.
        if not (locked.is_active and locked.session_epoch == user.session_epoch):
            raise RuleViolation("FORBIDDEN")
        if not locked.check_password(current):
            raise RuleViolation("WRONG_PASSWORD")
        check_new_password(new, locked, "newPassword")
        locked.set_password(new)
        locked.save(update_fields=["password"])
    reset_attempts(key)
    return start_login(locked)
