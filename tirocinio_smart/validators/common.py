"""Validators used by more than one role, or public.

The list of common passwords and the email validator come from Django, under the BSD 3-Clause
license: see data/NOTICE.
"""

import gzip
import ipaddress
import re
import unicodedata
from functools import cache
from pathlib import Path

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128  # Contract: the same at registration, sign-in and reset.
MAX_EMAIL_LENGTH = 320  # RFC 3696.
COMMON_PASSWORDS = Path(__file__).resolve().parent / "data" / "common-passwords.txt.gz"

# Letters beyond ASCII, for internationalized domain names.
UNICODE_LETTERS = "\u00a1-\uffff"
HOSTNAME = (
    rf"[a-z{UNICODE_LETTERS}0-9](?:[a-z{UNICODE_LETTERS}0-9-]{{0,61}}[a-z{UNICODE_LETTERS}0-9])?"
)
DOMAIN = rf"(?:\.(?!-)[a-z{UNICODE_LETTERS}0-9-]{{1,63}}(?<!-))*"
TOP_LEVEL = rf"\.(?!-)(?:[a-z{UNICODE_LETTERS}-]{{2,63}}|xn--[a-z0-9]{{1,59}})(?<!-)"

_EMAIL_USER = re.compile(
    # A dot-atom, or a quoted string.
    r"[-!#$%&'*+/=?^_`{}|~0-9A-Z]+(?:\.[-!#$%&'*+/=?^_`{}|~0-9A-Z]+)*"
    r'|"(?:[!#-\[\]-\x7f]|\\[!-\x7f])*"',
    re.IGNORECASE,
)
_EMAIL_DOMAIN = re.compile(HOSTNAME + DOMAIN + TOP_LEVEL, re.IGNORECASE)
_EMAIL_ADDRESS_LITERAL = re.compile(r"\[([A-F0-9:.]+)\]", re.IGNORECASE)


def has_space_or_control(value: str) -> bool:
    return any(char.isspace() or unicodedata.category(char) == "Cc" for char in value)


def _is_ip_address(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def is_email(value: str) -> bool:
    if "@" not in value or len(value) > MAX_EMAIL_LENGTH or has_space_or_control(value):
        return False
    user, domain = value.rsplit("@", 1)
    if not _EMAIL_USER.fullmatch(user):
        return False
    if domain == "localhost" or _EMAIL_DOMAIN.fullmatch(domain):
        return True
    literal = _EMAIL_ADDRESS_LITERAL.fullmatch(domain)
    return literal is not None and _is_ip_address(literal[1])


@cache
def common_passwords() -> frozenset[str]:
    with gzip.open(COMMON_PASSWORDS, "rt", encoding="utf-8") as lines:
        return frozenset(line.strip() for line in lines)


def password_errors(password: str) -> list[str]:
    """The codes of the rules a new password breaks, none for a good one."""
    errors = []
    if len(password) < MIN_PASSWORD_LENGTH:
        errors.append("password_too_short")
    if password.lower().strip() in common_passwords():
        errors.append("password_too_common")
    if len(password) > MAX_PASSWORD_LENGTH:
        errors.append("password_too_long")
    return errors
