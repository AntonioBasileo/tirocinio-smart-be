"""Domain rules of the API contract that do not depend on the framework."""

from collections.abc import Iterable
from datetime import date, time

MAX_SKILLS = 30
MAX_SKILL_LENGTH = 50


class RuleViolation(Exception):
    """A broken rule, identified by the error code sent to the client. `field` names the property
    of the request at fault, when there is one."""

    def __init__(
        self,
        code: str,
        field: str | None = None,
        field_code: str | None = None,
        limit: int | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.field = field
        self.field_code = field_code or "VALUE_ERROR"
        self.limit = limit  # The number of the broken rule, for the rules that have one.


def clean_skills(skills: Iterable[str]) -> list[str]:
    """Trim, drop blanks and case-insensitive duplicates, then enforce the limits."""
    unique: dict[str, str] = {}
    for skill in (s.strip() for s in skills):
        if not skill:
            continue
        if len(skill) > MAX_SKILL_LENGTH:
            raise RuleViolation("SKILL_TOO_LONG")
        unique.setdefault(skill.casefold(), skill)
    if len(unique) > MAX_SKILLS:
        raise RuleViolation("TOO_MANY_SKILLS")
    return list(unique.values())


def entry_minutes(
    day: date,
    start: time,
    end: time,
    today: date,
    first_day: date | None = None,
    *,
    weekends_allowed: bool = True,
    deadline_days: int | None = None,
) -> int:
    """Validate a register entry and return its length. `today` and `first_day`, the day the
    internship started, are Italian local dates. The last two rules are about the date: pass them
    only for a new one."""
    if day > today:
        raise RuleViolation("ENTRY_IN_FUTURE")
    if first_day and day < first_day:
        raise RuleViolation("ENTRY_BEFORE_START")
    if not weekends_allowed and day.weekday() >= 5:
        raise RuleViolation("ENTRY_ON_WEEKEND", "date")
    if deadline_days is not None and (today - day).days > deadline_days:
        raise RuleViolation("ENTRY_DEADLINE_EXPIRED", "date", limit=deadline_days)
    minutes = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    if minutes <= 0:
        raise RuleViolation("INVALID_TIME_RANGE")
    return minutes


def exceeds_daily_limit(before: int, after: int, max_hours: int | None) -> bool:
    """`before` and `after` are the minutes of the day without and with the change. A day already
    over the limit can be corrected as long as it does not grow."""
    return max_hours is not None and after > max_hours * 60 and after > before


def overlaps(start: time, end: time, other_start: time, other_end: time) -> bool:
    """Whether two ranges of the same day overlap; touching ends are allowed."""
    return start < other_end and other_start < end


def is_register_approvable(
    entry_statuses: Iterable[str], approved_minutes: int, required_minutes: int
) -> bool:
    return (
        all(status == "APPROVED" for status in entry_statuses)
        and approved_minutes >= required_minutes
    )
