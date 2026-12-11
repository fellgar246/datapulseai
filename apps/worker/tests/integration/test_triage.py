"""Exercise the worker triage entry point against the real metadata store."""

import json
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from datapulse_agents.runtime.budget import BudgetExceededError
from datapulse_core.db.tables import (
    AgentRun,
    AgentStep,
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    IncidentEvent,
    PipelineRun,
    QualityRule,
)
from datapulse_core.errors import (
    DependencyUnavailableError,
    InvalidInputError,
    InvalidTransitionError,
    NotFoundError,
)
from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database
from datapulse_worker import triage as worker

pytestmark = pytest.mark.integration
JUSTIFICATION = "The signals support this decision."
PRIVATE_SAMPLE = "synthetic-private-value"


class FixtureProvider:
    def __init__(self, arguments: dict[str, Any], before_reply: Callable[[], None] | None = None):
        self.arguments = arguments
        self.requests: list[LLMRequest] = []
        self.before_reply = before_reply

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if self.before_reply is not None:
            self.before_reply()
        return LLMResponse(
            model=request.model,
            content="",
            tool_calls=[
                ToolCall(id="toolu_triage", name=request.tools[0].name, arguments=self.arguments)
            ],
            usage=LLMUsage(input_tokens=30, output_tokens=12),
            cost_usd=0.00004,
        )


@dataclass(frozen=True)
class Evidence:
    incident_id: UUID
    anomaly_id: UUID
    check_id: UUID
    dataset: str


@pytest.fixture
def api(migrated: Database) -> Generator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        yield engine
    finally:
        engine.dispose()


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
            "warehouse_path": tmp_path / "triage.duckdb",
            "llm_model_fast": "fixture-fast-model",
            "llm_mode": "replay",
        }
    )


def _incident(api: Engine, dataset: str, status: str = "open") -> UUID:
    with Session(api) as session, session.begin():
        row = Incident(
            status=status,
            severity="low",
            title="Order feed alerts",
            candidate_root_node=dataset,
            detected_at=datetime.now(UTC),
        )
        session.add(row)
        session.flush()
        return row.id


@pytest.fixture
def evidence(api: Engine) -> Evidence:
    name = f"triage_orders_{new_id().hex}"
    incident_id = _incident(api, f"raw.{name}")
    now = datetime.now(UTC)
    with Session(api) as session, session.begin():
        dataset = Dataset(node_id=f"raw.{name}", layer="raw", name=name)
        session.add(dataset)
        session.flush()
        run = PipelineRun(
            dataset_id=dataset.id,
            asset_key=dataset.node_id,
            external_run_id=name,
            started_at=now,
            status="succeeded",
        )
        rule = QualityRule(
            dataset_id=dataset.id,
            rule_key=f"{name}.unique",
            rule_type="unique",
            severity="high",
            origin="yaml",
            definition={},
        )
        session.add_all([run, rule])
        session.flush()
        anomaly = Anomaly(
            dataset_id=dataset.id,
            incident_id=incident_id,
            kind="volume",
            detector="fixture",
            score=7,
            threshold=4,
            severity="high",
            reference_window={},
            explanation="Volume is above the baseline.",
            first_run_id=run.id,
            last_run_id=run.id,
        )
        check = CheckResult(
            dataset_id=dataset.id,
            incident_id=incident_id,
            rule_id=rule.id,
            pipeline_run_id=run.id,
            status="failed",
            severity="high",
            observed_value=12,
            failing_rows=[{"email": PRIVATE_SAMPLE}],
        )
        session.add_all([anomaly, check])
        session.flush()
        return Evidence(incident_id, anomaly.id, check.id, dataset.node_id)


def _events(session: Session, incident_id: UUID) -> list[IncidentEvent]:
    return list(
        session.scalars(
            select(IncidentEvent)
            .where(IncidentEvent.incident_id == incident_id)
            .order_by(IncidentEvent.created_at, IncidentEvent.id)
        )
    )


def _runs(session: Session, incident_id: UUID) -> list[AgentRun]:
    return list(
        session.scalars(
            select(AgentRun)
            .where(AgentRun.incident_id == incident_id)
            .order_by(AgentRun.created_at, AgentRun.id)
        )
    )


@pytest.mark.parametrize(
    ("decision", "expected_state"), [("investigate", "investigating"), ("dismiss", "resolved")]
)
def test_applies_severity_and_records_a_decision_once(
    settings: Settings,
    api: Engine,
    evidence: Evidence,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
    expected_state: str,
) -> None:
    provider = FixtureProvider(
        {"decision": decision, "severity": "high", "justification": JUSTIFICATION}
    )
    monkeypatch.setattr(worker, "build_llm_provider", lambda _: provider)

    chosen = worker.triage_incident(settings, evidence.incident_id)
    assert worker.triage_incident(settings, evidence.incident_id) == chosen
    [request] = provider.requests
    assert request.model == settings.llm_model_fast
    [message] = request.messages
    assert isinstance(message.content, str)
    assert PRIVATE_SAMPLE not in message.content
    context = json.loads(message.content.splitlines()[1])
    assert {signal["source"] for signal in context["signals"]} == {"check", "anomaly"}
    assert {signal["value"] for signal in context["signals"]} == {7, 12}

    with Session(api) as session:
        incident = session.get_one(Incident, evidence.incident_id)
        assert (incident.status, incident.severity) == (expected_state, "high")
        opened, applied = _events(session, incident.id)
        assert (opened.from_status, opened.to_status) == ("open", "triaging")
        assert (applied.from_status, applied.to_status) == ("triaging", expected_state)
        assert applied.payload == chosen.model_dump(mode="json")
        [run] = _runs(session, incident.id)
        assert run.agent == "triage"
        assert run.model == settings.llm_model_fast
        assert run.outcome == "succeeded"
        assert run.result == applied.payload
        step = session.scalars(select(AgentStep).where(AgentStep.agent_run_id == run.id)).one()
        assert (step.input_tokens, step.output_tokens) == (30, 12)
        assert step.output is not None
        assert step.output["tool_calls"][0]["arguments"]["decision"] == decision


