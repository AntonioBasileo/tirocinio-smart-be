"""Writing the audit log of the administrator, which `services.admin` reads."""

from typing import Any

from tirocinio.models import AuditLogEntry, User


def record(admin: User, action: AuditLogEntry.Action, **fields: Any) -> None:
    """Adds to the audit log. Call it in the transaction of the action: they succeed together."""
    AuditLogEntry.objects.create(
        action=action, actor_id=admin.pk, actor_email=admin.email, **fields
    )
