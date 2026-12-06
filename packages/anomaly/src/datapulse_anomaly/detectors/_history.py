"""Select prior profile observations in the repository's measurement order."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from datapulse_profiling.repository import ProfilePoint


def preceding_points(
    current: ProfilePoint, history: Sequence[ProfilePoint], window_size: int
) -> list[ProfilePoint]:
    cutoff = _order(current)
    return sorted((point for point in history if _order(point) < cutoff), key=_order)[-window_size:]


def _order(point: ProfilePoint) -> tuple[datetime, UUID]:
    return point.measured_at, point.pipeline_run_id
