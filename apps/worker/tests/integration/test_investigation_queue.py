"""Verify Redis job recovery and acknowledgments across real consumers."""

import asyncio
import os

import pytest
from redis.asyncio import Redis

from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.ids import new_id
from datapulse_core.queue.arq import TRIAGE_INCIDENT_TASK, ArqTaskQueue
from datapulse_core.settings import Settings
from datapulse_worker import main as worker

pytestmark = pytest.mark.integration


def test_interrupted_job_is_retried_and_acknowledged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = os.environ.get("DATAPULSE_TEST_REDIS_URL")
    if url is None:
        pytest.skip("DATAPULSE_TEST_REDIS_URL is required for Redis integration")
    stream = f"datapulse:test-investigations:{new_id()}"
    producer = ArqTaskQueue(url, queue_name=stream, claim_idle_ms=50)
    retry = ArqTaskQueue(url, queue_name=stream, claim_idle_ms=50)
    job_id = str(new_id())
    settings = Settings.model_validate(
        {
            "env": "ci",
            "db_url": "postgresql+psycopg://user@localhost/datapulse",
            "db_pipeline_url": "postgresql+psycopg://user@localhost/datapulse",
            "db_agent_url": "postgresql+psycopg://user@localhost/datapulse",
            "db_executor_url": "postgresql+psycopg://user@localhost/datapulse",
            "jwt_secret": "fixture-value",
            "redis_url": url,
            "llm_mode": "replay",
        }
    )
    payload = {"incident_id": str(new_id())}
    invocations: list[str] = []

    async def dispatch(*args: object, job_id: str) -> dict[str, str]:
        invocations.append(job_id)
        if len(invocations) == 1:
            raise DependencyUnavailableError("simulated outage")
        return {"result": "succeeded"}

    monkeypatch.setattr(worker, "dispatch_task", dispatch)

    async def run() -> None:
        async with Redis.from_url(url, decode_responses=True) as client:
            try:
                await producer.enqueue_once(TRIAGE_INCIDENT_TASK, payload, job_id)
                await producer.enqueue_once(TRIAGE_INCIDENT_TASK, payload, job_id)
                pending = await producer.dequeue(timeout_s=0)
                assert pending is not None
                assert pending.task_id == job_id
                assert await producer.renew(pending)
                await asyncio.sleep(0.08)

                with pytest.raises(DependencyUnavailableError, match="simulated outage"):
                    await worker.InvestigationWorker(settings, retry).run_once(timeout_s=0)
                assert await producer.acknowledge(pending) is False
                await asyncio.sleep(0.08)
                assert await worker.InvestigationWorker(settings, producer).run_once(
                    timeout_s=0
                ) == {"result": "succeeded"}
                assert await retry.dequeue(timeout_s=0) is None
                assert invocations == [job_id, job_id]
            finally:
                await client.delete(stream, f"{stream}:published")

    asyncio.run(run())
