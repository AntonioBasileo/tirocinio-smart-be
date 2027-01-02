"""SQLAlchemy's engine for MySQL, the only database supported.

With a CA certificate the connection is encrypted and the certificate and name of the server are
verified.
"""

from typing import Any

from sqlalchemy import URL, Engine, create_engine
from sqlalchemy.pool import NullPool

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def is_remote(host: str) -> bool:
    """Whether the host is another machine."""
    return host not in _LOCAL_HOSTS


def mysql_engine(
    host: str,
    port: int,
    name: str,
    user: str,
    password: str,
    ssl_ca: str | None = None,
    *,
    probe: bool = False,
) -> Engine:
    """The engine of the requests, with a pool of connections, or the one of the readiness probe:
    a new connection each time, which gives up much sooner. Creating it does not connect."""
    url = URL.create(
        "mysql+pymysql",
        username=user,
        password=password,
        host=host,
        port=port,
        database=name,
        query={"charset": "utf8mb4"},
    )
    options: dict[str, Any] = {
        "connect_timeout": 2 if probe else 10,
        "read_timeout": 2 if probe else 30,
        "write_timeout": 2 if probe else 30,
        "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
    }
    if ssl_ca:
        options |= {"ssl_ca": ssl_ca, "ssl_verify_cert": True, "ssl_verify_identity": True}
    # As many connections as the threads that run the endpoints.
    pool: dict[str, Any] = (
        {"poolclass": NullPool}
        if probe
        else {
            "pool_size": 10,
            "max_overflow": 30,
            "pool_timeout": 10,
            "pool_pre_ping": True,
            "pool_recycle": 1800,
        }
    )
    return create_engine(
        url,
        connect_args=options,
        isolation_level="READ COMMITTED",
        echo=False,
        hide_parameters=True,  # The values of a statement never reach errors or logs.
        **pool,
    )
