"""The rules and features of this installation."""

from tirocinio_smart.models import AppSettings
from tirocinio_smart.rules import RuleViolation


def current() -> AppSettings:
    return AppSettings.objects.filter(pk=1).first() or AppSettings()


def require_feature(name: str) -> None:
    """`name` is "feedback", "proposals" or "recommendations". The data of a feature that is off
    stays, hidden."""
    if not getattr(current(), name):
        raise RuleViolation("FEATURE_DISABLED")
