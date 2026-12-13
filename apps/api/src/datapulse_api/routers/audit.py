"""Admin-only read access to the append-only audit log."""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from datapulse_api.auth import require_role
from datapulse_api.deps import DbSession
from datapulse_api.pagination import Page, paginate
from datapulse_api.routers._read import ReadPage
from datapulse_core.db.tables import AuditLogEntry

__all__ = ["AuditLogRead", "router"]

router = APIRouter(
    prefix="/audit-log",
    tags=["audit"],
    dependencies=[Depends(require_role("admin"))],
)


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    actor: str
    actor_user_id: UUID | None
    action: str
    resource_type: str
    resource_id: str
    details: dict[str, Any]
    created_at: datetime


@router.get("")
def list_audit_log(
    session: DbSession,
    params: ReadPage,
    action: str | None = None,
    actor: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
) -> Page[AuditLogRead]:
    """Return audit log entries in reverse chronological order (admin only)."""
    key = AuditLogEntry.id.label("id")
    statement = select(key, AuditLogEntry)
    if action is not None:
        statement = statement.where(AuditLogEntry.action == action)
    if actor is not None:
        statement = statement.where(AuditLogEntry.actor == actor)
    if resource_type is not None:
        statement = statement.where(AuditLogEntry.resource_type == resource_type)
    if resource_id is not None:
        statement = statement.where(AuditLogEntry.resource_id == resource_id)
    return paginate(session, statement, key=key, params=params, descending=True).map(
        lambda row: AuditLogRead.model_validate(row.AuditLogEntry)
    )
