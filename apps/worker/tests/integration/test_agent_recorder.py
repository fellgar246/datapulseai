"""Exercise the real worker recorder, database grants and incident transitions."""

import json
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import UUID

import pytest
from pydantic import JsonValue
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from datapulse_agents.runtime import recorder as recorder_module
from datapulse_agents.runtime.budget import BudgetExceededError
from datapulse_core.db.tables import AgentRun, AgentStep, DomainEventRecord, Incident, IncidentEvent
from datapulse_core.errors import ConflictError, NotFoundError
from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMMessage, LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_worker.runtime import agent_recorder
from datapulse_worker.tools import agent_tools

pytestmark = pytest.mark.integration
REQUEST = LLMRequest(
    model="fixture-model",
    messages=[LLMMessage(role="user", content="Inspect the orders incident.")],
    max_tokens=16,
)


class FixtureProvider:
    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            model=request.model,
            content="Inspect order counts.",
            usage=LLMUsage(input_tokens=7, output_tokens=2),
            cost_usd=0.0000004,
        )


@pytest.fixture
def settings(migrated: Database, tmp_path: Path) -> Settings:
    return Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "fixture-value",
            "warehouse_kind": "duckdb",
            "warehouse_path": tmp_path / "agent-recorder.duckdb",
            "llm_mode": "replay",
        }
    )


@pytest.fixture
def api(migrated: Database) -> Generator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        yield engine
    finally:
        engine.dispose()


def _incident(api: Engine, status: str = "investigating") -> UUID:
    with Session(api) as session, session.begin():
        incident = Incident(
            title="Orders fixture",
            status=status,
            severity="high",
            detected_at=datetime.now(UTC),
        )
        session.add(incident)
        session.flush()
        return incident.id


def _steps(session: Session, run_id: UUID) -> list[AgentStep]:
    return list(
        session.scalars(
            select(AgentStep).where(AgentStep.agent_run_id == run_id).order_by(AgentStep.position)
        )
    )


