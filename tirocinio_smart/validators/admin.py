"""Validators of the administrator only.

The address of a website is checked with the rules of Django's URLValidator, under the BSD
3-Clause license: see data/NOTICE.
"""

import ipaddress
import re
from urllib.parse import urlsplit

from tirocinio_smart.validators.common import DOMAIN, HOSTNAME, TOP_LEVEL, has_space_or_control

MAX_URL_LENGTH = 2048
SCHEMES = ("http", "https")

_IPV4 = (
    r"(?:0|25[0-5]|2[0-4][0-9]|1[0-9]?[0-9]?|[1-9][0-9]?)"
    r"(?:\.(?:0|25[0-5]|2[0-4][0-9]|1[0-9]?[0-9]?|[1-9][0-9]?)){3}"
)
_IPV6 = r"\[[0-9a-f:.]+\]"  # Checked again below.
_HOST = rf"(?:{HOSTNAME}{DOMAIN}{TOP_LEVEL}\.?|localhost)"
_WEB_ADDRESS = re.compile(
    r"(?:[a-z0-9.+-]*)://"  # The scheme is checked apart.
    r"(?:[^\s:@/]+(?::[^\s:@/]*)?@)?"  # User and password.
    rf"(?:{_IPV4}|{_IPV6}|{_HOST})"
    r"(?::[0-9]{1,5})?"  # Port.
    r"(?:[/?#][^\s]*)?",  # Path.
    re.IGNORECASE,
)


def is_web_address(value: str) -> bool:
    """An http or https address, never `javascript:`, `data:` or the like."""
    if len(value) > MAX_URL_LENGTH or has_space_or_control(value):
        return False
    if value.split("://")[0].lower() not in SCHEMES or not _WEB_ADDRESS.fullmatch(value):
        return False
    try:
        parts = urlsplit(value)
        if parts.netloc.rpartition("@")[2].startswith("["):
            ipaddress.IPv6Address(parts.hostname)
    except ValueError:
        return False
    return parts.hostname is not None and len(parts.hostname) <= 253
