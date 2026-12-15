"""Unit tests for worker task dispatch and `datapulse incident investigate` CLI."""

import asyncio
import json
from collections.abc import Mapping
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from typer.testing import CliRunner

from datapulse_agents.rca import RCAResult
from datapulse_agents.triage import TriageDecision
from datapulse_core.errors import InvalidInputError, NotFoundError
from datapulse_core.ids import new_id
from datapulse_core.models import DryRunSummary, EvidenceItem, RootCauseHypothesis
from datapulse_core.queue.arq import (
    EXECUTE_PLAN_TASK,
    INVESTIGATE_INCIDENT_TASK,
    PROPOSE_REMEDIATION_TASK,
    TRIAGE_INCIDENT_TASK,
)
from datapulse_core.settings import Settings
from datapulse_simulator.cli import app as datapulse_cli
from datapulse_worker import cli as worker_cli
from datapulse_worker import tasks as worker_tasks
from datapulse_worker.execution import ExecutionReport
from datapulse_worker.remediation import RemediationEscalation, RemediationOutcome
from datapulse_worker.tasks import InvestigationReport, dispatch_task

pytestmark = pytest.mark.unit


class StubQueue:
    def __init__(self) -> None:
        self.enqueued: list[tuple[str, dict[str, Any]]] = []

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        self.enqueued.append((task_name, dict(payload)))
        return f"task-{len(self.enqueued)}"


def _settings() -> Settings:
    return Settings.model_validate(
        {
            "env": "ci",
            "db_url": "postgresql+psycopg://u:p@127.0.0.1:5432/db",
            "db_pipeline_url": "postgresql+psycopg://u:p@127.0.0.1:5432/db",
            "db_agent_url": "postgresql+psycopg://u:p@127.0.0.1:5432/db",
            "db_executor_url": "postgresql+psycopg://u:p@127.0.0.1:5432/db",
            "redis_url": "redis://127.0.0.1:6379/0",
            "jwt_secret": "test-secret",
        }
    )


def test_triage_task_enqueues_rca_only_when_investigate() -> None:
    inc_id = new_id()
    queue = StubQueue()
    settings = _settings()

    investigate = TriageDecision(
        severity="high", decision="investigate", justification="Real schema drift."
    )
    dismiss = TriageDecision(severity="low", decision="dismiss", justification="Benign spike.")

    with patch.object(worker_tasks, "triage_incident", return_value=investigate):
        result = asyncio.run(
            dispatch_task(settings, queue, TRIAGE_INCIDENT_TASK, {"incident_id": str(inc_id)})
        )
    assert result["next_task_id"] == "task-1"
    assert queue.enqueued == [(INVESTIGATE_INCIDENT_TASK, {"incident_id": str(inc_id)})]

    queue.enqueued.clear()
    with patch.object(worker_tasks, "triage_incident", return_value=dismiss):
        dismissed = asyncio.run(
            dispatch_task(settings, queue, TRIAGE_INCIDENT_TASK, {"incident_id": str(inc_id)})
        )
    assert dismissed["next_task_id"] is None
    assert queue.enqueued == []


def test_dispatch_task_rejects_unknown_name_and_bad_payload() -> None:
    queue = StubQueue()
    settings = _settings()

    with pytest.raises(NotFoundError):
        asyncio.run(dispatch_task(settings, queue, "unknown_task", {}))

    with pytest.raises(InvalidInputError):
        asyncio.run(dispatch_task(settings, queue, TRIAGE_INCIDENT_TASK, {"incident_id": "bad"}))


def test_cli_incident_investigate_prints_hypothesis_and_supports_json() -> None:
    inc_id: UUID = new_id()
    run_id: UUID = new_id()
    report = InvestigationReport(
        incident_id=inc_id,
        triage=TriageDecision(
            severity="high", decision="investigate", justification="Schema drift detected."
        ),
        rca=RCAResult(
            incident_id=inc_id,
            run_id=run_id,
            outcome="accepted",
            hypothesis=RootCauseHypothesis(
                root_node="source.orders",
                category="schema_change",
                explanation="Column amount renamed to amount_cents.",
                evidence=[
                    EvidenceItem(
                        kind="query",
                        summary="NULL amounts",
                        query="SELECT count(*) FROM raw.orders",
                        result_digest="abc",
                        valid=True,
                    ),
                    EvidenceItem(
                        kind="lineage",
                        summary="source.orders -> raw.orders",
                        valid=True,
                    ),
                ],
                confidence=0.92,
            ),
        ),
    )

    runner = CliRunner()
    with patch.object(worker_cli, "run_investigation", return_value=report):
        plain = runner.invoke(
            datapulse_cli, ["incident", "investigate", str(inc_id)], obj=_settings()
        )
        as_json = runner.invoke(
            datapulse_cli, ["incident", "investigate", str(inc_id), "--json"], obj=_settings()
        )

    assert plain.exit_code == 0, plain.output
    assert "source.orders" in plain.output
    assert "schema_change" in plain.output
    assert "[query | valid]" in plain.output

    assert as_json.exit_code == 0, as_json.output
    parsed = json.loads(as_json.output)
    assert parsed["rca"]["hypothesis"]["root_node"] == "source.orders"


