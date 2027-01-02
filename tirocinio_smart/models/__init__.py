"""Persistent model of the API contract kept in the front end repository.

For MySQL 8.0.16 or later (the tests use SQLite):
- there are no partial unique indexes: "at most one" rules use nullable unique columns;
- the default collation ignores case and accents, in comparisons and unique columns too.

The models are split by role, and all imported here. A change to them needs a new Alembic
revision in tirocinio_smart/migrations.
"""

from tirocinio_smart.models.common import (
    AccessToken,
    AppSettings,
    AuthorizationCode,
    Feedback,
    HostOrganization,
    Internship,
    InternshipHoursSettings,
    LoginSession,
    LoginThrottle,
    Notification,
    OAuthClient,
    Offer,
    Proposal,
    RefreshToken,
    RegisterEntry,
    Role,
    TraineeProfile,
    User,
    UUIDModel,
)

__all__ = [
    "AccessToken",
    "AppSettings",
    "AuthorizationCode",
    "Feedback",
    "HostOrganization",
    "Internship",
    "InternshipHoursSettings",
    "LoginSession",
    "LoginThrottle",
    "Notification",
    "OAuthClient",
    "Offer",
    "Proposal",
    "RefreshToken",
    "RegisterEntry",
    "Role",
    "TraineeProfile",
    "UUIDModel",
    "User",
]
