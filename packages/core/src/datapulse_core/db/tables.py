"""Tables of the metadata store.

The schema is managed with Alembic; this module is the ORM view of it and the
reference that migrations are compared against. Every table has a UUID v7 `id`
and UTC `created_at` / `updated_at` columns. Enumerated values are text columns
guarded by CHECK constraints built from the literals in `datapulse_core.models`.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    Computed,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from datapulse_core.db.base import Base, TimestampedMixin, UUIDPrimaryKeyMixin, one_of
from datapulse_core.db.types import Vector
from datapulse_core.models import (
    LINEAGE_NODE_ID_PATTERN,
    AnomalyKind,
    EventName,
    IncidentStatus,
    LineageOrigin,
    RemediationAction,
    RootCauseCategory,
    RuleType,
    Severity,
    literal_values,
)

__all__ = [
    "EMBEDDING_DIM",
    "AgentRun",
    "AgentStep",
    "Anomaly",
    "Approval",
    "AuditLogEntry",
    "CheckResult",
    "Dataset",
    "DatasetColumn",
    "DocChunk",
    "Document",
    "DomainEventRecord",
    "Incident",
    "IncidentEvent",
    "IncidentStreamEvent",
    "LineageEdge",
    "LineageGraphVersion",
    "LineageNode",
    "PipelineRun",
    "Profile",
    "QualityRule",
    "RemediationPlan",
    "RuleSuggestion",
    "User",
]

EMBEDDING_DIM = 384
"""Embedding size stored in `doc_chunks.embedding` (all-MiniLM-L6-v2 and compatible models)."""

SEVERITIES = literal_values(Severity)
LAYERS = ("source", "raw", "staging", "marts")
RISKS = ("low", "medium", "high")


def _fk(target: str, *, ondelete: str | None = None) -> ForeignKey:
    return ForeignKey(target, ondelete=ondelete)


# --- Users and audit ------------------------------------------------------------


class User(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A console user. `role` drives authorization in the API."""

    __tablename__ = "users"
    __table_args__ = (one_of("role", ("viewer", "engineer", "approver", "admin")),)

    email: Mapped[str] = mapped_column(Text, unique=True)
    display_name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    password_hash: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))


