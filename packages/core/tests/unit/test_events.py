import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.events import publish_pipeline_run_completed
from datapulse_core.ids import new_id
from datapulse_core.queue.redis import TASK_STREAM, RedisTaskQueue
from datapulse_core.testing import InlineTaskQueue

pytestmark = pytest.mark.unit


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
