"""Integration tests for RCAAgent, worker task chaining, and CLI walking skeleton."""

import asyncio
import json
from collections.abc import Generator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import duckdb
import pytest
from evals.agent_benchmarks import score_rca_workspace
from evals.metrics.detection import SeedResult, Signal, Trial
from evals.metrics.rca import evaluate_rca_trials
from evals.replay import SCENARIOS_DIR, Replay, ReplayWorkspace
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from datapulse_agents.rca.graph import _failed_reconciliations
from datapulse_agents.rca.prompts import SUBMIT_HYPOTHESIS_TOOL
from datapulse_agents.runtime.budget import BudgetExceededError
from datapulse_core.db.session import create_session_factory
from datapulse_core.db.tables import (
    AgentRun,
    AgentStep,
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    IncidentEvent,
    LineageEdge,
    LineageNode,
    PipelineRun,
    QualityRule,
)
from datapulse_core.events import EventBus, dispatch_pending_events
from datapulse_core.ids import new_id
from datapulse_core.incidents.service import IncidentService
from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.notifiers.queue import InvestigationQueueNotifier
from datapulse_core.queue.arq import INVESTIGATE_INCIDENT_TASK, TRIAGE_INCIDENT_TASK
from datapulse_core.settings import Settings
from datapulse_core.testing import InlineTaskQueue
from datapulse_core.testing.postgres import Database
from datapulse_dagster_shopflow.definitions import defs
from datapulse_dagster_shopflow.hooks import PROFILE_AS_OF_TAG
from datapulse_simulator.cli import app as datapulse_cli
from datapulse_simulator.faults.log import DuckDBFaultLog
from datapulse_simulator.faults.schema import load_scenarios
from datapulse_simulator.runner import Simulator, SimulatorSettings, SourcePublisher
from datapulse_simulator.sinks import PostgresPaymentStore, PostgresSink, create_app
from datapulse_worker import rca as worker_rca
from datapulse_worker import triage as worker_triage
from datapulse_worker.tasks import dispatch_task

pytestmark = pytest.mark.integration

NULL_AMOUNT_SQL = "SELECT count(*) AS null_amounts FROM raw.orders WHERE amount IS NULL"


class ScriptedProvider:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return self._responses.pop(0)


class InMemoryQueue:
    def __init__(self) -> None:
        self.tasks: list[tuple[str, dict[str, Any]]] = []

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        self.tasks.append((task_name, dict(payload)))
        return f"task-{len(self.tasks)}"


@pytest.fixture
def api_engine(migrated: Database) -> Generator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def pipeline_engine(migrated: Database) -> Generator[Engine]:
    engine = migrated.engine_for("datapulse_pipeline")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def settings(migrated: Database, tmp_path: Path) -> Settings:
    warehouse_path = tmp_path / "shopflow.duckdb"
    return Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "fixture-value",
            "warehouse_path": warehouse_path,
            "llm_model_fast": "fixture-fast-model",
            "llm_model_reasoning": "fixture-reasoning-model",
            "llm_mode": "replay",
        }
    )


@pytest.fixture
def seeded_settings(settings: Settings) -> Settings:
    _seed_schema_drift_warehouse(settings.warehouse_path)
    return settings


def _seed_schema_drift_warehouse(warehouse_path: Path) -> None:
    """Create a DuckDB warehouse exhibiting `schema_drift_amount` (amount -> amount_cents)."""
    conn = duckdb.connect(str(warehouse_path))
    try:
        conn.execute("CREATE SCHEMA IF NOT EXISTS raw")
        conn.execute("CREATE SCHEMA IF NOT EXISTS staging")
        conn.execute("CREATE SCHEMA IF NOT EXISTS marts")
        conn.execute(
            """
            CREATE TABLE raw.orders (
                order_id INTEGER,
                tick INTEGER,
                amount DOUBLE,
                amount_cents BIGINT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO raw.orders VALUES
                (1, 28, 49.99, NULL),
                (2, 29, 19.50, NULL),
                (3, 30, NULL, 4999),
                (4, 30, NULL, 1950),
                (5, 31, NULL, 8900)
            """
        )
        conn.execute(
            """
            CREATE TABLE staging.stg_orders AS
            SELECT order_id, tick, amount FROM raw.orders
            """
        )
        conn.execute(
            """
            CREATE TABLE marts.daily_revenue AS
            SELECT tick, sum(amount) AS revenue FROM staging.stg_orders GROUP BY tick
            """
        )
    finally:
        conn.close()


