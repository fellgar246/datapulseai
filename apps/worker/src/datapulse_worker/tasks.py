"""Background task handlers and synchronous investigation runner for the worker."""

import asyncio
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from datapulse_agents.rca import RCAResult
from datapulse_agents.triage import TriageDecision
from datapulse_core.db.session import create_db_engine, create_session_factory, session_scope
from datapulse_core.db.tables import Incident
from datapulse_core.errors import InvalidInputError, InvalidTransitionError, NotFoundError
from datapulse_core.incidents.service import IncidentService
from datapulse_core.interfaces import TaskQueue
from datapulse_core.queue.arq import INVESTIGATE_INCIDENT_TASK, TRIAGE_INCIDENT_TASK, ArqTaskQueue
from datapulse_core.settings import Settings
from datapulse_worker.rca import investigate_incident
from datapulse_worker.triage import triage_incident

__all__ = [
    "InvestigationReport",
    "dispatch_task",
    "enqueue_investigation",
    "handle_investigate_incident",
    "handle_triage_incident",
    "run_investigation",
]


class InvestigationReport(BaseModel):
    """Combined triage and RCA result produced by a full CLI investigation."""

    model_config = ConfigDict(frozen=True)

    incident_id: UUID
    triage: TriageDecision | None = None
    rca: RCAResult | None = None


def _parse_incident_id(payload: Mapping[str, Any]) -> UUID:
    raw = payload.get("incident_id")
    if not isinstance(raw, str):
        raise InvalidInputError("task payload must contain an incident_id string")
    try:
        return UUID(raw)
    except ValueError as exc:
        raise InvalidInputError(
            "invalid incident_id in task payload", context={"incident_id": raw}
        ) from exc


async def handle_triage_incident(
    settings: Settings, queue: TaskQueue, payload: Mapping[str, Any], *, job_id: str | None = None
) -> dict[str, Any]:
    """Run triage on an incident and enqueue RCA when triage decides `investigate`."""
    incident_id = _parse_incident_id(payload)
    decision = await asyncio.to_thread(triage_incident, settings, incident_id)
    next_task_id: str | None = None
    if decision.decision == "investigate":
        followup = {"incident_id": str(incident_id)}
        if job_id is not None and isinstance(queue, ArqTaskQueue):
            next_task_id = await queue.enqueue_once(
                INVESTIGATE_INCIDENT_TASK, followup, f"{job_id}:rca"
            )
        else:
            next_task_id = await queue.enqueue(INVESTIGATE_INCIDENT_TASK, followup)
    return {
        "incident_id": str(incident_id),
        "decision": decision.model_dump(mode="json"),
        "next_task_id": next_task_id,
    }


async def handle_investigate_incident(
    settings: Settings, queue: TaskQueue, payload: Mapping[str, Any]
) -> dict[str, Any]:
    """Run RCA on an incident, transitioning `rejected` or `rolled_back` to `investigating`."""
    del queue
    incident_id = _parse_incident_id(payload)

    def run() -> RCAResult:
        _ensure_investigating_if_reopenable(settings, incident_id, actor="worker")
        return investigate_incident(settings, incident_id)

    result = await asyncio.to_thread(run)
    return result.model_dump(mode="json")


async def dispatch_task(
    settings: Settings,
    queue: TaskQueue,
    task_name: str,
    payload: Mapping[str, Any],
    *,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Dispatch a queued worker task by name."""
    if task_name == TRIAGE_INCIDENT_TASK:
        return await handle_triage_incident(settings, queue, payload, job_id=job_id)
    if task_name == INVESTIGATE_INCIDENT_TASK:
        return await handle_investigate_incident(settings, queue, payload)
    raise NotFoundError("unknown worker task", context={"task_name": task_name})


async def enqueue_investigation(
    settings: Settings, queue: TaskQueue, incident_id: UUID, *, actor: str = "cli"
) -> tuple[str, str]:
    """Validate an incident's state and enqueue the appropriate next investigation task."""
    engine = create_db_engine(settings.db_url, connect_args={"connect_timeout": 2})
    try:
        sessions = create_session_factory(engine)
        with session_scope(sessions) as session:
            incident = session.get(Incident, incident_id, with_for_update=True)
            if incident is None:
                raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
            if incident.status in ("open", "triaging"):
                task_name = TRIAGE_INCIDENT_TASK
            elif incident.status == "investigating":
                task_name = INVESTIGATE_INCIDENT_TASK
            elif incident.status in ("rejected", "rolled_back"):
                IncidentService().transition(
                    session, incident_id, "investigating", actor_type="system", actor=actor
                )
                task_name = INVESTIGATE_INCIDENT_TASK
            else:
                raise InvalidTransitionError(
                    f"cannot investigate incident in status {incident.status!r}",
                    context={"incident_id": str(incident_id), "status": incident.status},
                )
    finally:
        engine.dispose()

    task_id = await queue.enqueue(task_name, {"incident_id": str(incident_id)})
    return task_name, task_id


def run_investigation(settings: Settings, incident_id: UUID) -> InvestigationReport:
    """Run triage (if needed) and RCA synchronously for CLI execution."""
    status = _prepare_status_for_cli(settings, incident_id)
    triage_result: TriageDecision | None = None
    if status in ("open", "triaging"):
        triage_result = triage_incident(settings, incident_id)
        if triage_result.decision != "investigate":
            return InvestigationReport(incident_id=incident_id, triage=triage_result, rca=None)
    rca_result = investigate_incident(settings, incident_id)
    return InvestigationReport(incident_id=incident_id, triage=triage_result, rca=rca_result)


def _prepare_status_for_cli(settings: Settings, incident_id: UUID) -> str:
    engine = create_db_engine(settings.db_url, connect_args={"connect_timeout": 2})
    try:
        sessions = create_session_factory(engine)
        with session_scope(sessions) as session:
            incident = session.get(Incident, incident_id, with_for_update=True)
            if incident is None:
                raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
            if incident.status in ("open", "triaging", "investigating"):
                return incident.status
            if incident.status in ("rejected", "rolled_back"):
                IncidentService().transition(
                    session, incident_id, "investigating", actor_type="system", actor="cli"
                )
                return "investigating"
            raise InvalidTransitionError(
                f"cannot investigate incident in status {incident.status!r}",
                context={"incident_id": str(incident_id), "status": incident.status},
            )
    finally:
        engine.dispose()


def _ensure_investigating_if_reopenable(
    settings: Settings, incident_id: UUID, *, actor: str
) -> None:
    engine = create_db_engine(settings.db_url, connect_args={"connect_timeout": 2})
    try:
        sessions = create_session_factory(engine)
        with session_scope(sessions) as session:
            incident = session.get(Incident, incident_id, with_for_update=True)
            if incident is None:
                raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
            if incident.status in ("rejected", "rolled_back"):
                IncidentService().transition(
                    session, incident_id, "investigating", actor_type="system", actor=actor
                )
    finally:
        engine.dispose()
