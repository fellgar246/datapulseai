"""Enqueue incident investigations asynchronously."""

from typing import cast
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel

from datapulse_api.auth import require_role
from datapulse_api.deps import DbSession, TaskQueueDep
from datapulse_core.db.tables import Incident
from datapulse_core.errors import InvalidTransitionError, NotFoundError
from datapulse_core.incidents.service import IncidentService
from datapulse_core.models import IncidentStatus
from datapulse_core.queue.arq import INVESTIGATE_INCIDENT_TASK, TRIAGE_INCIDENT_TASK

__all__ = ["InvestigationQueued", "router"]

router = APIRouter(
    prefix="/incidents",
    tags=["incidents"],
    dependencies=[Depends(require_role("engineer"))],
)


class InvestigationQueued(BaseModel):
    """Confirmation returned immediately when an investigation job is enqueued."""

    incident_id: UUID
    task_id: str
    task_name: str
    status: IncidentStatus


@router.post(
    "/{id}/investigate",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Force or re-run an incident investigation",
)
async def investigate_incident(
    id: UUID,
    session: DbSession,
    queue: TaskQueueDep,
) -> InvestigationQueued:
    """Enqueue triage or RCA on the background worker without blocking the request."""
    incident = session.get(Incident, id, with_for_update=True)
    if incident is None:
        raise NotFoundError("incident not found", context={"incident_id": str(id)})

    if incident.status in ("open", "triaging"):
        task_name = TRIAGE_INCIDENT_TASK
    elif incident.status == "investigating":
        task_name = INVESTIGATE_INCIDENT_TASK
    elif incident.status in ("rejected", "rolled_back"):
        IncidentService().transition(session, id, "investigating", actor_type="system", actor="api")
        session.flush()
        task_name = INVESTIGATE_INCIDENT_TASK
    else:
        raise InvalidTransitionError(
            f"cannot investigate incident in status {incident.status!r}",
            context={"incident_id": str(id), "status": incident.status},
        )

    current_status = cast(IncidentStatus, incident.status)
    task_id = await queue.enqueue(task_name, {"incident_id": str(id)})
    return InvestigationQueued(
        incident_id=id,
        task_id=task_id,
        task_name=task_name,
        status=current_status,
    )
