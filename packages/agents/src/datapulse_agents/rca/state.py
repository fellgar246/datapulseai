"""State and context models for the LangGraph RCA workflow."""

from datetime import datetime
from typing import Literal, TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from datapulse_agents.rca.feedback import ReviewerFeedback
from datapulse_agents.rca.verify import VerificationResult
from datapulse_core.interfaces import LLMMessage, ToolCall
from datapulse_core.models import EvidenceKind, IncidentStatus, RootCauseHypothesis, Severity

__all__ = [
    "RCAContext",
    "RCAIncident",
    "RCAOutcome",
    "RCAReconciliation",
    "RCAResult",
    "RCASignal",
    "RCAState",
]

type RCAOutcome = Literal["accepted", "escalated"]


class RCAIncident(BaseModel):
    """Incident metadata passed to the RCA agent as untrusted input."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: UUID
    title: str
    status: IncidentStatus
    severity: Severity
    candidate_root_node: str | None
    detected_at: datetime


class RCASignal(BaseModel):
    """Summary of one anomaly or failed check linked to the incident."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    source: Literal["anomaly", "check"]
    dataset: str
    signal: str
    severity: Severity
    value: float | None = None


class RCAReconciliation(BaseModel):
    """The expected and observed expressions of a failed reconciliation check."""

    model_config = ConfigDict(frozen=True)

    dataset: str
    rule_key: str
    first_failed_tick: int | None
    left_sql: str
    right_sql: str


class RCAContext(BaseModel):
    """Initial structured context provided to the RCA planning step."""

    model_config = ConfigDict(frozen=True)

    incident: RCAIncident
    signals: tuple[RCASignal, ...]
    reconciliations: tuple[RCAReconciliation, ...] = Field(default=(), exclude=True)
    reviewer_feedback: tuple[ReviewerFeedback, ...] = Field(default=(), exclude=True)


class RCAResult(BaseModel):
    """Final outcome of an RCA agent run."""

    model_config = ConfigDict(frozen=True)

    incident_id: UUID
    run_id: UUID
    outcome: RCAOutcome
    hypothesis: RootCauseHypothesis | None = None
    verification: VerificationResult | None = None
    escalation_reason: str | None = None


class _RequiredRCAState(TypedDict):
    incident_id: UUID
    run_id: UUID
    context: RCAContext


class RCAState(_RequiredRCAState, total=False):
    """Explicit state passed between LangGraph nodes in the RCA workflow."""

    messages: list[LLMMessage]
    pending_tool_calls: list[ToolCall]
    query_digests: dict[str, str]
    observed_evidence: dict[str, tuple[EvidenceKind, str]]
    candidate_hypothesis: RootCauseHypothesis | None
    verification: VerificationResult | None
    escalation_reason: str | None
    outcome: RCAOutcome
    plan_summary: str
    decision_retry_used: bool
    reconciliation_observed: bool
    result: RCAResult


class EscalateInput(BaseModel):
    """Tool payload submitted by the model when it cannot conclude confidently."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reason: str = Field(min_length=1)
