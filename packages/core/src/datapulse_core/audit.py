"""Append-only audit log helper for sensitive platform actions."""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from datapulse_core.db.tables import AuditLogEntry

__all__ = ["record_audit"]


def record_audit(
    session: Session,
    *,
    actor: str,
    action: str,
    resource_type: str,
    resource_id: str | UUID,
    actor_user_id: UUID | None = None,
    details: Mapping[str, Any] | None = None,
) -> AuditLogEntry:
    """Append one immutable entry to `audit_log` within the caller's transaction."""
    entry = AuditLogEntry(
        actor=actor,
        actor_user_id=actor_user_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        details=dict(details) if details is not None else {},
    )
    session.add(entry)
    return entry
