"""Shared domain vocabulary.

These literal types are the single source of truth for enumerated values used by
the database schema, the API and the agents.
"""

from typing import Literal, get_args

__all__ = [
    "AnomalyKind",
    "IncidentStatus",
    "RemediationAction",
    "RootCauseCategory",
    "RuleType",
    "Severity",
    "literal_values",
]

Severity = Literal["low", "medium", "high", "critical"]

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


def literal_values(literal: object) -> tuple[str, ...]:
    """Return the string values of a `Literal[...]` type, in declaration order."""
    values = get_args(literal)
    if not values or not all(isinstance(value, str) for value in values):
        raise TypeError(f"expected a Literal of strings, got {literal!r}")
    return tuple(str(value) for value in values)
