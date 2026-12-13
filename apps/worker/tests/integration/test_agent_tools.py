"""Exercise tool contracts against restricted DuckDB and the PostgreSQL agent role."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from datapulse_agents.tools.changes import GetRecentChangesInput
from datapulse_agents.tools.models import (
    GetAnomaliesInput,
    GetCheckResultsInput,
    GetLineageInput,
    GetProfileHistoryInput,
    RunSqlInput,
)
from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    DatasetColumn,
    Incident,
    PipelineRun,
    Profile,
    QualityRule,
)
from datapulse_core.errors import InvalidInputError, NotFoundError
from datapulse_core.interfaces import ToolCall
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_lineage.graph import Edge, Node
from datapulse_lineage.repository import LineageRepository
from datapulse_worker.tools import agent_tools

pytestmark = pytest.mark.integration

RAW = "raw.tool_customers"
STAGING = "staging.tool_contacts"
FIXTURE_VALUE = "sensitive synthetic value"


def _seed(migrated: Database) -> UUID:
    engine = migrated.admin_engine()
    try:
        with Session(engine) as session, session.begin():
            raw = Dataset(node_id=RAW, name="tool_customers", layer="raw")
            staging = Dataset(node_id=STAGING, name="tool_contacts", layer="staging")
            now = datetime(2026, 1, 5, tzinfo=UTC)
            incident = Incident(title="Tools fixture", severity="medium", detected_at=now)
            session.add_all([raw, staging, incident])
            session.flush()
            session.add(
                DatasetColumn(
                    dataset_id=raw.id, name="email", data_type="VARCHAR", ordinal=2, is_pii=True
                )
            )
            lineage = LineageRepository(session)
            lineage.upsert_node(Node(RAW, dataset_id=raw.id))
            lineage.upsert_node(Node(STAGING, dataset_id=staging.id))
            lineage.upsert_node(Node(f"{RAW}.email", dataset_id=raw.id))
            lineage.upsert_node(Node(f"{STAGING}.contact_alias", dataset_id=staging.id))
            lineage.add_edge(Edge(RAW, STAGING, "dbt"))
            lineage.add_edge(Edge(f"{RAW}.email", f"{STAGING}.contact_alias", "sqlglot"))

            rule = QualityRule(
                dataset_id=raw.id,
                rule_key="tool_customer_id",
                rule_type="not_null",
                severity="medium",
                origin="yaml",
                definition={},
            )
            session.add(rule)
            session.flush()
            for index, tick in enumerate((27, 30, 31, 31, 32, 42)):
                measured = now + timedelta(hours=index)
                status = "failed" if tick == 42 else "succeeded"
                run = PipelineRun(
                    dataset_id=raw.id,
                    asset_key=RAW,
                    external_run_id=f"tools-{index}",
                    tick=tick,
                    status=status,
                    started_at=measured,
                    finished_at=measured,
                )
                session.add(run)
                session.flush()
                session.add_all(
                    [
                        Profile(
                            dataset_id=raw.id,
                            pipeline_run_id=run.id,
                            measured_at=measured,
                            metric="row_count",
                            value=index,
                        ),
                        Profile(
                            dataset_id=raw.id,
                            pipeline_run_id=run.id,
                            measured_at=measured,
                            metric="min",
                            column_name="email",
                            value=index,
                        ),
                    ]
                )
                if tick in (30, 32):
                    session.add(
                        CheckResult(
                            dataset_id=raw.id,
                            pipeline_run_id=run.id,
                            rule_id=rule.id,
                            incident_id=incident.id,
                            status="failed",
                            severity="medium",
                            observed_value=1,
                            failing_rows=[{"email": FIXTURE_VALUE}],
                            message=FIXTURE_VALUE,
                        )
                    )
                if tick == 32:
                    session.add(
                        Anomaly(
                            dataset_id=raw.id,
                            incident_id=incident.id,
                            first_run_id=run.id,
                            last_run_id=run.id,
                            last_seen_tick=tick,
                            column_name="email",
                            kind="null_rate",
                            detector="robust_z",
                            severity="medium",
                            score=3,
                            threshold=2,
                            reference_window={"snapshot": FIXTURE_VALUE},
                            explanation=FIXTURE_VALUE,
                        )
                    )
            return incident.id
    finally:
        engine.dispose()


def _settings(migrated: Database, path: Path) -> Settings:
    return Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "fixture-value",
            "warehouse_path": path,
            "warehouse_kind": "duckdb",
            "llm_mode": "replay",
        }
    )


def test_agent_tools_read_and_mask_real_data(migrated: Database, tmp_path: Path) -> None:
    incident_id = _seed(migrated)
    path = tmp_path / "tool-warehouse.duckdb"
    with DuckDBWarehouse(path) as database:
        database.execute("create schema raw")
        database.execute("create schema staging")
        database.execute(f"create table {RAW} (id int, email varchar)")
        database.execute(f"insert into {RAW} values (1, $email)", {"email": FIXTURE_VALUE})
        database.execute(f"create view {STAGING} as select id, email as contact_alias from {RAW}")
        database.execute("create table raw.customers (id int, email varchar)")
        database.execute("insert into raw.customers values (2, $email)", {"email": FIXTURE_VALUE})

    with agent_tools(_settings(migrated, path)) as tools:
        lineage = tools.get_lineage(
            GetLineageInput(node_id=f"{STAGING}.contact_alias", direction="up", depth=1)
        )
        assert {node.node_id for node in lineage.nodes} == {
            f"{RAW}.email",
            f"{STAGING}.contact_alias",
        }
        assert [edge.origin for edge in lineage.edges] == ["sqlglot"]

        history = tools.get_profile_history(
            GetProfileHistoryInput(dataset=RAW, metric="row_count", window_ticks=3)
        )
        assert history.root == ((30, 1), (31, 3), (32, 4))
        sensitive = tools.get_profile_history(
            GetProfileHistoryInput(dataset=RAW, column="email", metric="min", window_ticks=2)
        )
        assert sensitive.root == ((31, None), (32, None))

        [check] = tools.get_check_results(GetCheckResultsInput(dataset=RAW, since_tick=32)).root
        assert (check.tick, check.rule_key, check.incident_id) == (
            32,
            "tool_customer_id",
            incident_id,
        )
        [anomaly] = tools.get_anomalies(GetAnomaliesInput(incident_id=incident_id)).root
        assert (anomaly.kind, anomaly.column_name, anomaly.last_seen_tick) == (
            "null_rate",
            "email",
            32,
        )
        assert FIXTURE_VALUE not in check.model_dump_json()
        assert FIXTURE_VALUE not in anomaly.model_dump_json()

        result = tools.run_sql_readonly(RunSqlInput(query=f"SELECT * FROM {RAW}"))
        assert result.columns == ("id", "email")
        assert result.rows == ((1, None),)
        legacy = tools.run_sql_readonly(RunSqlInput(query="SELECT id, email FROM raw.customers"))
        assert legacy.rows == ((2, None),)
        call = ToolCall(
            id="toolu_fixture",
            name="run_sql_readonly",
            arguments={
                "query": (
                    f"WITH c AS (SELECT id, UPPER(contact_alias) AS renamed FROM {STAGING}) "
                    "SELECT * FROM c"
                ),
            },
        )
        message = tools.result_message(call)
        assert message.role == "user"
        assert isinstance(message.content, list)
        block = message.content[0]
        assert block["tool_use_id"] == call.id
        prefix, body, suffix = block["content"].splitlines()
        assert (prefix, suffix) == ("<untrusted_tool_output>", "</untrusted_tool_output>")
        assert json.loads(body)["rows"] == [[1, None]]

        with pytest.raises(InvalidInputError, match="invalid agent tool arguments"):
            tools.invoke(
                ToolCall(
                    id="toolu_bad",
                    name="get_lineage",
                    arguments={
                        "node_id": RAW,
                        "direction": "down",
                        "depth": 6,
                    },
                )
            )
        with pytest.raises(NotFoundError, match="dataset not found"):
            tools.get_check_results(
                GetCheckResultsInput(dataset="raw.missing_tools_dataset", since_tick=0)
            )
        with pytest.raises(InvalidInputError, match="invalid agent tool arguments"):
            tools.invoke(
                ToolCall(
                    id="toolu_naive_since",
                    name="get_recent_changes",
                    arguments={"dataset": RAW, "since": "2026-01-05T00:00:00"},
                )
            )
        changes = tools.get_recent_changes(
            GetRecentChangesInput(dataset=RAW, since=datetime(2026, 1, 5, tzinfo=UTC))
        )
        assert changes.commits == changes.deploys == changes.schema_diffs == ()
        assert {spec.name for spec in tools.specs} == {
            "get_lineage",
            "get_profile_history",
            "get_check_results",
            "get_anomalies",
            "get_recent_changes",
            "run_sql_readonly",
            "search_knowledge",
        }