def _seed_schema_drift_incident(pipeline_engine: Engine) -> UUID:
    """Insert lineage and signals, then open an incident via IncidentService."""
    now = datetime.now(UTC)
    with Session(pipeline_engine) as session, session.begin():
        fixture_name = f"rca_fixture_{new_id().hex}"
        raw_orders = Dataset(node_id=f"raw.{fixture_name}", layer="raw", name=fixture_name)
        session.add(raw_orders)
        session.flush()

        nodes: dict[str, LineageNode] = {}
        for node_id, kind, layer in (
            ("source.orders", "source", "source"),
            ("raw.orders", "table", "raw"),
            ("staging.stg_orders", "table", "staging"),
            ("marts.daily_revenue", "table", "marts"),
        ):
            existing_node = session.scalar(
                select(LineageNode).where(LineageNode.node_id == node_id)
            )
            if existing_node is None:
                existing_node = LineageNode(node_id=node_id, kind=kind, layer=layer)
                session.add(existing_node)
            nodes[node_id] = existing_node
        session.flush()

        for upstream, downstream, origin in (
            ("source.orders", "raw.orders", "openlineage"),
            ("raw.orders", "staging.stg_orders", "dbt"),
            ("staging.stg_orders", "marts.daily_revenue", "dbt"),
        ):
            up_id = nodes[upstream].id
            down_id = nodes[downstream].id
            exists = session.scalar(
                select(LineageEdge).where(
                    LineageEdge.upstream_id == up_id,
                    LineageEdge.downstream_id == down_id,
                )
            )
            if exists is None:
                session.add(
                    LineageEdge(
                        upstream_id=up_id,
                        downstream_id=down_id,
                        origin=origin,
                    )
                )

        run = PipelineRun(
            dataset_id=raw_orders.id,
            asset_key=raw_orders.node_id,
            external_run_id=str(new_id()),
            tick=30,
            status="succeeded",
            started_at=now,
            finished_at=now,
            row_count=5,
        )
        session.add(run)
        session.flush()

        rule_key = f"orders_amount_not_null_{new_id().hex}"
        rule = QualityRule(
            rule_key=rule_key,
            version=1,
            dataset_id=raw_orders.id,
            rule_type="not_null",
            severity="high",
            origin="yaml",
            definition={"column": "amount"},
        )
        session.add(rule)
        session.flush()

        session.add(
            Anomaly(
                dataset_id=raw_orders.id,
                column_name="amount",
                kind="schema_change",
                detector="schema_diff",
                severity="high",
                status="open",
                score=1.0,
                threshold=0.5,
                reference_window={"tick": 29},
                explanation="Column amount replaced by amount_cents from tick 30.",
                first_run_id=run.id,
                last_run_id=run.id,
                last_seen_tick=30,
            )
        )
        session.add(
            CheckResult(
                rule_id=rule.id,
                pipeline_run_id=run.id,
                dataset_id=raw_orders.id,
                status="failed",
                severity="high",
                observed_value=3.0,
                message="3 orders have NULL amount",
            )
        )
        session.flush()

        incident = IncidentService().record_run_signals(session, run)
        assert incident is not None
        return incident.id


