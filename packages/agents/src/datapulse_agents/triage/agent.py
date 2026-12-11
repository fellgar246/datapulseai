"""Classify and update one incident using a recorded fast-model completion."""

from collections.abc import Callable
from contextlib import suppress
from uuid import UUID

from sqlalchemy import literal, select, union_all, update
from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.runtime.budget import BudgetExceededError, BudgetLimits
from datapulse_agents.runtime.recorder import AgentRecorder
from datapulse_agents.triage.models import (
    IncidentSummary,
    TriageContext,
    TriageDecision,
    TriageSignal,
)
from datapulse_agents.triage.prompt import build_request, parse_decision
from datapulse_core.db.session import session_scope
from datapulse_core.db.tables import (
    AgentRun,
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    IncidentEvent,
    QualityRule,
)
from datapulse_core.errors import (
    DataPulseError,
    InvalidInputError,
    InvalidTransitionError,
    NotFoundError,
)
from datapulse_core.incidents.service import IncidentService
from datapulse_core.interfaces import LLMProvider
from datapulse_core.models import Severity, literal_values

_SEVERITIES = literal_values(Severity)


class TriageAgent:
    """Record the model's decision and apply it through the incident state machine."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        provider: LLMProvider,
        model: str,
        limits: BudgetLimits,
        *,
        on_commit: Callable[[UUID, str], None] | None = None,
    ) -> None:
        self._sessions = sessions
        self._provider = provider
        self._model = model
        self._on_commit = on_commit
        self._recorder = AgentRecorder(sessions, limits, on_commit=on_commit)
        self._incidents = IncidentService()

    def run(self, incident_id: UUID) -> TriageDecision:
        prepared = self._prepare(incident_id)
        if isinstance(prepared, TriageDecision):
            return prepared

        run_id = self._recorder.start("triage", self._model, incident_id=incident_id)
        try:
            response = self._recorder.complete(
                run_id,
                self._provider,
                build_request(self._model, prepared),
                partial_summary="Triage has collected the incident signals.",
            )
            decision = parse_decision(response, prepared)
            with session_scope(self._sessions) as session:
                self._recorder.finish(
                    run_id, "succeeded", result=decision.model_dump(mode="json"), session=session
                )
                self._apply(session, incident_id, decision)
        except BudgetExceededError:
            raise
        except Exception as exc:
            code = exc.code if isinstance(exc, DataPulseError) else "triage_failed"
            self._recorder.finish(run_id, "failed", error=code)
            raise
        if self._on_commit is not None:
            with suppress(Exception):
                self._on_commit(incident_id, "incident.status_changed")
        return decision

    def _prepare(self, incident_id: UUID) -> TriageContext | TriageDecision:
        with session_scope(self._sessions) as session:
            incident = session.get(Incident, incident_id, with_for_update=True)
            if incident is None:
                raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
            recorded = session.scalar(
                select(AgentRun.result)
                .where(
                    AgentRun.incident_id == incident_id,
                    AgentRun.agent == "triage",
                    AgentRun.outcome == "succeeded",
                )
                .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
                .limit(1)
            )
            if recorded is not None:
                return TriageDecision.model_validate(recorded)
            if incident.status == "open":
                self._incidents.transition(
                    session, incident_id, "triaging", actor_type="system", actor="triage"
                )
            else:
                _require_triaging(incident)
            candidates = session.scalars(
                select(Incident)
                .where(Incident.id != incident_id, Incident.status == "open")
                .order_by(Incident.detected_at, Incident.id)
            )
            return TriageContext(
                incident=IncidentSummary.model_validate(incident),
                signals=_signals(session, incident_id),
                open_incidents=tuple(IncidentSummary.model_validate(item) for item in candidates),
            )

    def _apply(self, session: Session, incident_id: UUID, decision: TriageDecision) -> None:
        target_id = decision.merge_into
        ids = (incident_id,) if target_id is None else (incident_id, target_id)
        locked = {
            row.id: row
            for row in session.scalars(
                select(Incident)
                .where(Incident.id.in_(ids))
                .order_by(Incident.detected_at, Incident.id)
                .with_for_update()
            )
        }
        incident = locked.get(incident_id)
        if incident is None:
            raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
        _require_triaging(incident)
        if target_id is not None:
            target = locked.get(target_id)
            if target is None or target.id == incident_id or target.status != "open":
                raise InvalidInputError("merge target must be another open incident")
            _merge_signals(session, incident, target, decision)

        changed = self._incidents.transition(
            session,
            incident_id,
            "investigating" if decision.decision == "investigate" else "resolved",
            actor_type="agent",
            actor="triage",
            payload=decision.model_dump(mode="json"),
        )
        changed.severity = decision.severity


def _require_triaging(incident: Incident) -> None:
    if incident.status != "triaging":
        raise InvalidTransitionError(
            "the incident is not awaiting a triage decision",
            context={"incident_id": str(incident.id), "status": incident.status},
        )


def _signals(session: Session, incident_id: UUID) -> tuple[TriageSignal, ...]:
    observed = union_all(
        select(
            literal("anomaly").label("source"),
            Dataset.node_id.label("dataset"),
            Anomaly.kind.label("signal"),
            Anomaly.severity,
            Anomaly.score.label("value"),
            Anomaly.id,
        )
        .select_from(Anomaly)
        .join(Dataset, Dataset.id == Anomaly.dataset_id)
        .where(Anomaly.incident_id == incident_id),
        select(
            literal("check"),
            Dataset.node_id,
            QualityRule.rule_key,
            CheckResult.severity,
            CheckResult.observed_value,
            CheckResult.id,
        )
        .select_from(CheckResult)
        .join(Dataset, Dataset.id == CheckResult.dataset_id)
        .join(QualityRule, QualityRule.id == CheckResult.rule_id)
        .where(CheckResult.incident_id == incident_id),
    ).subquery()
    return tuple(
        TriageSignal.model_validate(row)
        for row in session.execute(
            select(observed).order_by(
                observed.c.dataset, observed.c.source, observed.c.signal, observed.c.id
            )
        )
    )


def _merge_signals(
    session: Session, source: Incident, target: Incident, decision: TriageDecision
) -> None:
    for signal in (Anomaly, CheckResult):
        session.execute(
            update(signal).where(signal.incident_id == source.id).values(incident_id=target.id)
        )
    target.severity = max(target.severity, decision.severity, key=_SEVERITIES.index)
    session.add(
        IncidentEvent(
            incident_id=target.id,
            actor_type="agent",
            actor="triage",
            event_type="incident.merged",
            payload={
                "merged_incident_id": str(source.id),
                "justification": decision.justification,
                "severity": target.severity,
            },
        )
    )
