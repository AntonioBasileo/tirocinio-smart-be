"""The attendance register, the notifications and the feedback.

Every write on the register locks the internship first, so checks and changes happen one at a
time.
"""

from datetime import date, time
from zoneinfo import ZoneInfo

from sqlalchemy import func, inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from tirocinio_smart import clock
from tirocinio_smart.db import transactional
from tirocinio_smart.models import Feedback, Internship, Notification, RegisterEntry, User
from tirocinio_smart.rules import RuleViolation, entry_minutes, exceeds_daily_limit, overlaps
from tirocinio_smart.services.common import app_settings, internships, lookups

ITALY = ZoneInfo("Europe/Rome")


def entries_of(session: Session, internship: Internship) -> list[RegisterEntry]:
    found = (
        select(RegisterEntry)
        .options(joinedload(RegisterEntry.created_by))
        .where(RegisterEntry.internship_id == internship.id)
        .order_by(RegisterEntry.date, RegisterEntry.start_time, RegisterEntry.id)
    )
    return list(session.scalars(found))


def read_register(
    session: Session, user: User, internship_id: str
) -> tuple[Internship, list[RegisterEntry]]:
    """The entries come from a single read, so the totals computed from them agree."""
    found = lookups.get(session, lookups.visible_internships(user), internship_id)
    return found, entries_of(session, found)


def _require_active(internship: Internship) -> None:
    """Nothing is written on an internship that is not active. Checked after what would answer 404,
    and before the rules on dates and times and the other conflicts (contract §8)."""
    if internship.status != Internship.Status.ACTIVE:
        raise RuleViolation("INTERNSHIP_NOT_ACTIVE")


def writable(session: Session, user: User, internship_id: str) -> Internship:
    found = internships.lock_internship(session, user, internship_id)
    _require_active(found)
    return found


def _entry(session: Session, internship: Internship, entry_id: str) -> RegisterEntry:
    found = select(RegisterEntry).where(RegisterEntry.internship_id == internship.id)
    return lookups.get(session, found, entry_id)


def _fill(
    session: Session, entry: RegisterEntry, day: date, start: time, end: time, activity: str
) -> None:
    """Checks the times against the calendar and the other entries of the day. The rejected ones
    do not count, so they do not overlap."""
    today = clock.now().astimezone(ITALY).date()
    # Set at the activation by the promoter tutor, the only way to become active.
    started = entry.internship.started_at
    first_day = started.astimezone(ITALY).date() if started else None
    rules = app_settings.current(session)
    # A day already entered, even rejected, can be corrected whatever the rules on dates say now.
    new_date = not inspect(entry).persistent or entry.date != day
    minutes = entry_minutes(
        day,
        start,
        end,
        today,
        first_day,
        weekends_allowed=rules.register_weekends_allowed or not new_date,
        deadline_days=rules.register_entry_deadline_days if new_date else None,
    )
    others = list(
        session.scalars(
            select(RegisterEntry).where(
                RegisterEntry.internship_id == entry.internship.id,
                RegisterEntry.date == day,
                RegisterEntry.status.in_(internships.COUNTED),
                RegisterEntry.id != entry.id,
            )
        )
    )
    if any(overlaps(start, end, other.start_time, other.end_time) for other in others):
        raise RuleViolation("ENTRY_OVERLAP", "startTime", "OVERLAP")
    rest = sum(other.minutes for other in others)
    # What this entry already counts on that day.
    counted = not new_date and entry.status in internships.COUNTED
    before = rest + (entry.minutes if counted else 0)
    if exceeds_daily_limit(before, rest + minutes, rules.register_max_hours_per_day):
        raise RuleViolation(
            "ENTRY_DAILY_LIMIT_EXCEEDED", "endTime", limit=rules.register_max_hours_per_day
        )
    entry.minutes = minutes
    entry.date, entry.start_time, entry.end_time, entry.activity = day, start, end, activity


