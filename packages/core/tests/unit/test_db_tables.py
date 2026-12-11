"""Tests for the metadata table definitions (no database needed)."""

import re

import pytest
from sqlalchemy import CheckConstraint, Table

from datapulse_core.db import tables
from datapulse_core.db.base import Base, one_of
from datapulse_core.models import IncidentStatus, literal_values

EXPECTED_TABLES = {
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
    "domain_events",
    "incident_events",
    "incident_stream_events",
    "incidents",
    "lineage_edges",
    "lineage_graph_version",
    "lineage_nodes",
    "pipeline_runs",
    "profiles",
    "quality_rules",
    "remediation_plans",
    "rule_suggestions",
    "users",
}

ALL_TABLES = sorted(Base.metadata.tables.values(), key=lambda table: table.name)


@pytest.mark.unit
def test_metadata_defines_every_table() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES
    assert set(tables.__all__) >= {"EMBEDDING_DIM", "Incident", "DocChunk"}


@pytest.mark.unit
@pytest.mark.parametrize("table", ALL_TABLES, ids=lambda table: table.name)
def test_every_table_has_uuid_key_and_timestamps(table: Table) -> None:
    assert [column.name for column in table.primary_key.columns] == ["id"]
    assert table.c.id.type.python_type.__name__ == "UUID"
    for name in ("created_at", "updated_at"):
        column = table.c[name]
        assert not column.nullable
        assert column.server_default is not None
        assert getattr(column.type, "timezone", False) is True
    assert next(iter(table.c.keys())) == "id"
    assert list(table.c.keys())[-2:] == ["created_at", "updated_at"]


@pytest.mark.unit
@pytest.mark.parametrize("table", ALL_TABLES, ids=lambda table: table.name)
def test_constraint_names_follow_the_convention(table: Table) -> None:
    for constraint in table.constraints:
        assert constraint.name is not None
        assert re.fullmatch(r"(pk|uq|ck|fk)_[a-z0-9_]+", str(constraint.name)), constraint.name


@pytest.mark.unit
def test_incident_status_check_matches_the_domain_literal() -> None:
    checks = [
        constraint
        for constraint in Base.metadata.tables["incidents"].constraints
        if isinstance(constraint, CheckConstraint) and str(constraint.name).endswith("status")
    ]

    (check,) = checks
    for status in literal_values(IncidentStatus):
        assert f"'{status}'" in str(check.sqltext)


@pytest.mark.unit
def test_one_of_escapes_quotes() -> None:
    constraint = one_of("label", ("it's",), name="label_values")

    assert str(constraint.sqltext) == "label IN ('it''s')"
