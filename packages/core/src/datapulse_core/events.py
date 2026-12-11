"""Construct platform events, stage them transactionally and dispatch them."""

from collections.abc import Sequence
from datetime import UTC, datetime
from time import monotonic
from typing import Literal, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from datapulse_core.db.session import session_scope
from datapulse_core.db.tables import DomainEventRecord
from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.interfaces import Notifier, TaskQueue
from datapulse_core.logging import get_logger
from datapulse_core.models import AnomalyKind, DomainEvent, EventName, IncidentStatus, Severity

type CompletionStatus = Literal["succeeded", "failed"]

_logger = get_logger(__name__)


class EventBus:
    """Deliver an event to all configured notifiers, isolating sink failures."""

    def __init__(self, notifiers: Sequence[Notifier], *, required: Sequence[Notifier] = ()) -> None:
        self._notifiers = tuple(notifiers)
        self._required = tuple(required)

    def publish(self, event: DomainEvent) -> None:
        for notifier in self._required:
            notifier.notify(event)
        for notifier in self._notifiers:
            try:
                notifier.notify(event)
            except Exception as exc:
                _logger.warning(
                    "domain_event_delivery_failed",
                    event_id=str(event.event_id),
                    event_name=event.name,
                    notifier=type(notifier).__name__,
                    error=type(exc).__name__,
                )


def stage_event(session: Session, event: DomainEvent, *, dedupe_key: str | None = None) -> None:
    """Stage an event with its originating write and keep the first envelope on replay."""
    session.execute(
        insert(DomainEventRecord)
        .values(
            id=event.event_id,
            name=event.name,
            payload=event.payload,
            occurred_at=event.occurred_at,
            dedupe_key=dedupe_key,
        )
        .on_conflict_do_nothing()
    )


def dispatch_pending_events(sessions: sessionmaker[Session], bus: EventBus) -> int:
    """Dispatch committed events in a bounded polling cycle."""
    deadline = monotonic() + 15
    dispatched = 0
    while dispatched < 100 and monotonic() < deadline:
        with session_scope(sessions) as session:
            record = session.scalar(
                select(DomainEventRecord)
                .where(DomainEventRecord.dispatched_at.is_(None))
                .order_by(DomainEventRecord.occurred_at, DomainEventRecord.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if record is None:
                break
            event = DomainEvent(
                name=cast(EventName, record.name),
                payload=record.payload,
                event_id=record.id,
                occurred_at=record.occurred_at,
            )
            try:
                bus.publish(event)
            except DependencyUnavailableError:
                _logger.warning("required_event_delivery_pending", event_id=str(record.id))
                break
            record.dispatched_at = datetime.now(UTC)
        dispatched += 1
    return dispatched


def pipeline_run_completed_event(
    *, pipeline_run_id: UUID, dataset: str, tick: int | None, status: CompletionStatus
) -> DomainEvent:
    return DomainEvent(
        name="pipeline_run.completed",
        payload={
            "pipeline_run_id": str(pipeline_run_id),
            "dataset": dataset,
            "tick": tick,
            "status": status,
        },
    )


def check_failed_event(
    *, check_result_id: UUID, rule_id: UUID, dataset: str, severity: Severity
) -> DomainEvent:
    return DomainEvent(
        name="check.failed",
        payload={
            "check_result_id": str(check_result_id),
            "rule_id": str(rule_id),
            "dataset": dataset,
            "severity": severity,
        },
    )


def anomaly_detected_event(
    *, anomaly_id: UUID, dataset: str, kind: AnomalyKind, score: float
) -> DomainEvent:
    return DomainEvent(
        name="anomaly.detected",
        payload={"anomaly_id": str(anomaly_id), "dataset": dataset, "kind": kind, "score": score},
    )


def incident_opened_event(
    *, incident_id: UUID, severity: Severity, candidate_root: str | None
) -> DomainEvent:
    return DomainEvent(
        name="incident.opened",
        payload={
            "incident_id": str(incident_id),
            "severity": severity,
            "candidate_root": candidate_root,
        },
    )


def incident_status_changed_event(
    *, incident_id: UUID, previous: IncidentStatus, target: IncidentStatus, actor: str
) -> DomainEvent:
    return DomainEvent(
        name="incident.status_changed",
        payload={"incident_id": str(incident_id), "from": previous, "to": target, "actor": actor},
    )


def plan_proposed_event(
    *, plan_id: UUID, incident_id: UUID, risk: Literal["low", "medium", "high"]
) -> DomainEvent:
    return DomainEvent(
        name="plan.proposed",
        payload={"plan_id": str(plan_id), "incident_id": str(incident_id), "risk": risk},
    )


def plan_decision_event(
    *, plan_id: UUID, approved: bool, actor: str, comment: str | None = None
) -> DomainEvent:
    payload = {"plan_id": str(plan_id), "actor": actor}
    if comment is not None:
        payload["comment"] = comment
    return DomainEvent(name="plan.approved" if approved else "plan.rejected", payload=payload)


def plan_executed_event(
    *, plan_id: UUID, outcome: Literal["promoted", "rolled_back"]
) -> DomainEvent:
    return DomainEvent(name="plan.executed", payload={"plan_id": str(plan_id), "outcome": outcome})


async def publish_pipeline_run_completed(
    queue: TaskQueue,
    *,
    pipeline_run_id: UUID,
    dataset: str,
    tick: int | None,
    status: CompletionStatus,
) -> str:
    """Enqueue a completed materialization for task consumers."""
    event = pipeline_run_completed_event(
        pipeline_run_id=pipeline_run_id, dataset=dataset, tick=tick, status=status
    )
    return await queue.enqueue(event.name, event.payload)


async def publish_check_failed(
    queue: TaskQueue, *, check_result_id: UUID, rule_id: UUID, dataset: str, severity: Severity
) -> str:
    """Enqueue a failed check for task consumers."""
    event = check_failed_event(
        check_result_id=check_result_id, rule_id=rule_id, dataset=dataset, severity=severity
    )
    return await queue.enqueue(event.name, event.payload)


async def publish_anomaly_detected(
    queue: TaskQueue, *, anomaly_id: UUID, dataset: str, kind: AnomalyKind, score: float
) -> str:
    """Enqueue a new anomaly episode for task consumers."""
    event = anomaly_detected_event(anomaly_id=anomaly_id, dataset=dataset, kind=kind, score=score)
    return await queue.enqueue(event.name, event.payload)
