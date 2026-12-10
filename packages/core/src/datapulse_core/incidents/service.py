"""Group signals and record incident changes within the caller's transaction."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from datapulse_core.db.session import lock_dataset
from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    IncidentEvent,
    PipelineRun,
)
from datapulse_core.errors import NotFoundError
from datapulse_core.events import incident_opened_event, incident_status_changed_event, stage_event
from datapulse_core.incidents.grouping import match_lineage
from datapulse_core.incidents.state_machine import ActorType, validate_transition
from datapulse_core.models import IncidentStatus, Severity, literal_values

type Signal = Anomaly | CheckResult

_SEVERITY_RANK = {severity: rank for rank, severity in enumerate(literal_values(Severity))}


class IncidentService:
    """Persist incident changes and their timeline entries as one unit of work."""

    def __init__(
        self, minimum_severity: Severity = "medium", *, group_window_ticks: int = 3
    ) -> None:
        minimum_rank = _SEVERITY_RANK[minimum_severity]
        self._eligible_severities = tuple(
            severity for severity, rank in _SEVERITY_RANK.items() if rank >= minimum_rank
        )
        self._group_window_ticks = group_window_ticks

    def record_run_signals(self, session: Session, run: PipelineRun) -> Incident | None:
        """Link qualifying unassigned signals from this run to an active incident."""
        lock_dataset(session, run.dataset_id)
        signals: list[Signal] = [
            *session.scalars(
                select(Anomaly).where(
                    Anomaly.dataset_id == run.dataset_id,
                    Anomaly.last_run_id == run.id,
                    Anomaly.status == "open",
                    Anomaly.incident_id.is_(None),
                    Anomaly.severity.in_(self._eligible_severities),
                )
            ),
            *session.scalars(
                select(CheckResult).where(
                    CheckResult.dataset_id == run.dataset_id,
                    CheckResult.pipeline_run_id == run.id,
                    CheckResult.status == "failed",
                    CheckResult.incident_id.is_(None),
                    CheckResult.severity.in_(self._eligible_severities),
                )
            ),
        ]
        if not signals:
            return None

        dataset = session.scalars(select(Dataset.node_id).where(Dataset.id == run.dataset_id)).one()
        match = match_lineage(session, run, dataset, self._group_window_ticks)
        incident = match.incident if match else _active_incident(session, run.dataset_id)
        root_change: dict[str, str | None] = {}
        if match and match.promote_root:
            root_change = {
                "previous_candidate_root": match.incident.candidate_root_node,
                "candidate_root": dataset,
            }
            match.incident.candidate_root_node = dataset
        for signal in sorted(signals, key=lambda item: (item.created_at, item.id)):
            payload: dict[str, object] = {
                "dataset": dataset,
                "signal_id": str(signal.id),
                "signal_type": "anomaly" if isinstance(signal, Anomaly) else "check_result",
                "severity": signal.severity,
                **root_change,
            }
            root_change.clear()
            if incident is None:
                incident = Incident(
                    title=f"Data quality incident on {dataset}",
                    status="open",
                    severity=signal.severity,
                    candidate_root_node=dataset,
                    detected_at=signal.created_at,
                )
                session.add(incident)
                session.flush()
                event_type, target = "incident.opened", "open"
                payload["candidate_root"] = dataset
                stage_event(
                    session,
                    incident_opened_event(
                        incident_id=incident.id,
                        severity=cast(Severity, incident.severity),
                        candidate_root=dataset,
                    ),
                )
            else:
                event_type, target = "incident.signal_attached", None
                if _SEVERITY_RANK[signal.severity] > _SEVERITY_RANK[incident.severity]:
                    payload["previous_incident_severity"] = incident.severity
                    incident.severity = signal.severity
            payload["incident_severity"] = incident.severity
            signal.incident_id = incident.id
            session.add(
                IncidentEvent(
                    incident_id=incident.id,
                    actor_type="system",
                    actor="pipeline",
                    event_type=event_type,
                    to_status=target,
                    payload=payload,
                    created_at=datetime.now(UTC),
                )
            )
        return incident

    def transition(
        self,
        session: Session,
        incident_id: UUID,
        target: IncidentStatus,
        *,
        actor_type: ActorType,
        actor: str,
        payload: Mapping[str, object] | None = None,
    ) -> Incident:
        """Validate the current state under a row lock and append the transition event."""
        incident = session.get(Incident, incident_id, with_for_update=True, populate_existing=True)
        if incident is None:
            raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
        previous = cast(IncidentStatus, incident.status)
        validate_transition(previous, target, actor_type)
        incident.status = target
        now = datetime.now(UTC)
        if target == "resolved":
            incident.resolved_at = now
        session.add(
            IncidentEvent(
                incident_id=incident_id,
                actor_type=actor_type,
                actor=actor,
                event_type="incident.status_changed",
                from_status=previous,
                to_status=target,
                payload=dict(payload or {}),
                created_at=now,
            )
        )
        stage_event(
            session,
            incident_status_changed_event(
                incident_id=incident_id, previous=previous, target=target, actor=actor
            ),
        )
        return incident


def _active_incident(session: Session, dataset_id: UUID) -> Incident | None:
    anomaly = select(Anomaly.id).where(
        Anomaly.dataset_id == dataset_id, Anomaly.incident_id == Incident.id
    )
    check = select(CheckResult.id).where(
        CheckResult.dataset_id == dataset_id, CheckResult.incident_id == Incident.id
    )
    return session.scalar(
        select(Incident)
        .where(Incident.status != "resolved", or_(anomaly.exists(), check.exists()))
        .order_by(Incident.detected_at.desc(), Incident.id.desc())
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
