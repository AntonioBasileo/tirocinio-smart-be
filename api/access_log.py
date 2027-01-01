"""The access log of uvicorn without ids nor query strings.

A log cannot be cleaned, and nothing about an erased student may be left, while paths hold their id
and searches their names, emails or student numbers.
"""

import logging
from collections.abc import Iterable

from fastapi import APIRouter

from api.auth import LIVE_PATH, READY_PATH

LOGGER = "uvicorn.access"
HIDDEN = "{id}"


class RedactedPaths(logging.Filter):
    """Keeps the parts of a path written in the routes: anything else was typed by the client."""

    def __init__(self, known: frozenset[str]) -> None:
        super().__init__()
        self.known = known

    def filter(self, record: logging.LogRecord) -> bool:
        # Client, method, path with query, HTTP version and status, as uvicorn passes them. A line
        # of another shape is dropped rather than written as it is.
        if not (isinstance(record.args, tuple) and len(record.args) == 5):
            return False
        client, method, target, version, status = record.args
        path = str(target).partition("?")[0]
        # The probes come every few seconds: only their failures are worth a line.
        if path in (LIVE_PATH, READY_PATH) and int(status) < 400:
            return False
        shown = "/".join(part if part in self.known else HIDDEN for part in path.split("/"))
        record.args = (client, method, shown, version, status)
        return True


def redact_access_log(routers: Iterable[APIRouter]) -> None:
    """uvicorn configures its loggers before it loads the application, so the filter stays."""
    known = {""}
    for router in routers:
        for route in router.routes:
            known.update(part for part in route.path.split("/") if not part.startswith("{"))
    logger = logging.getLogger(LOGGER)
    for old in [f for f in logger.filters if type(f).__name__ == RedactedPaths.__name__]:
        logger.removeFilter(old)
    logger.addFilter(RedactedPaths(frozenset(known)))
