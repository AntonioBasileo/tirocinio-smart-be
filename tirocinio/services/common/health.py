"""Whether the database answers, for the readiness probe.

The route is public, so a burst of requests must neither reach the database nor wait on it: one
check at a time, in a thread of its own, its result kept for a while, and a limit to the wait.
"""

import asyncio
import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor

from django.db import connections

logger = logging.getLogger(__name__)

# Seconds. The timeout of the probe must be longer than the deadline.
NETWORK_TIMEOUT = 2
DEADLINE = 2.5
FRESH_FOR = 5.0

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="readiness")
# Read and written by the event loop only, so it needs no lock.
_check: Future[bool] | None = None
_started = 0.0


def database_answers() -> bool:
    """Asks with a connection of its own, which gives up much sooner than those of the requests."""
    connection = connections["default"].copy()
    if connection.vendor == "mysql":
        connection.settings_dict["OPTIONS"] |= dict.fromkeys(
            ("connect_timeout", "read_timeout", "write_timeout"), NETWORK_TIMEOUT
        )
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return True
    except Exception as error:  # Whatever it is, the application cannot serve.
        # Only the type: the message can name the server and the user.
        logger.warning("Database not reachable: %s", type(error).__name__)
        return False
    finally:
        connection.close()


async def ready() -> bool:
    """The answer of a recent check. Never waits longer than the deadline."""
    global _check, _started
    now = time.monotonic()
    if _check is None or (_check.done() and now - _started >= FRESH_FOR):
        _check, _started = _executor.submit(database_answers), now
    try:
        # Shielded: who gives up waiting does not cancel the check of the others.
        return await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(_check)), DEADLINE)
    except TimeoutError:
        return False
