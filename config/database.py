"""Django's database settings for MySQL, the only database supported.

With a CA certificate the connection is encrypted and the certificate and name of the server are
verified.
"""

from typing import Any

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def is_remote(host: str) -> bool:
    """Whether the host is another machine."""
    return host not in _LOCAL_HOSTS


def mysql_database(
    host: str, port: int, name: str, user: str, password: str, ssl_ca: str | None = None
) -> dict[str, Any]:
    """The DATABASES entry."""
    options: dict[str, Any] = {
        "charset": "utf8mb4",
        "isolation_level": "read committed",
        "connect_timeout": 10,
        "read_timeout": 30,
        "write_timeout": 30,
        "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
    }
    if ssl_ca:
        options["ssl"] = {"ca": ssl_ca}
    return {
        "ENGINE": "django.db.backends.mysql",
        "NAME": name,
        "USER": user,
        "PASSWORD": password,
        "HOST": host,
        "PORT": port,
        "OPTIONS": options,
    }
