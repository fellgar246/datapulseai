"""Shared domain vocabulary.

These literal types are the single source of truth for enumerated values used by
the database schema, the API and the agents.
"""

from datetime import UTC, datetime
from typing import Any, Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from datapulse_core.ids import new_id

__all__ = [
    "LINEAGE_NODE_ID_PATTERN",
    "AnomalyKind",
    "DomainEvent",
    "EventName",
    "IncidentStatus",
    "LineageOrigin",
    "RemediationAction",
    "RootCauseCategory",
    "RuleType",
    "Severity",
    "literal_values",
]

Severity = Literal["low", "medium", "high", "critical"]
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