class AuditLogEntry(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """Append-only record of a sensitive action: who did what, to what, and why."""

    __tablename__ = "audit_log"
    __table_args__ = (Index(None, "resource_type", "resource_id"),)

    actor: Mapped[str] = mapped_column(Text)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(_fk("users.id"))
    action: Mapped[str] = mapped_column(Text)
    resource_type: Mapped[str] = mapped_column(Text)
    resource_id: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


# --- Catalog and lineage -----------------------------------------------------------


class Dataset(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A monitored table, identified by its lineage `node_id` (for example `staging.stg_orders`)."""

    __tablename__ = "datasets"
    __table_args__ = (one_of("layer", LAYERS),)

    node_id: Mapped[str] = mapped_column(Text, unique=True)
    layer: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    owner: Mapped[str | None] = mapped_column(Text)
    freshness_sla_seconds: Mapped[int | None]
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    """Per-dataset monitoring settings, such as segment dimensions and warm-up runs."""


class DatasetColumn(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A column of a dataset as last observed."""

    __tablename__ = "dataset_columns"
    __table_args__ = (UniqueConstraint("dataset_id", "name"),)

    dataset_id: Mapped[uuid.UUID] = mapped_column(_fk("datasets.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(Text)
    data_type: Mapped[str] = mapped_column(Text)
    ordinal: Mapped[int]
    is_nullable: Mapped[bool] = mapped_column(server_default=text("true"))
    is_pii: Mapped[bool] = mapped_column(server_default=text("false"))
    description: Mapped[str | None] = mapped_column(Text)


class LineageNode(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A node of the lineage graph: a source, a table or a column."""

    __tablename__ = "lineage_nodes"
    __table_args__ = (
        one_of("kind", ("source", "table", "column")),
        one_of("layer", LAYERS),
        CheckConstraint(
            f"node_id ~ '{LINEAGE_NODE_ID_PATTERN}' AND layer = split_part(node_id, '.', 1) "
            "AND kind = CASE WHEN split_part(node_id, '.', 3) <> '' THEN 'column' "
            "WHEN layer = 'source' THEN 'source' ELSE 'table' END",
            name="node_identity",
        ),
    )

    node_id: Mapped[str] = mapped_column(Text, unique=True)
    kind: Mapped[str] = mapped_column(Text)
    layer: Mapped[str] = mapped_column(Text)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(_fk("lineage_nodes.id", ondelete="CASCADE"))
    """For column nodes, the table node they belong to."""
    dataset_id: Mapped[uuid.UUID | None] = mapped_column(_fk("datasets.id", ondelete="SET NULL"))
    attributes: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class LineageEdge(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A directed dependency between two lineage nodes, tagged with where it was learned."""

    __tablename__ = "lineage_edges"
    __table_args__ = (
        UniqueConstraint("upstream_id", "downstream_id", "origin"),
        one_of("origin", literal_values(LineageOrigin)),
        CheckConstraint("upstream_id <> downstream_id", name="no_self_loop"),
        Index(None, "downstream_id"),
    )

    upstream_id: Mapped[uuid.UUID] = mapped_column(_fk("lineage_nodes.id", ondelete="CASCADE"))
    downstream_id: Mapped[uuid.UUID] = mapped_column(_fk("lineage_nodes.id", ondelete="CASCADE"))
    origin: Mapped[str] = mapped_column(Text)


class LineageGraphVersion(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """The singleton counter advanced transactionally when lineage changes."""

    __tablename__ = "lineage_graph_version"
    __table_args__ = (
        CheckConstraint("id = '019af000-0000-7000-8000-000000000001'::uuid", name="singleton"),
    )

    version: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))


# --- Pipeline runs, profiles and quality -------------------------------------------


class PipelineRun(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """One materialization of a pipeline asset."""

    __tablename__ = "pipeline_runs"
    __table_args__ = (
        one_of("status", ("started", "succeeded", "failed")),
        UniqueConstraint("external_run_id", "asset_key"),
        Index(None, "dataset_id", "started_at"),
        Index(
            "ix_pipeline_runs_pending_completion", "id", postgresql_where=text("completion_pending")
        ),
    )

    dataset_id: Mapped[uuid.UUID] = mapped_column(_fk("datasets.id"))
    asset_key: Mapped[str] = mapped_column(Text)
    external_run_id: Mapped[str] = mapped_column(Text)
    """Run ID assigned by the orchestrator."""
    tick: Mapped[int | None]
    """Simulator tick that produced the data, when it comes from the simulator."""
    status: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    duration_ms: Mapped[float | None]
    row_count: Mapped[int | None] = mapped_column(BigInteger)
    schema_hash: Mapped[str | None] = mapped_column(Text)
    completion_pending: Mapped[bool] = mapped_column(server_default=text("false"))
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class Profile(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """One metric value measured on a run: table-level, column-level or per segment."""

    __tablename__ = "profiles"
    __table_args__ = (
        Index(None, "dataset_id", "column_name", "metric", "measured_at"),
        Index(None, "pipeline_run_id"),
    )

    pipeline_run_id: Mapped[uuid.UUID] = mapped_column(_fk("pipeline_runs.id", ondelete="CASCADE"))
    dataset_id: Mapped[uuid.UUID] = mapped_column(_fk("datasets.id"))
    column_name: Mapped[str | None] = mapped_column(Text)
    """`NULL` for table-level metrics such as row count or freshness lag."""
    segment: Mapped[str | None] = mapped_column(Text)
    """Segment the metric is restricted to, for example `country=MX`; `NULL` for the whole table."""
    metric: Mapped[str] = mapped_column(Text)
    value: Mapped[float | None]
    measured_at: Mapped[datetime]


class QualityRule(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A versioned data quality rule; a new version is stored whenever its definition changes."""

    __tablename__ = "quality_rules"
    __table_args__ = (
        UniqueConstraint("rule_key", "version"),
        one_of("rule_type", literal_values(RuleType)),
        one_of("severity", SEVERITIES),
        one_of("origin", ("yaml", "dbt", "suggested", "contract")),
        CheckConstraint("version > 0", name="positive_version"),
    )

    rule_key: Mapped[str] = mapped_column(Text)
    """Stable rule identifier from its definition, for example `orders_pk_unique`."""
    version: Mapped[int] = mapped_column(server_default=text("1"))
    dataset_id: Mapped[uuid.UUID] = mapped_column(_fk("datasets.id"))
    rule_type: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(Text)
    definition: Mapped[dict[str, Any]]
    compiled_sql: Mapped[str | None] = mapped_column(Text)
    is_enabled: Mapped[bool] = mapped_column(server_default=text("true"))


class CheckResult(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """The outcome of evaluating one rule on one pipeline run."""

    __tablename__ = "check_results"
    __table_args__ = (
        one_of("status", ("passed", "failed", "error")),
        one_of("severity", SEVERITIES),
        Index(None, "dataset_id", "created_at"),
        Index(None, "rule_id", "created_at"),
    )

    rule_id: Mapped[uuid.UUID] = mapped_column(_fk("quality_rules.id"))
    pipeline_run_id: Mapped[uuid.UUID] = mapped_column(_fk("pipeline_runs.id", ondelete="CASCADE"))
    dataset_id: Mapped[uuid.UUID] = mapped_column(_fk("datasets.id"))
    incident_id: Mapped[uuid.UUID | None] = mapped_column(_fk("incidents.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(Text)
    observed_value: Mapped[float | None]
    threshold: Mapped[dict[str, Any] | None]
    failing_rows: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"))
    """Sample of rows that fail the rule (at most 20)."""
    message: Mapped[str | None] = mapped_column(Text)


# --- Anomalies and incidents -------------------------------------------------------


class Anomaly(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A statistical or structural deviation detected on profiles.

    The same anomaly (dataset, column, kind) that persists across runs is updated
    in place: `last_run_id` and `occurrences` move forward.
    """

    __tablename__ = "anomalies"
    __table_args__ = (
        one_of("kind", literal_values(AnomalyKind)),
        one_of("severity", SEVERITIES),
        one_of("status", ("open", "resolved")),
        Index(None, "dataset_id", "column_name", "kind", "status"),
        Index(None, "dataset_id", "last_run_id"),
    )

    dataset_id: Mapped[uuid.UUID] = mapped_column(_fk("datasets.id"))
    column_name: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    detector: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'open'"))
    score: Mapped[float]
    threshold: Mapped[float]
    reference_window: Mapped[dict[str, Any]]
    explanation: Mapped[str] = mapped_column(Text)
    first_run_id: Mapped[uuid.UUID] = mapped_column(_fk("pipeline_runs.id"))
    last_run_id: Mapped[uuid.UUID] = mapped_column(_fk("pipeline_runs.id"))
    last_seen_tick: Mapped[int | None]
    occurrences: Mapped[int] = mapped_column(server_default=text("1"))
    incident_id: Mapped[uuid.UUID | None] = mapped_column(_fk("incidents.id", ondelete="SET NULL"))


class Incident(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A group of anomalies and failed checks attributed to one cause."""

    __tablename__ = "incidents"
    __table_args__ = (
        one_of("status", literal_values(IncidentStatus)),
        one_of("severity", SEVERITIES),
        one_of("root_cause_category", literal_values(RootCauseCategory)),
        Index(None, "status", "created_at"),
    )

    number: Mapped[int] = mapped_column(Identity(), unique=True)
    """Human-friendly sequence shown as `INC-<number>`."""
    title: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'open'"))
    severity: Mapped[str] = mapped_column(Text)
    candidate_root_node: Mapped[str | None] = mapped_column(Text)
    """`node_id` of the most likely root, from lineage grouping or the RCA agent."""
    root_cause_category: Mapped[str | None] = mapped_column(Text)
    hypothesis: Mapped[dict[str, Any] | None]
    """Latest accepted root cause hypothesis."""
    detected_at: Mapped[datetime]
    resolved_at: Mapped[datetime | None]


class IncidentEvent(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """One entry of an incident's timeline; every change to an incident adds one."""

    __tablename__ = "incident_events"
    __table_args__ = (
        one_of("actor_type", ("system", "agent", "human")),
        Index(None, "incident_id", "created_at"),
    )

    incident_id: Mapped[uuid.UUID] = mapped_column(_fk("incidents.id", ondelete="CASCADE"))
    actor_type: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(Text)
    event_type: Mapped[str] = mapped_column(Text)
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class IncidentStreamEvent(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """Durable, per-incident ordered stream log of committed SSE events."""

    __tablename__ = "incident_stream_events"
    __table_args__ = (
        UniqueConstraint("incident_id", "seq"),
        UniqueConstraint("source", "source_id"),
        one_of("source", ("incident_event", "agent_step")),
        one_of(
            "event_type",
            (
                "incident.status_changed",
                "agent.step",
                "agent.hypothesis",
                "plan.proposed",
                "plan.executed",
            ),
        ),
        CheckConstraint("seq > 0", name="positive_seq"),
    )

    incident_id: Mapped[uuid.UUID] = mapped_column(_fk("incidents.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(Text)
    source_id: Mapped[uuid.UUID]
    event_type: Mapped[str] = mapped_column(Text)
    ts: Mapped[datetime]
    payload: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class DomainEventRecord(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """An event awaiting dispatch to the configured notifiers."""

    __tablename__ = "domain_events"
    __table_args__ = (
        one_of("name", literal_values(EventName)),
        UniqueConstraint("dedupe_key"),
        Index(None, "occurred_at", "id", postgresql_where=text("dispatched_at IS NULL")),
    )

    name: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]]
    occurred_at: Mapped[datetime]
    dispatched_at: Mapped[datetime | None]
    dedupe_key: Mapped[str | None] = mapped_column(Text)


# --- Agents ------------------------------------------------------------------------


class AgentRun(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """One execution of an agent, with its totals and final result."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        one_of("agent", ("triage", "rca", "sql", "remediation", "rule_suggestion")),
        one_of("outcome", ("succeeded", "failed", "budget_exceeded", "escalated", "cancelled")),
        Index(None, "incident_id", "created_at"),
    )

    incident_id: Mapped[uuid.UUID | None] = mapped_column(_fk("incidents.id", ondelete="SET NULL"))
    agent: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str | None] = mapped_column(Text)
    """`NULL` while the run is in progress."""
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    step_count: Mapped[int] = mapped_column(server_default=text("0"))
    input_tokens: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(), server_default=text("0"))
    result: Mapped[dict[str, Any] | None]
    error: Mapped[str | None] = mapped_column(Text)


class AgentStep(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """One step of an agent run: a reasoning step, a tool call or a final answer."""

    __tablename__ = "agent_steps"
    __table_args__ = (
        UniqueConstraint("agent_run_id", "position"),
        one_of("step_type", ("reason", "tool", "hypothesis", "error")),
    )

    agent_run_id: Mapped[uuid.UUID] = mapped_column(_fk("agent_runs.id", ondelete="CASCADE"))
    position: Mapped[int]
    step_type: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text)
    """Tool name for tool calls."""
    input: Mapped[dict[str, Any] | None]
    output: Mapped[dict[str, Any] | None]
    input_tokens: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(), server_default=text("0"))
    latency_ms: Mapped[int] = mapped_column(server_default=text("0"))
    is_verified: Mapped[bool | None]
    """For evidence queries: whether re-running the query reproduced the result."""


# --- Remediation -------------------------------------------------------------------


class RemediationPlan(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A typed fix proposed by the remediation agent; only the executor applies it."""

    __tablename__ = "remediation_plans"
    __table_args__ = (
        one_of("action", literal_values(RemediationAction)),
        one_of("risk", RISKS),
        one_of(
            "status",
            (
                "proposed",
                "approved",
                "rejected",
                "executing",
                "executed",
                "rolled_back",
                "failed",
            ),
        ),
        CheckConstraint("requires_approvers BETWEEN 1 AND 2", name="requires_approvers_range"),
        Index(None, "incident_id"),
    )

    number: Mapped[int] = mapped_column(Identity(), unique=True)
    """Human-friendly sequence shown as `PLAN-<number>`."""
    incident_id: Mapped[uuid.UUID] = mapped_column(_fk("incidents.id"))
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        _fk("agent_runs.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(Text)
    target_nodes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    statements: Mapped[list[str]] = mapped_column(ARRAY(Text))
    rollback: Mapped[list[str]] = mapped_column(ARRAY(Text))
    risk: Mapped[str] = mapped_column(Text)
    requires_approvers: Mapped[int]
    rationale: Mapped[str] = mapped_column(Text)
    dry_run: Mapped[dict[str, Any] | None]
    status: Mapped[str] = mapped_column(Text, server_default=text("'proposed'"))
    executed_at: Mapped[datetime | None]


class Approval(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A reviewer's decision on a remediation plan; each user decides at most once per plan."""

    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("plan_id", "user_id"),
        one_of("decision", ("approve", "request_changes")),
        CheckConstraint(
            "decision <> 'request_changes' OR length(coalesce(comment, '')) > 0",
            name="comment_required_for_changes",
        ),
    )

    plan_id: Mapped[uuid.UUID] = mapped_column(_fk("remediation_plans.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(_fk("users.id"))
    decision: Mapped[str] = mapped_column(Text)
    comment: Mapped[str | None] = mapped_column(Text)


# --- Knowledge base ----------------------------------------------------------------


class Document(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A source document of the knowledge base (runbook, contract, dbt docs, postmortem)."""

    __tablename__ = "documents"
    __table_args__ = (one_of("doc_type", ("runbook", "contract", "dbt_doc", "postmortem")),)

    source_path: Mapped[str] = mapped_column(Text, unique=True)
    title: Mapped[str] = mapped_column(Text)
    doc_type: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(Text)
    dataset_node_id: Mapped[str | None] = mapped_column(Text)
    incident_id: Mapped[uuid.UUID | None] = mapped_column(_fk("incidents.id", ondelete="SET NULL"))
    """For postmortems, the incident they describe."""
    published_at: Mapped[datetime | None]
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class DocChunk(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A section of a document with its embedding and full-text search vector."""

    __tablename__ = "doc_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "position"),
        Index(None, "search_vector", postgresql_using="gin"),
        Index(
            None,
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(_fk("documents.id", ondelete="CASCADE"))
    position: Mapped[int]
    heading_path: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    search_vector: Mapped[str | None] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', content)", persisted=True)
    )


class RuleSuggestion(UUIDPrimaryKeyMixin, TimestampedMixin, Base):
    """A rule proposed from profiles by an LLM; it never takes effect without human approval."""

    __tablename__ = "rule_suggestions"
    __table_args__ = (
        one_of("rule_type", literal_values(RuleType)),
        one_of("status", ("pending", "accepted", "dismissed")),
    )

    dataset_id: Mapped[uuid.UUID] = mapped_column(_fk("datasets.id", ondelete="CASCADE"))
    rule_type: Mapped[str] = mapped_column(Text)
    definition: Mapped[dict[str, Any]]
    rationale: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        _fk("agent_runs.id", ondelete="SET NULL")
    )
    decided_by: Mapped[uuid.UUID | None] = mapped_column(_fk("users.id"))
    decided_at: Mapped[datetime | None]
    quality_rule_id: Mapped[uuid.UUID | None] = mapped_column(_fk("quality_rules.id"))
    """The rule created when the suggestion was accepted."""