def _rca_result(incident_id: UUID, outcome: str) -> RCAResult:
    return RCAResult.model_validate(
        {
            "incident_id": incident_id,
            "run_id": new_id(),
            "outcome": outcome,
            "escalation_reason": "unverified_hypothesis" if outcome == "escalated" else None,
        }
    )


@pytest.mark.parametrize(("outcome", "enqueued"), [("accepted", True), ("escalated", False)])
def test_investigate_task_enqueues_remediation_only_for_accepted_hypotheses(
    outcome: str, enqueued: bool
) -> None:
    inc_id = new_id()
    queue = StubQueue()
    with (
        patch.object(worker_tasks, "_ensure_investigating_if_reopenable"),
        patch.object(
            worker_tasks, "investigate_incident", return_value=_rca_result(inc_id, outcome)
        ),
    ):
        result = asyncio.run(
            dispatch_task(
                _settings(), queue, INVESTIGATE_INCIDENT_TASK, {"incident_id": str(inc_id)}
            )
        )

    expected = [(PROPOSE_REMEDIATION_TASK, {"incident_id": str(inc_id)})] if enqueued else []
    assert queue.enqueued == expected
    assert result["next_task_id"] == ("task-1" if enqueued else None)
    assert result["outcome"] == outcome


def test_remediation_task_reports_the_plan_and_its_dry_run() -> None:
    inc_id, plan_id = new_id(), new_id()
    dry_run = DryRunSummary(
        passed=False,
        rows_affected=0,
        failing_checks_before=0,
        failing_checks_after=0,
        error="invalid SQL statement in remediation plan",
    )
    outcome = RemediationOutcome(
        incident_id=inc_id,
        plan_id=plan_id,
        plan_number=3,
        action="sql_patch",
        proposed=True,
        dry_run=dry_run,
    )
    with patch.object(worker_tasks, "propose_remediation", return_value=outcome) as propose:
        result = asyncio.run(
            dispatch_task(
                _settings(), StubQueue(), PROPOSE_REMEDIATION_TASK, {"incident_id": str(inc_id)}
            )
        )

    assert propose.call_args.args[1] == inc_id
    assert result["plan_id"] == str(plan_id)
    assert result["plan_number"] == 3
    assert result["dry_run"]["passed"] is False
    assert result["dry_run"]["error"] == "invalid SQL statement in remediation plan"


def test_remediation_task_reports_escalation() -> None:
    inc_id = new_id()
    escalation = RemediationEscalation(
        incident_id=inc_id, reason="remediation_invalid_sql", problems=("statement 1 ...",)
    )
    with patch.object(worker_tasks, "propose_remediation", return_value=escalation):
        result = asyncio.run(
            dispatch_task(
                _settings(), StubQueue(), PROPOSE_REMEDIATION_TASK, {"incident_id": str(inc_id)}
            )
        )
    assert result == {
        "incident_id": str(inc_id),
        "escalated": True,
        "reason": "remediation_invalid_sql",
        "problems": ["statement 1 ..."],
    }


def test_execute_plan_task_is_consumed_by_the_worker() -> None:
    plan_id, inc_id = new_id(), new_id()
    report = ExecutionReport(
        plan_id=plan_id,
        incident_id=inc_id,
        outcome="promoted",
        incident_status="resolved",
        failing_checks_after=0,
    )
    with patch.object(worker_tasks, "execute_remediation_plan", return_value=report) as execute:
        result = asyncio.run(
            dispatch_task(
                _settings(),
                StubQueue(),
                EXECUTE_PLAN_TASK,
                {"plan_id": str(plan_id), "incident_id": str(inc_id)},
            )
        )

    assert execute.call_args.args[1] == plan_id
    assert result["outcome"] == "promoted"
    assert result["incident_status"] == "resolved"


def test_execute_plan_task_requires_a_plan_id() -> None:
    with pytest.raises(InvalidInputError):
        asyncio.run(dispatch_task(_settings(), StubQueue(), EXECUTE_PLAN_TASK, {"plan_id": "x"}))