def _triage_investigate_response(model: str) -> LLMResponse:
    return LLMResponse(
        model=model,
        content="",
        tool_calls=[
            ToolCall(
                id="toolu_triage",
                name="submit_triage_decision",
                arguments={
                    "severity": "high",
                    "decision": "investigate",
                    "justification": "Schema drift and NULL amounts on raw.orders.",
                },
            )
        ],
        usage=LLMUsage(input_tokens=40, output_tokens=18),
        cost_usd=0.00005,
    )


def _rca_schema_drift_responses(
    model: str, *, bad_digest: str | None = None, since: datetime | None = None
) -> list[LLMResponse]:
    evidence_query: dict[str, Any] = {
        "kind": "query",
        "summary": "Raw orders have missing amounts.",
        "query": NULL_AMOUNT_SQL,
    }
    if bad_digest is not None:
        evidence_query["result_digest"] = bad_digest
    metadata_tool = ToolCall(
        id="toolu_metadata",
        name="get_lineage" if since is None else "get_recent_changes",
        arguments=(
            {"node_id": "raw.orders", "direction": "up", "depth": 2}
            if since is None
            else {"dataset": "raw.orders", "since": since.isoformat()}
        ),
    )

    return [
        LLMResponse(
            model=model,
            content="Starting from raw.orders, inspect upstream lineage and NULL amounts.",
            tool_calls=[
                metadata_tool,
                ToolCall(
                    id="toolu_sql",
                    name="run_sql_readonly",
                    arguments={"query": NULL_AMOUNT_SQL},
                ),
            ],
            usage=LLMUsage(input_tokens=120, output_tokens=55),
            cost_usd=0.001,
        ),
        LLMResponse(
            model=model,
            content="Evidence confirms upstream schema drift in source.orders.",
            tool_calls=[
                ToolCall(
                    id="toolu_hyp",
                    name=SUBMIT_HYPOTHESIS_TOOL,
                    arguments={
                        "root_node": "source.orders",
                        "category": "schema_change",
                        "explanation": (
                            "Upstream source.orders renamed column amount to amount_cents "
                            "at tick 30, causing NULL amount values in raw.orders."
                        ),
                        "evidence": [
                            evidence_query,
                            {
                                "kind": "lineage" if since is None else "change",
                                "summary": (
                                    "source.orders feeds raw.orders."
                                    if since is None
                                    else "Raw orders gained the amount_cents column."
                                ),
                                "tool_call_id": metadata_tool.id,
                            },
                        ],
                        "confidence": 0.94,
                        "alternatives": ["raw.orders"],
                    },
                )
            ],
            usage=LLMUsage(input_tokens=220, output_tokens=90),
            cost_usd=0.002,
        ),
    ]