def test_records_completion_and_masked_tool_output(
    settings: Settings, api: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings.model_copy(update={"agent_max_steps": 3})
    with DuckDBWarehouse(settings.warehouse_path) as warehouse:
        warehouse.execute("create schema raw")
        warehouse.execute("create table raw.customers (id int, email varchar)")
        warehouse.execute("insert into raw.customers values (1, 'synthetic-private-value')")

    timings = iter([0, 4_800_000, 5_000_000, 7_000_000, 8_000_000, 11_000_000])
    monkeypatch.setattr(recorder_module, "perf_counter_ns", lambda: next(timings))
    incident_id = _incident(api)
    provider = FixtureProvider()
    call = ToolCall(
        id="toolu_customers",
        name="run_sql_readonly",
        arguments={"query": "select id, email from raw.customers"},
    )
    result: dict[str, JsonValue] = {"summary": "Order counts verified."}
    with agent_recorder(settings) as recorder, agent_tools(settings) as tools:
        run_id = recorder.start("rca", REQUEST.model, incident_id=incident_id)
        response = recorder.complete(run_id, provider, REQUEST)
        message = recorder.call_tool(run_id, tools, call)
        assert isinstance(message.content, list)
        assert json.loads(message.content[0]["content"].splitlines()[1])["rows"] == [[1, None]]
        with recorder.step(run_id, "hypothesis", {"evidence": "Order counts"}) as hypothesis:
            hypothesis.output = result
        recorder.finish(run_id, "succeeded", result=result)
        recorder.finish(run_id, "succeeded", result={"summary": "Duplicate finish"})
        with pytest.raises(ConflictError, match="already finished"):
            recorder.complete(run_id, provider, REQUEST)

    assert provider.requests == [REQUEST]
    with Session(api) as session:
        run = session.get_one(AgentRun, run_id)
        assert run.incident_id == incident_id
        assert run.outcome == "succeeded"
        assert run.result == result
        assert (run.step_count, run.input_tokens, run.output_tokens) == (3, 7, 2)
        assert run.cost_usd == Decimal("0.0000004")
        assert run.finished_at is not None
        assert run.finished_at >= run.started_at
        reason, tool, hypothesis_step = _steps(session, run_id)
        assert (reason.position, tool.position, hypothesis_step.position) == (1, 2, 3)
        assert (reason.step_type, tool.step_type, hypothesis_step.step_type) == (
            "reason",
            "tool",
            "hypothesis",
        )
        assert reason.input == REQUEST.model_dump(mode="json")
        assert reason.output == response.model_dump(mode="json")
        assert (reason.input_tokens, reason.output_tokens, reason.cost_usd) == (7, 2, run.cost_usd)
        assert tool.name == call.name
        assert tool.input == call.model_dump(mode="json")
        assert tool.output is not None
        assert tool.output["result"]["rows"] == [[1, None]]
        assert (tool.input_tokens, tool.output_tokens, tool.cost_usd) == (0, 0, Decimal(0))
        assert (reason.latency_ms, tool.latency_ms, hypothesis_step.latency_ms) == (4, 2, 3)
        assert hypothesis_step.output == result
        assert session.get_one(Incident, incident_id).status == "investigating"


@pytest.mark.parametrize(
    ("setting", "limit", "completed_before_stop", "recorded_count", "used"),
    [
        ("agent_max_steps", 1, 1, 1, 1),
        ("agent_max_tokens", 10, 1, 2, 18),
        ("agent_max_cost_usd", 0.000001, 2, 3, "0.0000012"),
    ],
)
def test_each_budget_commits_the_stop_and_escalation(
    settings: Settings,
    api: Engine,
    setting: str,
    limit: int | float,
    completed_before_stop: int,
    recorded_count: int,
    used: int | str,
) -> None:
    settings = settings.model_copy(update={setting: limit})
    limit_name = setting.removeprefix("agent_")
    summary = "Order counts collected. Payment reconciliation is pending."
    incident_id = _incident(api)
    provider = FixtureProvider()
    with agent_recorder(settings) as recorder:
        run_id = recorder.start("rca", REQUEST.model, incident_id=incident_id)
        for _ in range(completed_before_stop):
            recorder.complete(run_id, provider, REQUEST)
        with pytest.raises(BudgetExceededError) as first:
            recorder.complete(run_id, provider, REQUEST, partial_summary=summary)
    with (
        agent_recorder(settings) as recorder,
        pytest.raises(BudgetExceededError) as repeated,
    ):
        recorder.complete(run_id, provider, REQUEST)

    assert len(provider.requests) == recorded_count
    assert first.value.context == repeated.value.context
    assert first.value.context["limit"] == limit_name
    assert first.value.context["used"] == used
    with Session(api) as session:
        run = session.get_one(AgentRun, run_id)
        assert run.error == run.outcome == "budget_exceeded"
        assert run.finished_at is not None
        assert (run.step_count, run.input_tokens, run.output_tokens) == (
            recorded_count,
            7 * recorded_count,
            2 * recorded_count,
        )
        assert run.cost_usd == recorded_count * Decimal("0.0000004")
        assert len(_steps(session, run_id)) == recorded_count
        assert run.result is not None
        assert run.result["summary"] == summary
        assert session.get_one(Incident, incident_id).status == "escalated"
        event = session.scalars(
            select(IncidentEvent).where(IncidentEvent.incident_id == incident_id)
        ).one()
        assert (event.actor_type, event.from_status, event.to_status) == (
            "system",
            "investigating",
            "escalated",
        )
        assert event.payload == {
            "reason": "budget_exceeded",
            "agent_run_id": str(run_id),
            "summary": summary,
            "budget": run.result["budget"],
        }
        assert session.scalars(
            select(DomainEventRecord).where(
                DomainEventRecord.name == "incident.status_changed",
                DomainEventRecord.payload["incident_id"].as_string() == str(incident_id),
            )
        ).one()


def test_concurrent_steps_cannot_cross_the_step_budget(settings: Settings, api: Engine) -> None:
    settings = settings.model_copy(update={"agent_max_steps": 1})
    ready = Barrier(2)
    provider = FixtureProvider()
    with agent_recorder(settings) as recorder:
        run_id = recorder.start("sql", REQUEST.model)

        def try_step() -> str:
            ready.wait(timeout=10)
            try:
                recorder.complete(run_id, provider, REQUEST)
            except BudgetExceededError as exc:
                return exc.code
            return "recorded"

        with ThreadPoolExecutor(max_workers=2) as pool:
            steps = [pool.submit(try_step) for _ in range(2)]
            assert sorted(step.result(timeout=10) for step in steps) == [
                "budget_exceeded",
                "recorded",
            ]

    assert provider.requests == [REQUEST]
    with Session(api) as session:
        run = session.get_one(AgentRun, run_id)
        assert run.outcome == "budget_exceeded"
        assert len(_steps(session, run_id)) == 1


def test_records_safe_errors_and_keeps_the_run_available_for_retry(
    settings: Settings, api: Engine
) -> None:
    call = ToolCall(id="toolu_bad", name="missing_tool", arguments={})
    with agent_recorder(settings) as recorder, agent_tools(settings) as tools:
        with pytest.raises(NotFoundError, match="incident not found"):
            recorder.start("rca", REQUEST.model, incident_id=new_id())
        with pytest.raises(NotFoundError, match="agent run not found"):
            recorder.finish(new_id(), "failed")
        run_id = recorder.start("triage", REQUEST.model)
        with pytest.raises(NotFoundError, match="tool not found"):
            recorder.call_tool(run_id, tools, call)
        with (
            pytest.raises(RuntimeError, match="private diagnostic"),
            recorder.step(run_id, "reason", {"request": "fixture"}),
        ):
            raise RuntimeError("private diagnostic")
        recorder.complete(run_id, FixtureProvider(), REQUEST)
        recorder.finish(run_id, "failed", error="investigation_failed")

    with Session(api) as session:
        run = session.get_one(AgentRun, run_id)
        assert run.outcome == "failed"
        assert run.error == "investigation_failed"
        tool_error, operation_error, successful_retry = _steps(session, run_id)
        assert tool_error.name == call.name
        assert tool_error.step_type == operation_error.step_type == "error"
        assert tool_error.input == call.model_dump(mode="json")
        assert tool_error.output == {"code": "not_found"}
        assert operation_error.output == {"code": "operation_failed"}
        assert successful_retry.step_type == "reason"


def test_zero_budget_stops_before_work_and_preserves_a_resolved_incident(
    settings: Settings, api: Engine
) -> None:
    settings = settings.model_copy(update={"agent_max_cost_usd": 0.0})
    incident_id = _incident(api, "resolved")
    provider = FixtureProvider()
    with agent_recorder(settings) as recorder:
        run_id = recorder.start("rca", REQUEST.model, incident_id=incident_id)
        with pytest.raises(BudgetExceededError):
            recorder.complete(run_id, provider, REQUEST)

    assert provider.requests == []
    with Session(api) as session:
        run = session.get_one(AgentRun, run_id)
        assert run.outcome == "budget_exceeded"
        assert _steps(session, run_id) == []
        assert session.get_one(Incident, incident_id).status == "resolved"
        assert (
            session.scalar(select(IncidentEvent).where(IncidentEvent.incident_id == incident_id))
            is None
        )
