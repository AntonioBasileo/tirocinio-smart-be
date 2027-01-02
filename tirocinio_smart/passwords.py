"""Password hashes: PBKDF2-HMAC-SHA256 from the standard library.

Stored as `pbkdf2_sha256$<iterations>$<salt>$<hash>`, so that the cost can be raised later.
"""

import base64
import hashlib
import hmac
import secrets

from config import settings

ALGORITHM = "pbkdf2_sha256"
UNUSABLE = "!"  # Matches no password.


def _derive(raw: str, salt: str, iterations: int) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", raw.encode(), salt.encode(), iterations)
    return base64.b64encode(digest).decode()


def hash_password(raw: str | None) -> str:
    if raw is None:
        return UNUSABLE
    salt = secrets.token_urlsafe(16)  # 128 bits, different for every password.
    iterations = settings.PASSWORD_ITERATIONS
    return f"{ALGORITHM}${iterations}${salt}${_derive(raw, salt, iterations)}"


def check_password(raw: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, expected = encoded.split("$")
        rounds = int(iterations)
    except ValueError:
        return False
    if algorithm != ALGORITHM:
        return False
    return hmac.compare_digest(_derive(raw, salt, rounds), expected)


def is_outdated(encoded: str) -> bool:
    """Whether a hash that `check_password` accepts was made with fewer iterations than today's."""
    return int(encoded.split("$")[1]) < settings.PASSWORD_ITERATIONS


def spend_time(raw: str) -> None:
    """The work of a check, for an account that does not exist: the time must not tell."""
    hash_password(raw)
