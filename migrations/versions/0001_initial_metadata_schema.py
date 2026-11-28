"""Initial metadata schema.

Creates the metadata store tables and grants each application role only the
privileges it needs:

- `datapulse_api`: read and write all metadata; `audit_log` is insert-only.
- `datapulse_agent`: read the catalog, lineage, runs, quality, incidents and the
  knowledge base; no access to users, the audit log, approvals or plans.
- `datapulse_executor`: update remediation plans, read their approvals and the
  rules to verify, and append to the audit log.
- `datapulse_pipeline`: write runs, profiles, check results and lineage, and read
  the catalog and rules it evaluates.

Revision ID: 0001
Revises:
Create Date: 2026-11-28 01:38:13.259104+00:00
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBEDDING_DIM = 384

READ = ("SELECT",)
READ_WRITE = ("SELECT", "INSERT", "UPDATE", "DELETE")
APPEND = ("SELECT", "INSERT")

ALL_TABLES = (
    "agent_runs",
    "agent_steps",
    "anomalies",
    "approvals",
    "audit_log",
    "check_results",
    "dataset_columns",
    "datasets",
    "doc_chunks",
    "documents",
    "incident_events",
    "incidents",
    "lineage_edges",
    "lineage_nodes",
    "pipeline_runs",
    "profiles",
    "quality_rules",
    "remediation_plans",
    "rule_suggestions",
    "users",
)

GRANTS: dict[str, dict[str, tuple[str, ...]]] = {
    "datapulse_api": {
        **{table: READ_WRITE for table in ALL_TABLES if table != "audit_log"},
        "audit_log": APPEND,
    },
    "datapulse_agent": dict.fromkeys(
        (
            "datasets",
            "dataset_columns",
            "lineage_nodes",
            "lineage_edges",
            "pipeline_runs",
            "profiles",
            "quality_rules",
            "check_results",
            "anomalies",
            "incidents",
            "incident_events",
            "documents",
            "doc_chunks",
        ),
        READ,
    ),
    "datapulse_executor": {
        "remediation_plans": ("SELECT", "UPDATE"),
        "approvals": READ,
        "quality_rules": READ,
        "datasets": READ,
        "audit_log": APPEND,
    },
    "datapulse_pipeline": {
        "pipeline_runs": ("SELECT", "INSERT", "UPDATE"),
        "profiles": ("SELECT", "INSERT"),
        "check_results": ("SELECT", "INSERT"),
        "lineage_nodes": READ_WRITE,
        "lineage_edges": READ_WRITE,
        "datasets": READ,
        "dataset_columns": READ,
        "quality_rules": READ,
    },
}


class Vector(sa.types.UserDefinedType[Any]):
    """pgvector column type, defined here so the migration does not depend on app code."""

    cache_ok = True

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: Any) -> str:
        return f"vector({self.dim})"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "datasets",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("node_id", sa.Text(), nullable=False),
        sa.Column("layer", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("owner", sa.Text(), nullable=True),
        sa.Column("freshness_sla_seconds", sa.Integer(), nullable=True),
        sa.Column("tags", sa.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "layer IN ('source', 'raw', 'staging', 'marts')", name=op.f("ck_datasets_layer")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_datasets")),
        sa.UniqueConstraint("node_id", name=op.f("uq_datasets_node_id")),
    )
    op.create_table(
        "incidents",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("number", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'open'"), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("candidate_root_node", sa.Text(), nullable=True),
        sa.Column("root_cause_category", sa.Text(), nullable=True),
        sa.Column("hypothesis", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "root_cause_category IN ('schema_change', 'late_data', 'duplicate_ingestion', 'upstream_bug', 'transform_logic', 'missing_partition', 'distribution_shift')",
            name=op.f("ck_incidents_root_cause_category"),
        ),
        sa.CheckConstraint(
            "severity IN ('low', 'medium', 'high', 'critical')", name=op.f("ck_incidents_severity")
        ),
        sa.CheckConstraint(
            "status IN ('open', 'triaging', 'investigating', 'proposed', 'approved', 'rejected', 'executing', 'verifying', 'resolved', 'rolled_back', 'escalated')",
            name=op.f("ck_incidents_status"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_incidents")),
        sa.UniqueConstraint("number", name=op.f("uq_incidents_number")),
    )
    op.create_index(
        op.f("ix_incidents_status_created_at"), "incidents", ["status", "created_at"], unique=False
    )
    op.create_table(
        "users",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('viewer', 'engineer', 'approver', 'admin')", name=op.f("ck_users_role")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
    )
    op.create_table(
        "agent_runs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("incident_id", sa.UUID(), nullable=True),
        sa.Column("agent", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("step_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "cost_usd",
            sa.Numeric(precision=12, scale=6),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "agent IN ('triage', 'rca', 'sql', 'remediation', 'rule_suggestion')",
            name=op.f("ck_agent_runs_agent"),
        ),
        sa.CheckConstraint(
            "outcome IN ('succeeded', 'failed', 'budget_exceeded', 'escalated', 'cancelled')",
            name=op.f("ck_agent_runs_outcome"),
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_agent_runs_incident_id_incidents"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_runs")),
    )
    op.create_index(
        op.f("ix_agent_runs_incident_id_created_at"),
        "agent_runs",
        ["incident_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("actor_user_id", sa.UUID(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("resource_type", sa.Text(), nullable=False),
        sa.Column("resource_id", sa.Text(), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["users.id"], name=op.f("fk_audit_log_actor_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_index(
        op.f("ix_audit_log_resource_type_resource_id"),
        "audit_log",
        ["resource_type", "resource_id"],
        unique=False,
    )
    op.create_table(
        "dataset_columns",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("dataset_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("data_type", sa.Text(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("is_nullable", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("is_pii", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name=op.f("fk_dataset_columns_dataset_id_datasets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dataset_columns")),
        sa.UniqueConstraint("dataset_id", "name", name=op.f("uq_dataset_columns_dataset_id_name")),
    )
    op.create_table(
        "documents",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source_path", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("doc_type", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("dataset_node_id", sa.Text(), nullable=True),
        sa.Column("incident_id", sa.UUID(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "doc_type IN ('runbook', 'contract', 'dbt_doc', 'postmortem')",
            name=op.f("ck_documents_doc_type"),
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_documents_incident_id_incidents"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint("source_path", name=op.f("uq_documents_source_path")),
    )
    op.create_table(
        "incident_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("incident_id", sa.UUID(), nullable=False),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("from_status", sa.Text(), nullable=True),
        sa.Column("to_status", sa.Text(), nullable=True),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "actor_type IN ('system', 'agent', 'human')", name=op.f("ck_incident_events_actor_type")
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_incident_events_incident_id_incidents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_incident_events")),
    )
    op.create_index(
        op.f("ix_incident_events_incident_id_created_at"),
        "incident_events",
        ["incident_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "lineage_nodes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("node_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("layer", sa.Text(), nullable=False),
        sa.Column("parent_id", sa.UUID(), nullable=True),
        sa.Column("dataset_id", sa.UUID(), nullable=True),
        sa.Column(
            "attributes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('source', 'table', 'column')", name=op.f("ck_lineage_nodes_kind")
        ),
        sa.CheckConstraint(
            "layer IN ('source', 'raw', 'staging', 'marts')", name=op.f("ck_lineage_nodes_layer")
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name=op.f("fk_lineage_nodes_dataset_id_datasets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["lineage_nodes.id"],
            name=op.f("fk_lineage_nodes_parent_id_lineage_nodes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lineage_nodes")),
        sa.UniqueConstraint("node_id", name=op.f("uq_lineage_nodes_node_id")),
    )
    op.create_table(
        "pipeline_runs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("dataset_id", sa.UUID(), nullable=False),
        sa.Column("asset_key", sa.Text(), nullable=False),
        sa.Column("external_run_id", sa.Text(), nullable=False),
        sa.Column("tick", sa.Integer(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("row_count", sa.BigInteger(), nullable=True),
        sa.Column("schema_hash", sa.Text(), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('started', 'succeeded', 'failed')", name=op.f("ck_pipeline_runs_status")
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"], ["datasets.id"], name=op.f("fk_pipeline_runs_dataset_id_datasets")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_runs")),
        sa.UniqueConstraint(
            "external_run_id", "asset_key", name=op.f("uq_pipeline_runs_external_run_id_asset_key")
        ),
    )
    op.create_index(
        op.f("ix_pipeline_runs_dataset_id_started_at"),
        "pipeline_runs",
        ["dataset_id", "started_at"],
        unique=False,
    )
    op.create_table(
        "quality_rules",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("rule_key", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("dataset_id", sa.UUID(), nullable=False),
        sa.Column("rule_type", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("definition", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("compiled_sql", sa.Text(), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "origin IN ('yaml', 'dbt', 'suggested')", name=op.f("ck_quality_rules_origin")
        ),
        sa.CheckConstraint(
            "rule_type IN ('not_null', 'unique', 'accepted_values', 'range', 'regex', 'row_count', 'freshness', 'referential', 'reconciliation', 'custom_sql', 'contract')",
            name=op.f("ck_quality_rules_rule_type"),
        ),
        sa.CheckConstraint(
            "severity IN ('low', 'medium', 'high', 'critical')",
            name=op.f("ck_quality_rules_severity"),
        ),
        sa.CheckConstraint("version > 0", name=op.f("ck_quality_rules_positive_version")),
        sa.ForeignKeyConstraint(
            ["dataset_id"], ["datasets.id"], name=op.f("fk_quality_rules_dataset_id_datasets")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_quality_rules")),
        sa.UniqueConstraint("rule_key", "version", name=op.f("uq_quality_rules_rule_key_version")),
    )
    op.create_table(
        "agent_steps",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("agent_run_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("step_type", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("input", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("output", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("input_tokens", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "cost_usd",
            sa.Numeric(precision=12, scale=6),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("latency_ms", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("is_verified", sa.Boolean(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "step_type IN ('reason', 'tool', 'hypothesis', 'error')",
            name=op.f("ck_agent_steps_step_type"),
        ),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent_runs.id"],
            name=op.f("fk_agent_steps_agent_run_id_agent_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_steps")),
        sa.UniqueConstraint(
            "agent_run_id", "position", name=op.f("uq_agent_steps_agent_run_id_position")
        ),
    )
    op.create_table(
        "anomalies",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("dataset_id", sa.UUID(), nullable=False),
        sa.Column("column_name", sa.Text(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("detector", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'open'"), nullable=False),
        sa.Column("score", sa.Double(), nullable=False),
        sa.Column("threshold", sa.Double(), nullable=False),
        sa.Column("reference_window", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("first_run_id", sa.UUID(), nullable=False),
        sa.Column("last_run_id", sa.UUID(), nullable=False),
        sa.Column("occurrences", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("incident_id", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('schema_change', 'volume', 'null_rate', 'distinct_count', 'distribution', 'segment_volume', 'freshness')",
            name=op.f("ck_anomalies_kind"),
        ),
        sa.CheckConstraint(
            "severity IN ('low', 'medium', 'high', 'critical')", name=op.f("ck_anomalies_severity")
        ),
        sa.CheckConstraint("status IN ('open', 'resolved')", name=op.f("ck_anomalies_status")),
        sa.ForeignKeyConstraint(
            ["dataset_id"], ["datasets.id"], name=op.f("fk_anomalies_dataset_id_datasets")
        ),
        sa.ForeignKeyConstraint(
            ["first_run_id"],
            ["pipeline_runs.id"],
            name=op.f("fk_anomalies_first_run_id_pipeline_runs"),
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_anomalies_incident_id_incidents"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["last_run_id"],
            ["pipeline_runs.id"],
            name=op.f("fk_anomalies_last_run_id_pipeline_runs"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anomalies")),
    )
    op.create_index(
        op.f("ix_anomalies_dataset_id_column_name_kind_status"),
        "anomalies",
        ["dataset_id", "column_name", "kind", "status"],
        unique=False,
    )
    op.create_table(
        "check_results",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("rule_id", sa.UUID(), nullable=False),
        sa.Column("pipeline_run_id", sa.UUID(), nullable=False),
        sa.Column("dataset_id", sa.UUID(), nullable=False),
        sa.Column("incident_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("observed_value", sa.Double(), nullable=True),
        sa.Column("threshold", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "failing_rows",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "severity IN ('low', 'medium', 'high', 'critical')",
            name=op.f("ck_check_results_severity"),
        ),
        sa.CheckConstraint(
            "status IN ('passed', 'failed', 'error')", name=op.f("ck_check_results_status")
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"], ["datasets.id"], name=op.f("fk_check_results_dataset_id_datasets")
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_check_results_incident_id_incidents"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["pipeline_runs.id"],
            name=op.f("fk_check_results_pipeline_run_id_pipeline_runs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"], ["quality_rules.id"], name=op.f("fk_check_results_rule_id_quality_rules")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_check_results")),
    )
    op.create_index(
        op.f("ix_check_results_dataset_id_created_at"),
        "check_results",
        ["dataset_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_check_results_rule_id_created_at"),
        "check_results",
        ["rule_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "doc_chunks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column(
            "heading_path", sa.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(EMBEDDING_DIM), nullable=True),
        sa.Column(
            "search_vector",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('english', content)", persisted=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_doc_chunks_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_doc_chunks")),
        sa.UniqueConstraint(
            "document_id", "position", name=op.f("uq_doc_chunks_document_id_position")
        ),
    )
    op.create_index(
        op.f("ix_doc_chunks_embedding"),
        "doc_chunks",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        op.f("ix_doc_chunks_search_vector"),
        "doc_chunks",
        ["search_vector"],
        unique=False,
        postgresql_using="gin",
    )
    op.create_table(
        "lineage_edges",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("upstream_id", sa.UUID(), nullable=False),
        sa.Column("downstream_id", sa.UUID(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "origin IN ('dbt', 'openlineage', 'sqlglot')", name=op.f("ck_lineage_edges_origin")
        ),
        sa.CheckConstraint(
            "upstream_id <> downstream_id", name=op.f("ck_lineage_edges_no_self_loop")
        ),
        sa.ForeignKeyConstraint(
            ["downstream_id"],
            ["lineage_nodes.id"],
            name=op.f("fk_lineage_edges_downstream_id_lineage_nodes"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["upstream_id"],
            ["lineage_nodes.id"],
            name=op.f("fk_lineage_edges_upstream_id_lineage_nodes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lineage_edges")),
        sa.UniqueConstraint(
            "upstream_id",
            "downstream_id",
            "origin",
            name=op.f("uq_lineage_edges_upstream_id_downstream_id_origin"),
        ),
    )
    op.create_index(
        op.f("ix_lineage_edges_downstream_id"), "lineage_edges", ["downstream_id"], unique=False
    )
    op.create_table(
        "profiles",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("pipeline_run_id", sa.UUID(), nullable=False),
        sa.Column("dataset_id", sa.UUID(), nullable=False),
        sa.Column("column_name", sa.Text(), nullable=True),
        sa.Column("segment", sa.Text(), nullable=True),
        sa.Column("metric", sa.Text(), nullable=False),
        sa.Column("value", sa.Double(), nullable=True),
        sa.Column("measured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"], ["datasets.id"], name=op.f("fk_profiles_dataset_id_datasets")
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["pipeline_runs.id"],
            name=op.f("fk_profiles_pipeline_run_id_pipeline_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_profiles")),
    )
    op.create_index(
        op.f("ix_profiles_dataset_id_column_name_metric_measured_at"),
        "profiles",
        ["dataset_id", "column_name", "metric", "measured_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_profiles_pipeline_run_id"), "profiles", ["pipeline_run_id"], unique=False
    )
    op.create_table(
        "remediation_plans",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("number", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("incident_id", sa.UUID(), nullable=False),
        sa.Column("agent_run_id", sa.UUID(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("target_nodes", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("statements", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("rollback", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("risk", sa.Text(), nullable=False),
        sa.Column("requires_approvers", sa.Integer(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("dry_run", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("status", sa.Text(), server_default=sa.text("'proposed'"), nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action IN ('sql_patch', 'backfill', 'rerun', 'revert_commit', 'add_rule', 'quarantine', 'notify_owner')",
            name=op.f("ck_remediation_plans_action"),
        ),
        sa.CheckConstraint(
            "risk IN ('low', 'medium', 'high')", name=op.f("ck_remediation_plans_risk")
        ),
        sa.CheckConstraint(
            "status IN ('proposed', 'approved', 'rejected', 'executing', 'executed', 'rolled_back', 'failed')",
            name=op.f("ck_remediation_plans_status"),
        ),
        sa.CheckConstraint(
            "requires_approvers BETWEEN 1 AND 2",
            name=op.f("ck_remediation_plans_requires_approvers_range"),
        ),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent_runs.id"],
            name=op.f("fk_remediation_plans_agent_run_id_agent_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_remediation_plans_incident_id_incidents"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_remediation_plans")),
        sa.UniqueConstraint("number", name=op.f("uq_remediation_plans_number")),
    )
    op.create_index(
        op.f("ix_remediation_plans_incident_id"), "remediation_plans", ["incident_id"], unique=False
    )
    op.create_table(
        "rule_suggestions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("dataset_id", sa.UUID(), nullable=False),
        sa.Column("rule_type", sa.Text(), nullable=False),
        sa.Column("definition", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("agent_run_id", sa.UUID(), nullable=True),
        sa.Column("decided_by", sa.UUID(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("quality_rule_id", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "rule_type IN ('not_null', 'unique', 'accepted_values', 'range', 'regex', 'row_count', 'freshness', 'referential', 'reconciliation', 'custom_sql', 'contract')",
            name=op.f("ck_rule_suggestions_rule_type"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'dismissed')",
            name=op.f("ck_rule_suggestions_status"),
        ),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent_runs.id"],
            name=op.f("fk_rule_suggestions_agent_run_id_agent_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name=op.f("fk_rule_suggestions_dataset_id_datasets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"], ["users.id"], name=op.f("fk_rule_suggestions_decided_by_users")
        ),
        sa.ForeignKeyConstraint(
            ["quality_rule_id"],
            ["quality_rules.id"],
            name=op.f("fk_rule_suggestions_quality_rule_id_quality_rules"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rule_suggestions")),
    )
    op.create_table(
        "approvals",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("plan_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "decision <> 'request_changes' OR length(coalesce(comment, '')) > 0",
            name=op.f("ck_approvals_comment_required_for_changes"),
        ),
        sa.CheckConstraint(
            "decision IN ('approve', 'request_changes')", name=op.f("ck_approvals_decision")
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["remediation_plans.id"],
            name=op.f("fk_approvals_plan_id_remediation_plans"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_approvals_user_id_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approvals")),
        sa.UniqueConstraint("plan_id", "user_id", name=op.f("uq_approvals_plan_id_user_id")),
    )

    _grant_privileges()


def downgrade() -> None:
    op.drop_table("approvals")
    op.drop_table("rule_suggestions")
    op.drop_index(op.f("ix_remediation_plans_incident_id"), table_name="remediation_plans")
    op.drop_table("remediation_plans")
    op.drop_index(op.f("ix_profiles_pipeline_run_id"), table_name="profiles")
    op.drop_index(
        op.f("ix_profiles_dataset_id_column_name_metric_measured_at"), table_name="profiles"
    )
    op.drop_table("profiles")
    op.drop_index(op.f("ix_lineage_edges_downstream_id"), table_name="lineage_edges")
    op.drop_table("lineage_edges")
    op.drop_index(
        op.f("ix_doc_chunks_search_vector"), table_name="doc_chunks", postgresql_using="gin"
    )
    op.drop_index(
        op.f("ix_doc_chunks_embedding"),
        table_name="doc_chunks",
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.drop_table("doc_chunks")
    op.drop_index(op.f("ix_check_results_rule_id_created_at"), table_name="check_results")
    op.drop_index(op.f("ix_check_results_dataset_id_created_at"), table_name="check_results")
    op.drop_table("check_results")
    op.drop_index(op.f("ix_anomalies_dataset_id_column_name_kind_status"), table_name="anomalies")
    op.drop_table("anomalies")
    op.drop_table("agent_steps")
    op.drop_table("quality_rules")
    op.drop_index(op.f("ix_pipeline_runs_dataset_id_started_at"), table_name="pipeline_runs")
    op.drop_table("pipeline_runs")
    op.drop_table("lineage_nodes")
    op.drop_index(op.f("ix_incident_events_incident_id_created_at"), table_name="incident_events")
    op.drop_table("incident_events")
    op.drop_table("documents")
    op.drop_table("dataset_columns")
    op.drop_index(op.f("ix_audit_log_resource_type_resource_id"), table_name="audit_log")
    op.drop_table("audit_log")
    op.drop_index(op.f("ix_agent_runs_incident_id_created_at"), table_name="agent_runs")
    op.drop_table("agent_runs")
    op.drop_table("users")
    op.drop_index(op.f("ix_incidents_status_created_at"), table_name="incidents")
    op.drop_table("incidents")
    op.drop_table("datasets")


def _grant_privileges() -> None:
    for role, tables in GRANTS.items():
        for table, privileges in tables.items():
            op.execute(f"GRANT {', '.join(privileges)} ON TABLE {table} TO {role}")
