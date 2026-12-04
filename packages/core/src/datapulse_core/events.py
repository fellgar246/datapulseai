"""Publish pipeline events through the platform task queue."""

from typing import Literal
from uuid import UUID

from datapulse_core.interfaces import TaskQueue

type CompletionStatus = Literal["succeeded", "failed"]


async def publish_pipeline_run_completed(
    queue: TaskQueue,
    *,
    pipeline_run_id: UUID,
    dataset: str,
    tick: int | None,
    status: CompletionStatus,
) -> str:
    """Enqueue a completed materialization. The run ID identifies retries to consumers."""
    return await queue.enqueue(
        "pipeline_run.completed",
        {
            "pipeline_run_id": str(pipeline_run_id),
            "dataset": dataset,
            "tick": tick,
            "status": status,
        },
    )
