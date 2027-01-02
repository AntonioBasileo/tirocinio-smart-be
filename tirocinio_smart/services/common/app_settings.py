"""The rules and features of this installation."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from tirocinio_smart.models import AppSettings
from tirocinio_smart.rules import RuleViolation


def current(session: Session) -> AppSettings:
    return session.scalar(select(AppSettings).where(AppSettings.id == 1)) or AppSettings()


def require_feature(session: Session, name: str) -> None:
    """`name` is "feedback", "proposals" or "recommendations". The data of a feature that is off
    stays, hidden."""
    if not getattr(current(session), name):
        raise RuleViolation("FEATURE_DISABLED")
