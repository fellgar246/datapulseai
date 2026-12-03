"""Helpers shared by the source connectors."""

from collections.abc import Callable
from datetime import UTC, datetime

Now = Callable[[], datetime]
"""Returns the current time; injected so tests can pin `RecordBatch.extracted_at`."""

DEFAULT_BATCH_SIZE = 1_000


def utc_now() -> datetime:
    return datetime.now(UTC)


def check_batch_size(batch_size: int) -> int:
    if batch_size < 1:
        raise ValueError(f"batch_size must be at least 1, got {batch_size}")
    return batch_size


def part_id(batch_id: str, *parts: str | int) -> str:
    """Return the ID of one part of a batch, for example `run-7-00002`.

    One `extract()` call can yield several record batches; each gets the caller's
    batch ID followed by what identifies the part, so the IDs stay stable when the
    same extraction is repeated.
    """
    suffix = "-".join(f"{p:05d}" if isinstance(p, int) else p for p in parts)
    return f"{batch_id}-{suffix}"
