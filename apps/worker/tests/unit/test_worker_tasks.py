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
from datapulse_core.models import EvidenceItem, RootCauseHypothesis
from datapulse_core.queue.arq import INVESTIGATE_INCIDENT_TASK, TRIAGE_INCIDENT_TASK
from datapulse_core.settings import Settings
from datapulse_simulator.cli import app as datapulse_cli
from datapulse_worker import cli as worker_cli
from datapulse_worker import tasks as worker_tasks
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
