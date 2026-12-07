"""Response schemas for the metadata read endpoints."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from datapulse_core.models import (
    AnomalyKind,
    IncidentStatus,
    RemediationAction,
    RootCauseCategory,
    RuleType,
    Severity,
)

type DatasetLayer = Literal["source", "raw", "staging", "marts"]
type CheckStatus = Literal["passed", "failed", "error"]


class ReadModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ProfileRead(ReadModel):
    id: UUID
    pipeline_run_id: UUID
    measured_at: datetime
    tick: int | None
    column_name: str | None
    segment: str | None
    metric: str
    value: float | None


class ProfileSnapshot(ReadModel):
    pipeline_run_id: UUID
    measured_at: datetime
    tick: int | None
    metrics: list[ProfileRead]


class DatasetRead(ReadModel):
    id: UUID
    node_id: str
    layer: DatasetLayer
    name: str
    description: str | None
    owner: str | None
    tags: list[str]
    health: Literal["healthy", "warning", "critical", "unknown"]
    freshness_sla_seconds: int | None
    freshness_lag_seconds: float | None
    last_run_id: UUID | None
    last_run_at: datetime | None


class DatasetColumnRead(ReadModel):
    name: str
    data_type: str
    ordinal: int
    is_nullable: bool = Field(validation_alias=AliasChoices("is_nullable", "nullable"))
    is_pii: bool = False
    description: str | None = None


class DatasetDetail(DatasetRead):
    columns: list[DatasetColumnRead]
    latest_profile: ProfileSnapshot | None


class CheckRead(ReadModel):
    id: UUID
    dataset: str
    dataset_id: UUID
    pipeline_run_id: UUID
    rule_id: UUID
    rule_key: str
    rule_type: RuleType
    incident_id: UUID | None
    status: CheckStatus
    severity: Severity
    observed_value: float | None
    threshold: dict[str, object] | None
    message: str | None
    created_at: datetime


class AnomalyRead(ReadModel):
    id: UUID
    dataset: str
    dataset_id: UUID
    incident_id: UUID | None
    column_name: str | None
    kind: AnomalyKind
    detector: str
    status: Literal["open", "resolved"]
    severity: Severity
    score: float
    threshold: float
    reference_window: dict[str, object]
    explanation: str
    first_run_id: UUID
    last_run_id: UUID
    last_seen_tick: int | None
    occurrences: int
    created_at: datetime
    updated_at: datetime


class IncidentRead(ReadModel):
    id: UUID
    number: int
    title: str
    status: IncidentStatus
    severity: Severity
    candidate_root_node: str | None
    root_cause_category: RootCauseCategory | None
    detected_at: datetime
    resolved_at: datetime | None
    updated_at: datetime


class PlanSummary(ReadModel):
    id: UUID
    number: int
    action: RemediationAction
    target_nodes: list[str]
    risk: Literal["low", "medium", "high"]
    status: Literal[
        "proposed", "approved", "rejected", "executing", "executed", "rolled_back", "failed"
    ]
    rationale: str
    requires_approvers: int
    executed_at: datetime | None
    created_at: datetime


class IncidentDetail(IncidentRead):
    hypothesis: dict[str, object] | None
    checks: list[CheckRead]
    anomalies: list[AnomalyRead]
    plans: list[PlanSummary]


class IncidentEventRead(ReadModel):
    id: UUID
    incident_id: UUID
    actor_type: Literal["system", "agent", "human"]
    actor: str
    event_type: str
    from_status: IncidentStatus | None
    to_status: IncidentStatus | None
    payload: dict[str, object]
    created_at: datetime
