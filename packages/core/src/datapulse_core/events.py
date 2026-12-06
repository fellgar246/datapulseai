"""Publish pipeline events through the platform task queue."""

from typing import Literal
from uuid import UUID

from datapulse_core.interfaces import TaskQueue
from datapulse_core.models import AnomalyKind, Severity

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


async def publish_check_failed(
    queue: TaskQueue, *, check_result_id: UUID, rule_id: UUID, dataset: str, severity: Severity
) -> str:
    """Enqueue a failed check. Consumers can deduplicate by check result ID."""
    return await queue.enqueue(
        "check.failed",
        {
            "check_result_id": str(check_result_id),
            "rule_id": str(rule_id),
            "dataset": dataset,
            "severity": severity,
        },
    )


async def publish_anomaly_detected(
    queue: TaskQueue, *, anomaly_id: UUID, dataset: str, kind: AnomalyKind, score: float
) -> str:
    """Enqueue a new episode. Consumers can deduplicate by anomaly ID."""
    return await queue.enqueue(
        "anomaly.detected",
        {"anomaly_id": str(anomaly_id), "dataset": dataset, "kind": kind, "score": score},
    )