def test_merges_into_an_open_incident_and_retains_both_timelines(
    settings: Settings, api: Engine, evidence: Evidence, monkeypatch: pytest.MonkeyPatch
) -> None:
    target_id = _incident(api, evidence.dataset)
    provider = FixtureProvider(
        {
            "decision": "merge",
            "severity": "high",
            "merge_into": str(target_id),
            "justification": JUSTIFICATION,
        }
    )
    monkeypatch.setattr(worker, "build_llm_provider", lambda _: provider)

    assert worker.triage_incident(settings, evidence.incident_id).merge_into == target_id

    with Session(api) as session:
        source, target = (
            session.get_one(Incident, key) for key in (evidence.incident_id, target_id)
        )
        assert source.status == "resolved"
        assert source.resolved_at is not None
        assert (target.status, target.severity) == ("open", "high")
        assert session.get_one(Anomaly, evidence.anomaly_id).incident_id == target.id
        assert session.get_one(CheckResult, evidence.check_id).incident_id == target.id
        assert _events(session, source.id)[-1].payload["merge_into"] == str(target.id)
        [merged] = _events(session, target.id)
        assert merged.event_type == "incident.merged"
        assert merged.payload["merged_incident_id"] == str(source.id)


@pytest.mark.parametrize("target_state", ["missing", "self", "resolved", "closed_while_deciding"])
def test_rejects_unavailable_merge_targets_and_preserves_signals(
    settings: Settings,
    api: Engine,
    evidence: Evidence,
    monkeypatch: pytest.MonkeyPatch,
    target_state: str,
) -> None:
    if target_state == "missing":
        target_id = new_id()
    elif target_state == "self":
        target_id = evidence.incident_id
    else:
        status = "resolved" if target_state == "resolved" else "open"
        target_id = _incident(api, evidence.dataset, status)

    def close_target() -> None:
        with Session(api) as session, session.begin():
            session.get_one(Incident, target_id).status = "resolved"

    provider = FixtureProvider(
        {
            "decision": "merge",
            "severity": "high",
            "merge_into": str(target_id),
            "justification": JUSTIFICATION,
        },
        close_target if target_state == "closed_while_deciding" else None,
    )
    monkeypatch.setattr(worker, "build_llm_provider", lambda _: provider)

    with pytest.raises(InvalidInputError, match="another open incident"):
        worker.triage_incident(settings, evidence.incident_id)

    with Session(api) as session:
        incident = session.get_one(Incident, evidence.incident_id)
        assert (incident.status, incident.severity) == ("triaging", "low")
        assert session.get_one(Anomaly, evidence.anomaly_id).incident_id == incident.id
        assert session.get_one(CheckResult, evidence.check_id).incident_id == incident.id
        assert len(_events(session, incident.id)) == 1
        [run] = _runs(session, incident.id)
        assert (run.outcome, run.error, run.result) == ("failed", "invalid_input", None)


def test_retries_after_an_invalid_completion(
    settings: Settings, api: Engine, evidence: Evidence, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FixtureProvider({"decision": "dismiss", "justification": "No severity"})
    monkeypatch.setattr(worker, "build_llm_provider", lambda _: provider)
    with pytest.raises(DependencyUnavailableError, match="invalid triage decision"):
        worker.triage_incident(settings, evidence.incident_id)

    provider.arguments = {
        "decision": "investigate",
        "severity": "medium",
        "justification": JUSTIFICATION,
    }
    worker.triage_incident(settings, evidence.incident_id)
    with Session(api) as session:
        assert [run.outcome for run in _runs(session, evidence.incident_id)] == [
            "failed",
            "succeeded",
        ]
        assert [event.to_status for event in _events(session, evidence.incident_id)] == [
            "triaging",
            "investigating",
        ]


def test_refuses_ineligible_incidents_and_honors_the_budget(
    settings: Settings, api: Engine, evidence: Evidence, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FixtureProvider({})
    monkeypatch.setattr(worker, "build_llm_provider", lambda _: provider)
    with pytest.raises(NotFoundError, match="incident not found"):
        worker.triage_incident(settings, new_id())
    with pytest.raises(InvalidTransitionError, match="not awaiting a triage decision"):
        worker.triage_incident(settings, _incident(api, evidence.dataset, "resolved"))
    with pytest.raises(BudgetExceededError):
        worker.triage_incident(
            settings.model_copy(update={"agent_max_cost_usd": 0.0}), evidence.incident_id
        )

    assert provider.requests == []
    with Session(api) as session:
        [run] = _runs(session, evidence.incident_id)
        assert run.outcome == "budget_exceeded"
