"""Persistent model of the API contract kept in the front end repository.

For MySQL 8.0.16 or later (the tests use SQLite):
- there are no partial unique indexes: "at most one" rules use nullable unique columns;
- the default collation ignores case and accents, in comparisons and unique columns too.

Django finds the models of the app here: they are split by role.
"""

from tirocinio_smart.models.common import (
    AccessEpoch,
    AppSettings,
    CodeLogin,
    Feedback,
    HostOrganization,
    Internship,
    InternshipHoursSettings,
    LoginSession,
    LoginThrottle,
    Notification,
    Offer,
    Proposal,
    RefreshFamily,
    RegisterEntry,
    Role,
    TraineeProfile,
    User,
    UserManager,
    UserQuerySet,
    UUIDModel,
)

__all__ = [
    "AppSettings",
    "AccessEpoch",
    "CodeLogin",
    "HostOrganization",
    "Feedback",
    "Internship",
    "InternshipHoursSettings",
    "LoginSession",
    "LoginThrottle",
    "Notification",
    "Offer",
    "Proposal",
    "RefreshFamily",
    "RegisterEntry",
    "Role",
    "TraineeProfile",
    "UUIDModel",
    "User",
    "UserManager",
    "UserQuerySet",
]
