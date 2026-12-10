"""Inputs and JSON results of the agent's read tools."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, RootModel

from datapulse_core.models import (
    LINEAGE_NODE_ID_PATTERN,
    AnomalyKind,
    LineageOrigin,
    RuleType,
    Severity,
)

DatasetId = Annotated[str, Field(pattern=r"^(source|raw|staging|marts)[.][a-z_][a-z0-9_]*$")]
NodeId = Annotated[str, Field(pattern=LINEAGE_NODE_ID_PATTERN)]
ColumnName = Annotated[str, Field(min_length=1)]
Tick = Annotated[int, Field(ge=0, strict=True)]


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RunSqlInput(ToolInput):
    query: Annotated[str, Field(min_length=1)]


class RunSqlOutput(BaseModel):
    columns: tuple[str, ...]
    rows: Annotated[tuple[tuple[JsonValue, ...], ...], Field(max_length=200)]
    truncated: bool
    elapsed_ms: Annotated[float, Field(ge=0, allow_inf_nan=False)]


class GetLineageInput(ToolInput):
    node_id: NodeId
    direction: Literal["up", "down"]
    depth: Annotated[int, Field(ge=0, le=5, strict=True)] = 2


class LineageNodeOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    node_id: str
    kind: Literal["source", "table", "column"]
    layer: str
    parent_node_id: str | None


class LineageEdgeOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    upstream: str
    downstream: str
    origin: LineageOrigin


class GetLineageOutput(BaseModel):
    version: int
    nodes: tuple[LineageNodeOutput, ...]
    edges: tuple[LineageEdgeOutput, ...]


class GetProfileHistoryInput(ToolInput):
    dataset: DatasetId
    column: ColumnName | None = None
    metric: Annotated[str, Field(min_length=1)]
    window_ticks: Annotated[int, Field(ge=1, le=168, strict=True)] = 168


class GetProfileHistoryOutput(
    RootModel[Annotated[tuple[tuple[Tick, float | None], ...], Field(max_length=168)]]
):
    pass


class GetCheckResultsInput(ToolInput):
    dataset: DatasetId
    since_tick: Tick


class CheckResultOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    rule_id: UUID
    rule_key: str
    rule_type: RuleType
    dataset: str
    pipeline_run_id: UUID
    incident_id: UUID | None
    tick: Tick
    status: Literal["passed", "failed", "error"]
    severity: Severity
    observed_value: float | None


class GetCheckResultsOutput(RootModel[tuple[CheckResultOutput, ...]]):
    pass


class GetAnomaliesInput(ToolInput):
    incident_id: UUID


class AnomalyOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    incident_id: UUID
    dataset: str
    column_name: str | None
    kind: AnomalyKind
    detector: str
    severity: Severity
    status: Literal["open", "resolved"]
    score: float
    threshold: float
    first_run_id: UUID
    last_run_id: UUID
    last_seen_tick: Tick | None
    occurrences: int


class GetAnomaliesOutput(RootModel[tuple[AnomalyOutput, ...]]):
    pass
