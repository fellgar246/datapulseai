import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.events import (
    EventBus,
    anomaly_detected_event,
    check_failed_event,
    incident_opened_event,
    incident_status_changed_event,
    pipeline_run_completed_event,
    plan_decision_event,
    plan_executed_event,
    plan_proposed_event,
    publish_pipeline_run_completed,
)
from datapulse_core.ids import new_id
from datapulse_core.queue.redis import TASK_STREAM, RedisTaskQueue
from datapulse_core.testing import InlineTaskQueue, InMemoryNotifier

pytestmark = pytest.mark.unit


def test_bus_delivers_all_documented_payloads_to_each_notifier() -> None:
    run, check, rule, anomaly, incident, plan = (new_id() for _ in range(6))
    dataset = "raw.orders"
    first, second = InMemoryNotifier(), InMemoryNotifier()
    bus = EventBus([first, second])
    events = [
        pipeline_run_completed_event(
            pipeline_run_id=run, dataset=dataset, tick=None, status="succeeded"
        ),
        check_failed_event(check_result_id=check, rule_id=rule, dataset=dataset, severity="medium"),
        anomaly_detected_event(anomaly_id=anomaly, dataset=dataset, kind="volume", score=5.5),
        incident_opened_event(incident_id=incident, severity="high", candidate_root=dataset),
        incident_status_changed_event(
            incident_id=incident, previous="open", target="triaging", actor="triage"
        ),
        plan_proposed_event(plan_id=plan, incident_id=incident, risk="high"),
        plan_decision_event(plan_id=plan, approved=True, actor="reviewer"),
        plan_decision_event(
            plan_id=plan, approved=False, actor="reviewer", comment="Review dry run"
        ),
        plan_executed_event(plan_id=plan, outcome="rolled_back"),
    ]
    for event in events:
        bus.publish(event)
    assert first.events == second.events == events
    assert {event.name: event.payload for event in first.events} == {
        "pipeline_run.completed": {
            "pipeline_run_id": str(run),
            "dataset": dataset,
            "tick": None,
            "status": "succeeded",
        },
        "check.failed": {
            "check_result_id": str(check),
            "rule_id": str(rule),
            "dataset": dataset,
            "severity": "medium",
        },
        "anomaly.detected": {
            "anomaly_id": str(anomaly),
            "dataset": dataset,
            "kind": "volume",
            "score": 5.5,
        },
        "incident.opened": {
            "incident_id": str(incident),
            "severity": "high",
            "candidate_root": dataset,
        },
        "incident.status_changed": {
            "incident_id": str(incident),
            "from": "open",
            "to": "triaging",
            "actor": "triage",
        },
        "plan.proposed": {"plan_id": str(plan), "incident_id": str(incident), "risk": "high"},
        "plan.approved": {"plan_id": str(plan), "actor": "reviewer"},
        "plan.rejected": {"plan_id": str(plan), "actor": "reviewer", "comment": "Review dry run"},
        "plan.executed": {"plan_id": str(plan), "outcome": "rolled_back"},
    }


def test_completion_event_uses_the_task_queue() -> None:
    queue = InlineTaskQueue(require_handlers=False)
    run_id = new_id()
    task_id = asyncio.run(
        publish_pipeline_run_completed(
            queue, pipeline_run_id=run_id, dataset="raw.orders", tick=12, status="failed"
        )
    )
    task = queue.enqueued[0]
    assert task.task_id == task_id
    assert task.name == "pipeline_run.completed"
    assert task.payload == {
        "pipeline_run_id": str(run_id),
        "dataset": "raw.orders",
        "tick": 12,
        "status": "failed",
    }


def test_redis_queue_writes_json_and_surfaces_connection_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = AsyncMock()
    redis.xadd.return_value = "5-1"
    monkeypatch.setattr(Redis, "from_url", lambda *args, **kwargs: redis)
    queue = RedisTaskQueue("redis://localhost:6379/0")
    payload = {"pipeline_run_id": str(new_id()), "tick": None}

    assert asyncio.run(queue.enqueue("pipeline_run.completed", payload)) == "5-1"
    stream, fields = redis.xadd.await_args.args
    assert stream == TASK_STREAM
    assert fields["task_name"] == "pipeline_run.completed"
    assert json.loads(fields["payload"]) == payload

    redis.xadd.side_effect = RedisConnectionError("unavailable")
    with pytest.raises(DependencyUnavailableError, match="could not enqueue"):
        asyncio.run(queue.enqueue("pipeline_run.completed", payload))