def test_incident_opened_enqueues_triage_then_rca_and_persists_verified_hypothesis(
    api_engine: Engine,
    pipeline_engine: Engine,
    seeded_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident_id = _seed_schema_drift_incident(pipeline_engine)
    settings = seeded_settings
    queue = InMemoryQueue()
    bus = EventBus([], required=[InvestigationQueueNotifier(queue)])

    dispatched = dispatch_pending_events(create_session_factory(pipeline_engine), bus)
    assert dispatched >= 1
    assert (TRIAGE_INCIDENT_TASK, {"incident_id": str(incident_id)}) in queue.tasks

    triage_provider = ScriptedProvider([_triage_investigate_response(settings.llm_model_fast)])
    rca_provider = ScriptedProvider(_rca_schema_drift_responses(settings.llm_model_reasoning))
    monkeypatch.setattr(worker_triage, "build_llm_provider", lambda _s: triage_provider)
    monkeypatch.setattr(worker_rca, "build_llm_provider", lambda _s: rca_provider)

    triage_out = asyncio.run(
        dispatch_task(settings, queue, TRIAGE_INCIDENT_TASK, {"incident_id": str(incident_id)})
    )
    assert triage_out["decision"]["decision"] == "investigate"
    assert triage_out["next_task_id"] is not None
    assert (INVESTIGATE_INCIDENT_TASK, {"incident_id": str(incident_id)}) in queue.tasks

    rca_out = asyncio.run(
        dispatch_task(settings, queue, INVESTIGATE_INCIDENT_TASK, {"incident_id": str(incident_id)})
    )
    assert rca_out["outcome"] == "accepted"
    assert rca_out["hypothesis"]["root_node"] == "source.orders"
    assert rca_out["hypothesis"]["category"] == "schema_change"
    assert all(item["valid"] is True for item in rca_out["hypothesis"]["evidence"])

    with Session(api_engine) as session:
        incident = session.get(Incident, incident_id)
        assert incident is not None
        assert incident.status == "investigating"
        assert incident.candidate_root_node == "source.orders"
        assert incident.root_cause_category == "schema_change"
        assert incident.hypothesis is not None
        assert incident.hypothesis["root_node"] == "source.orders"

        rca_run = session.scalar(
            select(AgentRun)
            .where(AgentRun.incident_id == incident_id, AgentRun.agent == "rca")
            .order_by(AgentRun.created_at.desc())
        )
        assert rca_run is not None
        assert rca_run.outcome == "succeeded"
        steps = list(
            session.scalars(
                select(AgentStep)
                .where(AgentStep.agent_run_id == rca_run.id)
                .order_by(AgentStep.position)
            )
        )
        assert [s.step_type for s in steps] == ["reason", "tool", "tool", "reason", "hypothesis"]

        events = list(
            session.scalars(
                select(IncidentEvent)
                .where(IncidentEvent.incident_id == incident_id)
                .order_by(IncidentEvent.created_at)
            )
        )
        assert any(e.event_type == "agent.hypothesis" for e in events)


def test_rca_escalates_when_evidence_digest_does_not_match_warehouse(
    api_engine: Engine,
    pipeline_engine: Engine,
    seeded_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident_id = _seed_schema_drift_incident(pipeline_engine)
    settings = seeded_settings
    triage_provider = ScriptedProvider([_triage_investigate_response(settings.llm_model_fast)])
    rca_provider = ScriptedProvider(
        _rca_schema_drift_responses(settings.llm_model_reasoning, bad_digest="tampered-digest")
    )
    monkeypatch.setattr(worker_triage, "build_llm_provider", lambda _s: triage_provider)
    monkeypatch.setattr(worker_rca, "build_llm_provider", lambda _s: rca_provider)

    worker_triage.triage_incident(settings, incident_id)
    result = worker_rca.investigate_incident(settings, incident_id)

    assert result.outcome == "escalated"
    assert result.escalation_reason == "insufficient_valid_evidence"
    assert result.verification is not None
    assert result.verification.hypothesis.evidence[0].valid is False

    with Session(api_engine) as session:
        incident = session.get(Incident, incident_id)
        assert incident is not None
        assert incident.status == "escalated"


def test_rca_context_includes_business_expressions_for_failed_reconciliations(
    api_engine: Engine, pipeline_engine: Engine
) -> None:
    incident_id = _seed_schema_drift_incident(pipeline_engine)
    left = "SELECT count(*) FROM staging.orders"
    right = "SELECT sum(order_count) FROM marts.order_totals"
    with Session(pipeline_engine) as session, session.begin():
        signal = session.scalars(
            select(CheckResult).where(CheckResult.incident_id == incident_id)
        ).one()
        rule = QualityRule(
            rule_key=f"order_totals_{new_id().hex}",
            dataset_id=signal.dataset_id,
            rule_type="reconciliation",
            severity="high",
            origin="yaml",
            definition={"left": left, "right": right},
        )
        session.add(rule)
        session.flush()
        session.add_all(
            [
                CheckResult(
                    rule_id=rule.id,
                    pipeline_run_id=signal.pipeline_run_id,
                    dataset_id=signal.dataset_id,
                    incident_id=incident_id,
                    status=status,
                    severity="high",
                )
                for status in ("failed", "failed", "passed")
            ]
        )
        rule_key = rule.rule_key

    with Session(api_engine) as session:
        [check] = _failed_reconciliations(session, incident_id)
    assert check.rule_key == rule_key
    assert check.first_failed_tick == 30
    assert check.left_sql == left
    assert check.right_sql == right


def test_rca_benchmark_measures_verified_run_and_counts_a_missed_incident(
    migrated: Database, pipeline_engine: Engine, seeded_settings: Settings
) -> None:
    incident = _seed_schema_drift_incident(pipeline_engine)
    catalog = load_scenarios(SCENARIOS_DIR)
    detected, missed = catalog["schema_drift_amount"], catalog["late_payments"]
    signal = Signal(30, "raw.orders", "schema_change", "anomaly", str(incident))
    trials = [Trial(42, detected.id, 30, 30, 2, signal), Trial(42, missed.id, 24, 29, 2)]
    replay = Replay(42, 48, SeedResult(trials, 0, 0, []), 1, 1, 1)
    workspace = ReplayWorkspace(migrated, seeded_settings.warehouse_path, replay)
    provider = ScriptedProvider(_rca_schema_drift_responses(seeded_settings.llm_model_reasoning))

    measurements = score_rca_workspace(workspace, [detected, missed], seeded_settings, provider)
    report = evaluate_rca_trials(measurements)

    assert report.top1_accuracy == report.top3_accuracy == 0.5
    assert not report.passed
    assert report.results[0].predicted_root == "source.orders"
    assert report.results[0].cost_usd == report.mean_cost_usd == 0.003
    assert report.p95_latency_s is not None
    assert report.p95_latency_s > 0
    assert report.by_scenario[missed.id].p95_latency_s is None
    assert report.results[1].error == "no_detected_incident"


def test_rca_budget_exhaustion_escalates_incident(
    api_engine: Engine,
    pipeline_engine: Engine,
    seeded_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident_id = _seed_schema_drift_incident(pipeline_engine)
    settings = seeded_settings
    tight_settings = settings.model_copy(update={"agent_max_steps": 1})
    triage_provider = ScriptedProvider([_triage_investigate_response(settings.llm_model_fast)])
    rca_provider = ScriptedProvider(_rca_schema_drift_responses(settings.llm_model_reasoning))
    monkeypatch.setattr(worker_triage, "build_llm_provider", lambda _s: triage_provider)
    monkeypatch.setattr(worker_rca, "build_llm_provider", lambda _s: rca_provider)

    worker_triage.triage_incident(settings, incident_id)
    with pytest.raises(BudgetExceededError):
        worker_rca.investigate_incident(tight_settings, incident_id)

    with Session(api_engine) as session:
        incident = session.get(Incident, incident_id)
        assert incident is not None
        assert incident.status == "escalated"


def test_walking_skeleton_schema_drift_amount_via_cli(
    migrated: Database,
    api_engine: Engine,
    pipeline_engine: Engine,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inject actual schema drift, run ShopFlow, and investigate the detected incident."""
    root = Path(__file__).resolve().parents[4]
    state_path = tmp_path / "scenario.duckdb"
    sim_settings = SimulatorSettings(
        state_path=state_path,
        landing_dir=tmp_path / "landing",
        scenarios_dir=root / "evals" / "scenarios",
        dbt_project_dir=root / "pipelines" / "dbt_shopflow",
        start=datetime(2026, 1, 5, tzinfo=UTC),
        customers=50,
        products=12,
    )
    monkeypatch.setenv("DATAPULSE_WAREHOUSE_PATH", str(settings.warehouse_path))
    monkeypatch.setenv("DATAPULSE_SIM_STATE_PATH", str(state_path))
    monkeypatch.setenv("DATAPULSE_WAREHOUSE_KIND", "duckdb")
    monkeypatch.setenv("DATAPULSE_DB_PIPELINE_URL", migrated.url_for("datapulse_pipeline"))
    source_engine = migrated.engine_for("datapulse_simulator")
    sink = PostgresSink(source_engine)
    payments = PostgresPaymentStore(source_engine)
    publisher = SourcePublisher(sink, payments, sim_settings.landing_dir)
    simulator = Simulator(sim_settings, publisher=publisher)
    since = datetime.now(UTC)
    job = defs.resolve_job_def("shopflow")
    try:
        payments.create_tables()
        simulator.run(seed=4, ticks=3)
        with TestClient(create_app(payments)) as client:
            resources = {
                "pipeline_db": pipeline_engine,
                "payments_api_url": client,
                "landing_dir": sim_settings.landing_dir,
                "task_queue": InlineTaskQueue(require_handlers=False),
            }
            baseline = job.execute_in_process(
                resources=resources,
                tags={
                    "tick": "2",
                    PROFILE_AS_OF_TAG: (sim_settings.start + timedelta(hours=3)).isoformat(),
                },
            )
            assert baseline.success
            simulator.activate("schema_drift_amount", start_tick=3)
            simulator.tick()
            drifted = job.execute_in_process(
                resources=resources,
                tags={
                    "tick": "3",
                    PROFILE_AS_OF_TAG: (sim_settings.start + timedelta(hours=4)).isoformat(),
                },
            )
            assert drifted.success
    finally:
        sink.reset()
        payments.reset()
        source_engine.dispose()

    assert DuckDBFaultLog(state_path).records(scenario_id="schema_drift_amount")
    with Session(pipeline_engine) as session:
        incident_id = session.scalars(
            select(Anomaly.incident_id)
            .join(PipelineRun, Anomaly.last_run_id == PipelineRun.id)
            .join(Dataset, Anomaly.dataset_id == Dataset.id)
            .where(
                PipelineRun.external_run_id == drifted.run_id,
                Dataset.node_id == "raw.orders",
                Anomaly.kind == "schema_change",
                Anomaly.incident_id.is_not(None),
            )
            .distinct()
        ).one()
        assert incident_id is not None
        assert session.get_one(Incident, incident_id).status == "open"
    assert incident_id is not None
    triage_provider = ScriptedProvider([_triage_investigate_response(settings.llm_model_fast)])
    rca_provider = ScriptedProvider(
        _rca_schema_drift_responses(settings.llm_model_reasoning, since=since)
    )
    monkeypatch.setattr(worker_triage, "build_llm_provider", lambda _s: triage_provider)
    monkeypatch.setattr(worker_rca, "build_llm_provider", lambda _s: rca_provider)

    runner = CliRunner()
    result = runner.invoke(
        datapulse_cli,
        ["incident", "investigate", str(incident_id), "--json"],
        obj=settings,
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["incident_id"] == str(incident_id)
    assert payload["triage"]["decision"] == "investigate"
    assert payload["rca"]["outcome"] == "accepted", payload["rca"]
    assert payload["rca"]["hypothesis"]["root_node"] == "source.orders"
    assert payload["rca"]["hypothesis"]["category"] == "schema_change"
    assert payload["rca"]["hypothesis"]["confidence"] >= 0.8
    assert all(item["valid"] is True for item in payload["rca"]["hypothesis"]["evidence"])
    with Session(api_engine) as session:
        results = {
            step.name: step.output["result"]
            for step in session.scalars(
                select(AgentStep).where(
                    AgentStep.agent_run_id == UUID(payload["rca"]["run_id"]),
                    AgentStep.step_type == "tool",
                )
            )
            if step.output is not None
        }
        assert results["run_sql_readonly"]["rows"][0][0] > 0
        assert any(
            change["after"] and change["after"]["name"] == "amount_cents"
            for diff in results["get_recent_changes"]["schema_diffs"]
            for change in diff["changes"]
        )
