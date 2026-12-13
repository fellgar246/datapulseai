"""Shared domain vocabulary.

These literal types are the single source of truth for enumerated values used by
the database schema, the API and the agents.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from datapulse_core.ids import new_id

__all__ = [
    "LINEAGE_NODE_ID_PATTERN",
    "AnomalyKind",
    "Citation",
    "DomainEvent",
    "DryRunSummary",
    "EventName",
    "EvidenceItem",
    "EvidenceKind",
    "IncidentStatus",
    "LineageOrigin",
    "RemediationAction",
    "RemediationPlanProposal",
    "RiskLevel",
    "RootCauseCategory",
    "RootCauseHypothesis",
    "RuleType",
    "Severity",
    "literal_values",
]

Severity = Literal["low", "medium", "high", "critical"]
RiskLevel = Literal["low", "medium", "high"]
LineageOrigin = Literal["dbt", "openlineage", "sqlglot"]
LINEAGE_NODE_ID_PATTERN = r"^(source|raw|staging|marts)[.][a-z_][a-z0-9_]*([.][a-z_][a-z0-9_]*)?$"

IncidentStatus = Literal[
    "open",
    "triaging",
    "investigating",
    "proposed",
    "approved",
    "rejected",
    "executing",
    "verifying",
    "resolved",
    "rolled_back",
    "escalated",
]

RuleType = Literal[
    "not_null",
    "unique",
    "accepted_values",
    "range",
    "regex",
    "row_count",
    "freshness",
    "referential",
    "reconciliation",
    "custom_sql",
    "contract",
]

AnomalyKind = Literal[
    "schema_change",
    "volume",
    "null_rate",
    "distinct_count",
    "distribution",
    "segment_volume",
    "freshness",
]

RootCauseCategory = Literal[
    "schema_change",
    "late_data",
    "duplicate_ingestion",
    "upstream_bug",
    "transform_logic",
    "missing_partition",
    "distribution_shift",
]

RemediationAction = Literal[
    "sql_patch",
    "backfill",
    "rerun",
    "revert_commit",
    "add_rule",
    "quarantine",
    "notify_owner",
]

EventName = Literal[
    "pipeline_run.completed",
    "check.failed",
    "anomaly.detected",
    "incident.opened",
    "incident.status_changed",
    "plan.proposed",
    "plan.approved",
    "plan.rejected",
    "plan.executed",
]


EvidenceKind = Literal["query", "lineage", "profile", "check", "change", "knowledge"]


class Citation(BaseModel):
    """Reference to a chunk in the knowledge base supporting an evidence item."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID
    chunk_id: UUID
    title: Annotated[str, Field(min_length=1)]


class EvidenceItem(BaseModel):
    """One piece of evidence backing a root cause hypothesis."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EvidenceKind
    summary: Annotated[str, Field(min_length=1)]
    query: str | None = None
    result_digest: str | None = None
    tool_call_id: str | None = None
    citation: Citation | None = None
    valid: bool | None = None

    @model_validator(mode="after")
    def _validate_kind_fields(self) -> Self:
        if self.kind == "query" and (self.query is None or not self.query.strip()):
            raise ValueError("query evidence requires a non-empty SQL query")
        if self.kind == "knowledge" and self.citation is None:
            raise ValueError("knowledge evidence requires a citation")
        return self


class RootCauseHypothesis(BaseModel):
    """Structured root cause conclusion produced by the RCA agent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    root_node: Annotated[str, Field(pattern=LINEAGE_NODE_ID_PATTERN)]
    category: RootCauseCategory
    explanation: Annotated[str, Field(min_length=1)]
    evidence: Annotated[list[EvidenceItem], Field(min_length=2)]
    confidence: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
    alternatives: list[str] = Field(default_factory=list)


class DryRunSummary(BaseModel):
    """Structured outcome of running a remediation plan in an isolated sandbox."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    passed: bool
    rows_affected: Annotated[int, Field(ge=0)]
    failing_checks_before: Annotated[int, Field(ge=0)]
    failing_checks_after: Annotated[int, Field(ge=0)]
    sample_diff: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    error: str | None = None


class RemediationPlanProposal(BaseModel):
    """Structured remediation plan (§7.2) with deterministic risk and rollback."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: RemediationAction
    target_nodes: Annotated[
        list[Annotated[str, Field(pattern=LINEAGE_NODE_ID_PATTERN)]], Field(min_length=1)
    ]
    statements: Annotated[list[Annotated[str, Field(min_length=1)]], Field(min_length=1)]
    rollback: Annotated[list[Annotated[str, Field(min_length=1)]], Field(min_length=1)]
    risk: RiskLevel
    requires_approvers: Annotated[int, Field(ge=1, le=2)]
    rationale: Annotated[str, Field(min_length=1)]
    dry_run: DryRunSummary | None = None

    @model_validator(mode="after")
    def _validate_approvers_policy(self) -> Self:
        expected = 2 if self.risk == "high" else 1
        if self.requires_approvers != expected:
            raise ValueError(
                f"requires_approvers must be {expected} for risk={self.risk!r}, "
                f"got {self.requires_approvers}"
            )
        return self


class DomainEvent(BaseModel):
    """Something that happened in the platform, delivered to every configured notifier."""

    model_config = ConfigDict(frozen=True)

    name: EventName
    payload: dict[str, Any]
    event_id: UUID = Field(default_factory=new_id)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def literal_values(literal: object) -> tuple[str, ...]:
    """Return the string values of a `Literal[...]` type, in declaration order."""
    values = get_args(literal)
    if not values or not all(isinstance(value, str) for value in values):
        raise TypeError(f"expected a Literal of strings, got {literal!r}")
    return tuple(str(value) for value in values)