def _notify_hours_reached(session: Session, internship: Internship) -> None:
    """Once, when the logged minutes first reach the required ones."""
    logged = session.scalar(
        select(func.sum(RegisterEntry.minutes)).where(
            RegisterEntry.internship_id == internship.id,
            RegisterEntry.status.in_(internships.COUNTED),
        )
    )
    if int(logged or 0) < internship.required_hours * 60:
        return
    kind = Notification.Type.HOURS_REACHED
    sent = select(Notification.id).where(
        Notification.internship_id == internship.id, Notification.type == kind
    )
    if session.scalar(sent) is None:
        try:
            with session.begin_nested():
                session.add(
                    Notification(
                        internship_id=internship.id, type=kind, user_id=internship.trainee_id
                    )
                )
        except IntegrityError:  # Sent meanwhile.
            pass


@transactional
def add_entry(
    session: Session,
    user: User,
    internship_id: str,
    day: date,
    start: time,
    end: time,
    activity: str,
) -> RegisterEntry:
    internship = writable(session, user, internship_id)
    entry = RegisterEntry(internship=internship, created_by=user)
    _fill(session, entry, day, start, end, activity)
    session.add(entry)
    session.flush()
    _notify_hours_reached(session, internship)
    return entry


@transactional
def change_entry(
    session: Session,
    user: User,
    internship_id: str,
    entry_id: str,
    day: date,
    start: time,
    end: time,
    activity: str,
) -> RegisterEntry:
    """A corrected entry goes back to PENDING."""
    internship = internships.lock_internship(session, user, internship_id)
    entry = _entry(session, internship, entry_id)
    _require_active(internship)
    if entry.status == RegisterEntry.Status.APPROVED:
        raise RuleViolation("ENTRY_LOCKED")
    entry.internship = internship
    _fill(session, entry, day, start, end, activity)
    entry.status = RegisterEntry.Status.PENDING
    entry.rejection_reason = None
    entry.version += 1
    session.flush()
    _notify_hours_reached(session, internship)
    return entry


@transactional
def delete_entry(session: Session, user: User, internship_id: str, entry_id: str) -> None:
    internship = internships.lock_internship(session, user, internship_id)
    entry = _entry(session, internship, entry_id)
    _require_active(internship)
    if entry.status == RegisterEntry.Status.APPROVED:
        raise RuleViolation("ENTRY_LOCKED")
    session.delete(entry)


def notifications_of(
    session: Session, user: User, read: bool | None, query: lookups.PageQuery
) -> lookups.Page[Notification]:
    """The user's own ones, from the newest."""
    found = (
        select(Notification)
        .options(
            joinedload(Notification.offer),
            joinedload(Notification.host_organization),
            joinedload(Notification.host_tutor),
            joinedload(Notification.promoter_tutor),
            joinedload(Notification.administrator),
            joinedload(Notification.actor),
        )
        .where(Notification.user_id == user.id)
    )
    if read is not None:
        found = found.where(
            Notification.read_at.is_not(None) if read else Notification.read_at.is_(None)
        )
    return lookups.page_of(session, found, query, {}, (Notification.created_at.desc(),))


def unread_count(session: Session, user: User) -> int:
    found = select(func.count()).where(
        Notification.user_id == user.id, Notification.read_at.is_(None)
    )
    return session.scalar(found) or 0


@transactional
def mark_all_read(session: Session, user: User) -> None:
    session.execute(
        update(Notification)
        .where(Notification.user_id == user.id, Notification.read_at.is_(None))
        .values(read_at=clock.now())
    )


@transactional
def mark_read(session: Session, user: User, notification_id: str) -> None:
    found = select(Notification).where(Notification.user_id == user.id)
    notification = lookups.get(session, found, notification_id)
    if not notification.read_at:
        notification.read_at = clock.now()


def feedback_of(session: Session, user: User, internship_id: str) -> list[Feedback]:
    """For the host tutor of the offer and the promoter tutor of the trainee now."""
    app_settings.require_feature(session, "feedback")
    internship = lookups.get(session, lookups.visible_internships(user), internship_id)
    found = (
        select(Feedback)
        .options(joinedload(Feedback.author))
        .where(Feedback.internship_id == internship.id)
        .order_by(Feedback.created_at.desc(), Feedback.id)
    )
    return list(session.scalars(found))
