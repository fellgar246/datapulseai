"""Run the full ShopFlow job against the sources published by the simulator."""

import json
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_agents.tools import AgentTools
from datapulse_agents.tools.changes import GetRecentChangesInput, GetRecentChangesOutput
from datapulse_core.db.session import create_session_factory
from datapulse_core.db.tables import CheckResult, Dataset, PipelineRun, Profile, QualityRule
from datapulse_core.interfaces import ToolCall
from datapulse_core.testing import InlineTaskQueue
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_dagster_shopflow.definitions import defs
from datapulse_dagster_shopflow.hooks import PROFILE_AS_OF_TAG
from datapulse_lineage.repository import LineageGraphCache
from datapulse_profiling.repository import ProfileRepository
from datapulse_simulator.faults.log import DuckDBFaultLog
from datapulse_simulator.runner import Simulator, SimulatorSettings, SourcePublisher
from datapulse_simulator.sinks import PostgresPaymentStore, PostgresSink, create_app

SCENARIOS = Path(__file__).resolve().parents[3] / "evals" / "scenarios"


@pytest.mark.integration
def test_simulator_raw_and_dbt_build(
    migrated: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warehouse_path = tmp_path / "warehouse.duckdb"
    state_path = tmp_path / "sim.duckdb"
    monkeypatch.setenv("DATAPULSE_WAREHOUSE_PATH", str(warehouse_path))
    monkeypatch.setenv("DATAPULSE_SIM_STATE_PATH", str(state_path))
    monkeypatch.setenv("DATAPULSE_WAREHOUSE_KIND", "duckdb")
    monkeypatch.setenv("DATAPULSE_DB_PIPELINE_URL", migrated.url_for("datapulse_pipeline"))
    settings = SimulatorSettings(
        state_path=state_path,
        landing_dir=tmp_path / "landing",
        scenarios_dir=SCENARIOS,
        dbt_project_dir=SCENARIOS.parents[1] / "pipelines" / "dbt_shopflow",
        start=datetime(2026, 1, 5, tzinfo=UTC),
        customers=50,
        products=12,
    )
    job = defs.resolve_job_def("shopflow")
    simulator_engine = migrated.engine_for("datapulse_simulator")
    pipeline_engine = migrated.engine_for("datapulse_pipeline")
    queue = InlineTaskQueue(require_handlers=False)
    sink = PostgresSink(simulator_engine)
    payments = PostgresPaymentStore(simulator_engine)
    simulator = Simulator(settings, publisher=SourcePublisher(sink, payments, settings.landing_dir))

    try:
        payments.create_tables()
        simulator.run(seed=4, ticks=3)
        captured = next(
            payment
            for payment in payments.page(since=None, after=None, limit=100)
            if payment.status == "captured"
        )
        payments.publish([replace(captured, payment_id=f"{captured.payment_id}-retry")])

        with TestClient(create_app(payments)) as client:
            resources = {
                "pipeline_db": pipeline_engine,
                "payments_api_url": client,
                "landing_dir": settings.landing_dir,
                "task_queue": queue,
            }
            result = job.execute_in_process(
                resources=resources,
                tags={
                    "tick": "2",
                    PROFILE_AS_OF_TAG: (settings.start + timedelta(hours=3)).isoformat(),
                },
            )
            assert result.success
            graph = LineageGraphCache(create_session_factory(pipeline_engine)).get().to_networkx()
            expected_edges = {
                ("raw.customers", "staging.stg_customers"),
                ("raw.orders", "staging.stg_orders"),
                ("raw.payments", "staging.stg_payments"),
                ("raw.products", "staging.stg_products"),
                ("staging.stg_customers", "marts.customer_ltv"),
                ("staging.stg_orders", "marts.customer_ltv"),
                ("staging.stg_orders", "marts.daily_revenue"),
                ("staging.stg_payments", "marts.daily_revenue"),
                ("staging.stg_orders", "marts.product_performance"),
                ("staging.stg_products", "marts.product_performance"),
            }
            expected_nodes = {node for edge in expected_edges for node in edge}
            assert expected_nodes <= set(graph)
            assert {
                (upstream, downstream)
                for upstream, downstream, origin in graph.subgraph(expected_nodes).edges(keys=True)
                if origin == "dbt"
            } == expected_edges
            assert all(graph.nodes[node]["dataset_id"] is not None for node in expected_nodes)
            assert graph.nodes["raw.orders"]["attributes"]["description"] == (
                "Versions of ShopFlow orders extracted from the source database."
            )
            assert graph.has_edge(
                "staging.stg_orders.amount", "marts.daily_revenue.revenue", "sqlglot"
            )
            assert graph.has_edge("raw.orders.amount", "staging.stg_orders.amount", "sqlglot")
            for table in ("raw.customers", "staging.stg_customers"):
                assert all(
                    graph.nodes[f"{table}.{column}"]["attributes"].get("is_pii") is True
                    for column in ("full_name", "email", "phone")
                )
            assert (
                graph.nodes["marts.daily_revenue.revenue"]["parent_node_id"]
                == "marts.daily_revenue"
            )
            assert (
                graph.nodes["marts.daily_revenue.revenue"]["dataset_id"]
                == (graph.nodes["marts.daily_revenue"]["dataset_id"])
            )
            keys = [
                event.step_materialization_data.materialization.asset_key.path[0]
                for event in result.get_asset_materialization_events()
            ]
            assert keys[:4] == ["raw"] * 4
            assert keys.count("staging") == 4
            assert keys.count("marts") == 3
            with DuckDBWarehouse(warehouse_path, read_only=True) as warehouse:
                assert warehouse.query("select count(*) from staging.stg_products").rows == ((12,),)
                assert warehouse.query(
                    "select distinct typeof(price), typeof(is_active) from staging.stg_products"
                ).rows == (("DECIMAL(18,2)", "BOOLEAN"),)
                assert (
                    warehouse.query(
                        "select sum(order_count), sum(revenue) from marts.daily_revenue"
                    ).rows
                    == warehouse.query(
                        "select count(*), sum(amount) from staging.stg_orders "
                        "where status = 'placed'"
                    ).rows
                )

            since = datetime.now(UTC)
            simulator.activate("schema_drift_amount", start_tick=3)
            simulator.activate("revenue_join_fanout", start_tick=3)
            simulator.tick()
            # An older raw replay with a later ingest time must not win over the source version.
            with DuckDBWarehouse(warehouse_path) as warehouse:
                warehouse.execute(
                    """
                    insert into raw.orders by name
                    select * replace (
                        updated_at - interval '1 hour' as updated_at,
                        current_timestamp as _ingested_at,
                        'replayed-order' as _batch_id,
                        999999 as amount
                    ) from raw.orders where order_id = $order_id
                    """,
                    {"order_id": captured.order_id},
                )
            drifted_run = job.execute_in_process(
                resources=resources,
                tags={
                    "tick": "3",
                    PROFILE_AS_OF_TAG: (settings.start + timedelta(hours=4)).isoformat(),
                },
            )
            assert drifted_run.success
            simulator.deactivate("revenue_join_fanout")

        _assert_recent_changes(migrated, warehouse_path, state_path, since)

        with DuckDBWarehouse(warehouse_path, read_only=True) as warehouse:
            orders, known_amounts = warehouse.query(
                "select count(*), count(amount) from staging.stg_orders where order_id >= 3000000"
            ).rows[0]
            assert orders > 0
            assert known_amounts == 0
            [joined_orders] = warehouse.query(
                "select sum(order_count) from marts.daily_revenue"
            ).rows[0]
            [placed_orders] = warehouse.query(
                "select count(*) from staging.stg_orders where status = 'placed'"
            ).rows[0]
            assert joined_orders > placed_orders
            assert (
                warehouse.query(
                    "select count(*) from marts.daily_revenue where revenue is null"
                ).rows[0][0]
                > 0
            )
            assert warehouse.query(
                "select amount from staging.stg_orders where order_id = $order_id",
                {"order_id": captured.order_id},
            ).rows == ((captured.amount,),)

        with Session(pipeline_engine) as session:
            first_runs = session.execute(
                select(PipelineRun, Dataset.node_id)
                .join(Dataset)
                .where(PipelineRun.external_run_id == result.run_id)
            ).all()
            assert len(first_runs) == 11
            assert {name.split(".")[0] for _, name in first_runs} == {"raw", "staging", "marts"}
            assert all(
                run.tick == 2
                and run.status == "succeeded"
                and run.duration_ms is not None
                and run.duration_ms >= 0
                and run.row_count
                and run.schema_hash
                for run, _ in first_runs
            )
            profiled_runs = session.scalars(
                select(Profile.pipeline_run_id)
                .join(PipelineRun)
                .where(
                    PipelineRun.external_run_id == result.run_id,
                    Profile.column_name.is_(None),
                    Profile.metric == "row_count",
                    Profile.segment.is_(None),
                )
            ).all()
            assert set(profiled_runs) == {run.id for run, _ in first_runs}
            test_run_ids = set(
                session.scalars(
                    select(PipelineRun.id).where(
                        PipelineRun.external_run_id.in_([result.run_id, drifted_run.run_id])
                    )
                )
            )
            profiles = ProfileRepository(session)
            amount_nulls = [
                point
                for point in profiles.series(
                    "staging.stg_orders", "amount", "null_pct", (None, None)
                )
                if point.pipeline_run_id in test_run_ids
            ]
            assert [point.tick for point in amount_nulls] == [2, 3]
            assert amount_nulls[0].value == 0
            assert amount_nulls[1].value is not None
            assert amount_nulls[1].value > 0
            freshness = [
                point
                for point in profiles.series(
                    "raw.orders", None, "freshness_lag_seconds", (None, None)
                )
                if point.pipeline_run_id in test_run_ids
            ]
            assert len(freshness) == 2
            assert all(point.value is not None and 0 <= point.value < 3600 for point in freshness)
            check, rule, drifted_orders = session.execute(
                select(CheckResult, QualityRule, PipelineRun)
                .join(QualityRule)
                .join(PipelineRun, PipelineRun.id == CheckResult.pipeline_run_id)
                .where(
                    PipelineRun.external_run_id == drifted_run.run_id,
                    CheckResult.status == "failed",
                    QualityRule.origin == "contract",
                )
            ).one()
            assert rule.rule_key == "raw.orders.contract"
            assert check.observed_value is not None
            assert check.observed_value > 0
            assert check.failing_rows[0]["errors"] == [{"field": "amount", "code": "decimal_type"}]
            first_orders = next(run for run, name in first_runs if name == "raw.orders")
            assert drifted_orders.schema_hash != first_orders.schema_hash
            assert drifted_orders.details["schema_baseline_run_id"] == str(first_orders.id)
            assert any(
                change["kind"] == "added" and change["after"]["name"] == "amount_cents"
                for change in drifted_orders.details["schema_diff"]
            )
            check_rows = session.execute(
                select(CheckResult, QualityRule.rule_key, PipelineRun.external_run_id)
                .join(QualityRule, QualityRule.id == CheckResult.rule_id)
                .join(PipelineRun, PipelineRun.id == CheckResult.pipeline_run_id)
                .where(
                    PipelineRun.external_run_id.in_([result.run_id, drifted_run.run_id]),
                    QualityRule.origin == "yaml",
                )
            ).all()
            assert len(check_rows) == 12
            imported = session.execute(
                select(QualityRule, Dataset.node_id)
                .join(Dataset)
                .where(QualityRule.origin == "dbt")
            ).all()
            assert len(imported) == 56
            assert all(rule.version == 1 for rule, _ in imported)
            assert {rule.rule_type for rule, _ in imported} == {
                "not_null",
                "unique",
                "accepted_values",
                "referential",
            }
            assert any(
                name == "marts.daily_revenue"
                and rule.rule_type == "unique"
                and rule.definition["column"] == ["date", "country", "currency"]
                for rule, name in imported
            )
            observed = {(key, run_id): check for check, key, run_id in check_rows}
            reconciliation = "daily_revenue_order_count_reconciles"
            assert observed[reconciliation, result.run_id].status == "passed"
            amount_reconciliation = "captured_order_amounts_reconcile"
            assert observed[amount_reconciliation, result.run_id].status == "passed"
            drifted_revenue = observed[reconciliation, drifted_run.run_id]
            assert drifted_revenue.status == "failed"
            assert {
                "check_result_id": str(drifted_revenue.id),
                "rule_id": str(drifted_revenue.rule_id),
                "dataset": "marts.daily_revenue",
                "severity": "high",
            } in [task.payload for task in queue.enqueued if task.name == "check.failed"]
        assert sum(task.name == "pipeline_run.completed" for task in queue.enqueued) == 22
    finally:
        sink.reset()
        payments.reset()
        simulator_engine.dispose()
        pipeline_engine.dispose()


def _assert_recent_changes(
    migrated: Database, warehouse_path: Path, state_path: Path, since: datetime
) -> None:
    [fault] = DuckDBFaultLog(state_path).records(scenario_id="revenue_join_fanout")
    model_path = "models/marts/daily_revenue.sql"
    expected_patch = subprocess.check_output(
        [
            "git",
            "-C",
            str(fault.details["repository"]),
            "show",
            "--format=",
            fault.details["commit"],
            "--",
            model_path,
        ],
        text=True,
    )
    agent_engine = migrated.engine_for("datapulse_agent")
    try:
        tools = AgentTools(
            create_session_factory(agent_engine),
            AgentSqlReader(lambda: DuckDBWarehouse(warehouse_path, read_only=True)),
        )
        revenue_call = ToolCall(
            id="toolu_fanout",
            name="get_recent_changes",
            arguments={"dataset": "marts.daily_revenue", "since": since.isoformat()},
        )
        message = tools.result_message(revenue_call)
        assert isinstance(message.content, list)
        block = message.content[0]
        assert block["tool_use_id"] == revenue_call.id
        start, payload, end = block["content"].splitlines()
        assert (start, end) == ("<untrusted_tool_output>", "</untrusted_tool_output>")
        revenue = GetRecentChangesOutput.model_validate(json.loads(payload))
        [commit] = revenue.commits
        assert commit.sha == fault.details["commit"]
        assert commit.model_path == model_path
        assert commit.diff == expected_patch
        [deploy] = revenue.deploys
        assert deploy.commit_sha == commit.sha
        assert deploy.tick == 3
        at_deploy = tools.get_recent_changes(
            GetRecentChangesInput(dataset=revenue.dataset, since=deploy.finished_at)
        )
        assert at_deploy == revenue
        after_deploy = tools.get_recent_changes(
            GetRecentChangesInput(
                dataset=revenue.dataset, since=deploy.finished_at + timedelta(microseconds=1)
            )
        )
        assert after_deploy.commits == after_deploy.schema_diffs == after_deploy.deploys == ()

        for dataset in ("raw.orders", "marts.customer_ltv"):
            result = tools.invoke(
                ToolCall(
                    id="toolu_other_changes",
                    name="get_recent_changes",
                    arguments={"dataset": dataset, "since": since.isoformat()},
                )
            )
            assert isinstance(result, GetRecentChangesOutput)
            assert result.commits == result.deploys == ()
            if dataset == "raw.orders":
                [drift] = result.schema_diffs
                assert drift.tick == 3
                assert any(
                    change.kind == "added"
                    and change.after is not None
                    and change.after.name == "amount_cents"
                    for change in drift.changes
                )
    finally:
        agent_engine.dispose()
