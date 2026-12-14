"""Propose a remediation plan after an accepted RCA and dry-run it in the sandbox."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.llm import build_llm_provider
from datapulse_agents.remediation import (
    InvalidPlanDraftError,
    InvalidPlanSqlError,
    RemediationAgent,
)
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_core.db.session import create_db_engine, create_session_factory, session_scope
from datapulse_core.db.tables import Incident, RemediationPlan
from datapulse_core.errors import InvalidInputError, InvalidTransitionError, NotFoundError
from datapulse_core.incidents.service import IncidentService
from datapulse_core.models import DryRunSummary
from datapulse_core.notifiers.sse import SseNotifier
from datapulse_core.settings import Settings
from datapulse_executor import dry_run_plan
from datapulse_worker.tools import agent_tools
from datapulse_worker.warehouse import sql_dialect, writable_warehouse

__all__ = [
    "RemediationEscalation",
    "RemediationOutcome",
    "dry_run_remediation_plan",
    "propose_remediation",
]

INVALID_SQL_REASON = "remediation_invalid_sql"
INVALID_PLAN_REASON = "remediation_invalid_plan"


@dataclass(frozen=True, slots=True)
class RemediationOutcome:
    """The plan proposed (or found pending) for an incident and its sandbox dry-run."""

    incident_id: UUID
    plan_id: UUID
    plan_number: int
    action: str
    proposed: bool
    """False when the task was retried and reused a plan proposed by an earlier attempt."""
    dry_run: DryRunSummary


@dataclass(frozen=True, slots=True)
class RemediationEscalation:
    """The incident was escalated because no valid plan could be proposed."""

    incident_id: UUID
    reason: str
    problems: tuple[str, ...]


def propose_remediation(
    settings: Settings, incident_id: UUID
) -> RemediationOutcome | RemediationEscalation:
    """Propose a plan for an incident with an accepted hypothesis, then dry-run it.

    The task is safe to retry: an incident already in `proposed` reuses its pending
    plan, and a plan that already has a dry-run is not run again. When the model keeps
    proposing invalid plans (for example SQL actions whose statements are not SQL), the
    incident is escalated to a human instead of being retried.

    Raises:
        NotFoundError: If the incident does not exist.
        InvalidInputError: If the incident has no accepted hypothesis.
        InvalidTransitionError: If the incident is past the proposal stage.
    """
    engine = create_db_engine(settings.db_url, connect_args={"connect_timeout": 2})
    notifier = SseNotifier(str(settings.redis_url))
    try:
        sessions = create_session_factory(engine)
        pending = _pending_plan(sessions, incident_id)
        if pending is None:
            with agent_tools(settings) as tools:
                agent = RemediationAgent(
                    sessions,
                    build_llm_provider(settings),
                    settings.llm_model_reasoning,
                    BudgetLimits.from_settings(settings),
                    tools=tools,
                    sql_dialect=sql_dialect(settings),
                    on_commit=lambda inc_id, event_name: notifier.publish_wakeup(
                        inc_id, event_name=event_name
                    ),
                )
                try:
                    result = agent.propose(incident_id)
                except InvalidPlanDraftError as exc:
                    reason = (
                        INVALID_SQL_REASON
                        if isinstance(exc, InvalidPlanSqlError)
                        else INVALID_PLAN_REASON
                    )
                    _escalate(sessions, incident_id, reason, exc.problems)
                    notifier.publish_wakeup(incident_id, event_name="incident.status_changed")
                    return RemediationEscalation(
                        incident_id=incident_id, reason=reason, problems=exc.problems
                    )
            plan_id, plan_number, action = result.plan_id, result.plan_number, result.plan.action
            existing_dry_run = None
        else:
            plan_id, plan_number, action, existing_dry_run = pending
    finally:
        engine.dispose()

    if existing_dry_run is not None:
        summary = DryRunSummary.model_validate(existing_dry_run)
    else:
        summary = dry_run_remediation_plan(settings, plan_id)
        notifier.publish_wakeup(incident_id, event_name="plan.proposed")
    return RemediationOutcome(
        incident_id=incident_id,
        plan_id=plan_id,
        plan_number=plan_number,
        action=action,
        proposed=pending is None,
        dry_run=summary,
    )


def dry_run_remediation_plan(settings: Settings, plan_id: UUID) -> DryRunSummary:
    """Dry-run a persisted plan in the sandbox schema with the executor's credentials."""
    engine = create_db_engine(settings.db_executor_url, connect_args={"connect_timeout": 2})
    try:
        with writable_warehouse(settings) as warehouse:
            return dry_run_plan(create_session_factory(engine), warehouse, plan_id)
    finally:
        engine.dispose()


def _pending_plan(
    sessions: sessionmaker[Session], incident_id: UUID
) -> tuple[UUID, int, str, dict[str, object] | None] | None:
    """Return the plan an earlier attempt proposed, or None when a plan must be proposed."""
    with session_scope(sessions) as session:
        incident = session.get(Incident, incident_id)
        if incident is None:
            raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
        if incident.status == "investigating":
            if incident.hypothesis is None:
                raise InvalidInputError(
                    "remediation requires an accepted root cause hypothesis",
                    context={"incident_id": str(incident_id)},
                )
            return None
        if incident.status == "proposed":
            plan = session.scalar(
                select(RemediationPlan)
                .where(
                    RemediationPlan.incident_id == incident_id,
                    RemediationPlan.status == "proposed",
                )
                .order_by(RemediationPlan.created_at.desc())
                .limit(1)
            )
            if plan is not None:
                return plan.id, plan.number, plan.action, plan.dry_run
        raise InvalidTransitionError(
            f"cannot propose remediation for an incident in status {incident.status!r}",
            context={"incident_id": str(incident_id), "status": incident.status},
        )


def _escalate(
    sessions: sessionmaker[Session], incident_id: UUID, reason: str, problems: tuple[str, ...]
) -> None:
    with session_scope(sessions) as session:
        IncidentService().transition(
            session,
            incident_id,
            "escalated",
            actor_type="system",
            actor="remediation",
            payload={"reason": reason, "problems": list(problems)},
        )
