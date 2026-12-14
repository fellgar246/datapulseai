"""Consume `execute_plan` tasks: run an approved plan and close out its incident."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from datapulse_core.approvals import ApprovalService
from datapulse_core.db.session import create_db_engine, create_session_factory, session_scope
from datapulse_core.db.tables import Incident, IncidentEvent, RemediationPlan
from datapulse_core.errors import InvalidTransitionError, NotFoundError, PermissionDeniedError
from datapulse_core.events import plan_executed_event, stage_event
from datapulse_core.incidents.service import IncidentService
from datapulse_core.models import IncidentStatus
from datapulse_core.notifiers.sse import SseNotifier
from datapulse_core.settings import Settings
from datapulse_executor import PlanExecutor
from datapulse_worker.warehouse import writable_warehouse

__all__ = ["ExecutionReport", "execute_remediation_plan"]

_ACTOR = "executor"
type Outcome = Literal["promoted", "rolled_back"]


@dataclass(frozen=True, slots=True)
class ExecutionReport:
    """Outcome of an approved plan and the status its incident ended in."""

    plan_id: UUID
    incident_id: UUID
    outcome: Outcome
    incident_status: IncidentStatus
    failing_checks_after: int
    error: str | None = None


def execute_remediation_plan(settings: Settings, plan_id: UUID) -> ExecutionReport:
    """Execute an approved plan and move its incident to `resolved` or `rolled_back`.

    `PlanExecutor` checks the approvals again, writes the warehouse and updates the plan
    with the executor's credentials. The incident's transitions
    (`approved` -> `executing` -> `verifying` -> `resolved`/`rolled_back`) are recorded
    with the API role, which owns the incident timeline. A retry after the plan already
    ran only finishes those transitions.

    Raises:
        NotFoundError: If the plan or its incident does not exist.
        PermissionDeniedError: If the plan lacks its approval quorum.
        InvalidTransitionError: If the plan or incident is not awaiting execution.
    """
    api_engine = create_db_engine(settings.db_url, connect_args={"connect_timeout": 2})
    executor_engine = create_db_engine(
        settings.db_executor_url, connect_args={"connect_timeout": 2}
    )
    notifier = SseNotifier(str(settings.redis_url))
    try:
        api_sessions = create_session_factory(api_engine)
        incident_id, plan_status = _start_execution(api_sessions, plan_id)
        notifier.publish_wakeup(incident_id, event_name="incident.status_changed")

        failing_after = 0
        error: str | None = None
        if plan_status == "approved":
            with writable_warehouse(settings) as warehouse:
                result = PlanExecutor(
                    create_session_factory(executor_engine), warehouse, actor=_ACTOR
                ).execute(plan_id)
            outcome: Outcome = result.outcome
            failing_after, error = result.failing_checks_after, result.error
        else:
            outcome = "promoted" if plan_status == "executed" else "rolled_back"

        final_status = _finish_execution(
            api_sessions, incident_id, plan_id, outcome=outcome, error=error
        )
        notifier.publish_wakeup(incident_id, event_name="plan.executed")
    finally:
        api_engine.dispose()
        executor_engine.dispose()

    return ExecutionReport(
        plan_id=plan_id,
        incident_id=incident_id,
        outcome=outcome,
        incident_status=final_status,
        failing_checks_after=failing_after,
        error=error,
    )


def _start_execution(sessions: sessionmaker[Session], plan_id: UUID) -> tuple[UUID, str]:
    """Move the incident to `executing` and return it with the plan's current status."""
    with session_scope(sessions) as session:
        plan = session.get(RemediationPlan, plan_id)
        if plan is None:
            raise NotFoundError("remediation plan not found", context={"plan_id": str(plan_id)})
        incident = session.get(Incident, plan.incident_id, with_for_update=True)
        if incident is None:
            raise NotFoundError(
                "incident not found", context={"incident_id": str(plan.incident_id)}
            )
        context = {"plan_id": str(plan_id), "plan_status": plan.status, "status": incident.status}

        if plan.status == "approved":
            if not ApprovalService().has_sufficient_approvals(session, plan_id):
                raise PermissionDeniedError(
                    "remediation plan does not have sufficient approvals for execution",
                    context=context,
                )
            if incident.status == "approved":
                IncidentService().transition(
                    session,
                    incident.id,
                    "executing",
                    actor_type="system",
                    actor=_ACTOR,
                    payload={"plan_id": str(plan_id)},
                )
            elif incident.status != "executing":
                raise InvalidTransitionError(
                    f"cannot execute a plan for an incident in status {incident.status!r}",
                    context=context,
                )
        elif not (
            plan.status in ("executed", "rolled_back")
            and incident.status in ("executing", "verifying")
        ):
            raise InvalidTransitionError(
                f"cannot execute a plan in status {plan.status!r}", context=context
            )
        return incident.id, plan.status


def _finish_execution(
    sessions: sessionmaker[Session],
    incident_id: UUID,
    plan_id: UUID,
    *,
    outcome: Outcome,
    error: str | None,
) -> IncidentStatus:
    incidents = IncidentService()
    target: IncidentStatus = "resolved" if outcome == "promoted" else "rolled_back"
    payload = {"plan_id": str(plan_id), "outcome": outcome}
    with session_scope(sessions) as session:
        incident = session.get(Incident, incident_id, with_for_update=True)
        if incident is None:
            raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
        if incident.status == "executing":
            incidents.transition(
                session,
                incident_id,
                "verifying",
                actor_type="system",
                actor=_ACTOR,
                payload=payload,
            )
        incidents.transition(
            session, incident_id, target, actor_type="system", actor=_ACTOR, payload=payload
        )
        session.add(
            IncidentEvent(
                incident_id=incident_id,
                actor_type="system",
                actor=_ACTOR,
                event_type="plan.executed",
                payload=payload | {"error": error},
            )
        )
        stage_event(session, plan_executed_event(plan_id=plan_id, outcome=outcome))
    return target
