"""Persistent model of the API contract kept in the front end repository.

For MySQL 8.0.16 or later (the tests use SQLite):
- there are no partial unique indexes: "at most one" rules use nullable unique columns;
- the default collation ignores case and accents, in comparisons and unique columns too.

Django finds the models of the app here: they are split by role.
"""

from tirocinio.models.admin import AuditLogEntry
from tirocinio.models.common import (
    AccessEpoch,
    CodeLogin,
    Company,
    DegreeLevel,
    Feedback,
    Internship,
    InternshipHoursSettings,
    LoginSession,
    LoginThrottle,
    Notification,
    Offer,
    OneTimeToken,
    Proposal,
    RefreshFamily,
    RegisterEntry,
    Role,
    StudentProfile,
    User,
    UserManager,
    UserQuerySet,
    UUIDModel,
)
from tirocinio.models.student import PendingRegistration

__all__ = [
    "AuditLogEntry",
    "AccessEpoch",
    "CodeLogin",
    "Company",
    "DegreeLevel",
    "Feedback",
    "Internship",
    "InternshipHoursSettings",
    "LoginSession",
    "LoginThrottle",
    "Notification",
    "Offer",
    "OneTimeToken",
    "PendingRegistration",
    "Proposal",
    "RefreshFamily",
    "RegisterEntry",
    "Role",
    "StudentProfile",
    "UUIDModel",
    "User",
    "UserManager",
    "UserQuerySet",
]
