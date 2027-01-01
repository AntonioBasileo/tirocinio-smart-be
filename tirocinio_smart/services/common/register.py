"""The attendance register, the notifications and the feedback.

Every write on the register locks the internship first, so checks and changes happen one at a
time.
"""

from datetime import date, time
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from tirocinio_smart.models import Feedback, Internship, Notification, RegisterEntry, User
from tirocinio_smart.rules import RuleViolation, entry_minutes, exceeds_daily_limit, overlaps
from tirocinio_smart.services.common import app_settings, internships, lookups

ITALY = ZoneInfo("Europe/Rome")


def read_register(user: User, internship_id: str) -> tuple[Internship, list[RegisterEntry]]:
    """The entries come from a single read, so the totals computed from them agree."""
    found = lookups.get(lookups.visible_internships(user), internship_id)
    entries = found.entries.select_related("created_by").order_by("date", "start_time", "pk")
    return found, list(entries)


def _require_active(internship: Internship) -> None:
    """Nothing is written on an internship that is not active. Checked after what would answer 404,
    and before the rules on dates and times and the other conflicts (contract §8)."""
    if internship.status != Internship.Status.ACTIVE:
        raise RuleViolation("INTERNSHIP_NOT_ACTIVE")


def writable(user: User, internship_id: str) -> Internship:
    found = internships.lock_internship(user, internship_id)
    _require_active(found)
    return found


def _entry(internship: Internship, entry_id: str) -> RegisterEntry:
    return lookups.get(RegisterEntry.objects.filter(internship=internship), entry_id)


def _fill(entry: RegisterEntry, day: date, start: time, end: time, activity: str) -> None:
    """Checks the times against the calendar and the other entries of the day. The rejected ones
    do not count, so they do not overlap."""
    today = timezone.now().astimezone(ITALY).date()
    # Set at the activation by the promoter tutor, the only way to become active.
    started = entry.internship.started_at
    first_day = started.astimezone(ITALY).date() if started else None
    rules = app_settings.current()
    # A day already entered, even rejected, can be corrected whatever the rules on dates say now.
    new_date = entry._state.adding or entry.date != day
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
        RegisterEntry.objects.filter(
            internship=entry.internship, date=day, status__in=internships.COUNTED
        ).exclude(pk=entry.pk)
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


def _notify_hours_reached(internship: Internship) -> None:
    """Once, when the logged minutes first reach the required ones."""
    logged = sum(
        internship.entries.filter(status__in=internships.COUNTED).values_list("minutes", flat=True)
    )
    if logged >= internship.required_hours * 60:
        Notification.objects.get_or_create(
            internship=internship,
            type=Notification.Type.HOURS_REACHED,
            defaults={"user_id": internship.trainee_id},
        )


@transaction.atomic
def add_entry(
    user: User, internship_id: str, day: date, start: time, end: time, activity: str
) -> RegisterEntry:
    internship = writable(user, internship_id)
    entry = RegisterEntry(internship=internship, created_by=user)
    _fill(entry, day, start, end, activity)
    entry.save(force_insert=True)
    _notify_hours_reached(internship)
    return entry


@transaction.atomic
def change_entry(
    user: User,
    internship_id: str,
    entry_id: str,
    day: date,
    start: time,
    end: time,
    activity: str,
) -> RegisterEntry:
    """A corrected entry goes back to PENDING."""
    internship = internships.lock_internship(user, internship_id)
    entry = _entry(internship, entry_id)
    _require_active(internship)
    if entry.status == RegisterEntry.Status.APPROVED:
        raise RuleViolation("ENTRY_LOCKED")
    entry.internship = internship
    _fill(entry, day, start, end, activity)
    entry.status = RegisterEntry.Status.PENDING
    entry.rejection_reason = None
    entry.version += 1
    entry.save()
    _notify_hours_reached(internship)
    return entry


@transaction.atomic
def delete_entry(user: User, internship_id: str, entry_id: str) -> None:
    internship = internships.lock_internship(user, internship_id)
    entry = _entry(internship, entry_id)
    _require_active(internship)
    if entry.status == RegisterEntry.Status.APPROVED:
        raise RuleViolation("ENTRY_LOCKED")
    entry.delete()


def notifications_of(
    user: User, read: bool | None, query: lookups.PageQuery
) -> lookups.Page[Notification]:
    """The user's own ones, from the newest."""
    found = Notification.objects.select_related(
        "offer",
        "offer__host_organization",
        "host_organization",
        "host_tutor",
        "promoter_tutor",
        "administrator",
        "actor",
    ).filter(user=user)
    if read is not None:
        found = found.filter(read_at__isnull=not read)
    return lookups.page_of(found, query, {}, ("-created_at",))


def unread_count(user: User) -> int:
    return Notification.objects.filter(user=user, read_at__isnull=True).count()


def mark_all_read(user: User) -> None:
    Notification.objects.filter(user=user, read_at__isnull=True).update(read_at=timezone.now())


def mark_read(user: User, notification_id: str) -> None:
    notification = lookups.get(Notification.objects.filter(user=user), notification_id)
    if not notification.read_at:
        notification.read_at = timezone.now()
        notification.save(update_fields=["read_at"])


def feedback_of(user: User, internship_id: str) -> list[Feedback]:
    """For the host tutor of the offer and the promoter tutor of the trainee now."""
    app_settings.require_feature("feedback")
    internship = lookups.get(lookups.visible_internships(user), internship_id)
    return list(internship.feedback.select_related("author").order_by("-created_at", "pk"))
