"""Detect isolated volume drops in a profiled segment."""

from collections.abc import Mapping, Sequence
from math import isfinite
from statistics import median
from urllib.parse import unquote
from uuid import UUID

from datapulse_anomaly.detectors import Detection
from datapulse_anomaly.detectors._history import preceding_points
from datapulse_profiling.repository import ProfilePoint

_MIN_REFERENCE_POINTS = 3


def detect_segment_volume(
    current_total: ProfilePoint,
    history_totals: Sequence[ProfilePoint],
    segment_points: Sequence[ProfilePoint],
    *,
    segment: str,
    window_size: int = 24,
    threshold: float = 0.5,
) -> Detection | None:
    """Compare a segment's count to its median over runs that profiled its dimension."""
    dimension, separator, _ = segment.partition("=")
    if not dimension or not separator:
        raise ValueError("segment must be a key from segment_key")
    if window_size < _MIN_REFERENCE_POINTS:
        raise ValueError(f"window_size must be at least {_MIN_REFERENCE_POINTS}")
    if not 0 < threshold <= 1:
        raise ValueError("threshold must be greater than 0 and at most 1")

    counts = {point.pipeline_run_id: point.value for point in segment_points}
    observed = _segment_count(current_total, counts)
    if observed is None:
        return None

    reference = [
        (point, count)
        for point in preceding_points(current_total, history_totals, window_size)
        if (count := _segment_count(point, counts)) is not None
    ]
    if len(reference) < _MIN_REFERENCE_POINTS:
        return None

    expected = median(count for _, count in reference)
    if expected == 0:
        return None
    drop = (expected - observed) / expected
    if drop < threshold:
        return None

    return Detection(
        kind="segment_volume",
        detector="segment_median",
        column_name=unquote(dimension),
        score=drop,
        threshold=threshold,
        reference_window={
            "start": reference[0][0].measured_at.isoformat(),
            "end": reference[-1][0].measured_at.isoformat(),
            "count": len(reference),
            "segment": segment,
            "observed": observed,
            "median": expected,
            "observed_total": current_total.value,
        },
        explanation=f"{unquote(segment)} volume fell to {observed:g} rows, "
        f"{drop:.0%} below its reference median of {expected:g} rows.",
    )


def _segment_count(total: ProfilePoint, counts: Mapping[UUID, float | None]) -> float | None:
    size = total.value
    count = counts.get(total.pipeline_run_id, 0.0)
    if size is None or not isfinite(size) or count is None or not 0 <= count <= size:
        return None
    return count
