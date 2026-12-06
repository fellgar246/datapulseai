"""Detect changes in null rate or distinct count against recent profile history."""

from collections.abc import Sequence
from math import isfinite
from statistics import median
from typing import Literal

from datapulse_anomaly.detectors import Detection
from datapulse_core.models import AnomalyKind
from datapulse_profiling.repository import ProfilePoint

type ProfileMetric = Literal["null_pct", "distinct_count"]

_KINDS: dict[ProfileMetric, AnomalyKind] = {
    "null_pct": "null_rate",
    "distinct_count": "distinct_count",
}
_NORMAL_MAD_SCALE = 0.6744897501960817
_MIN_REFERENCE_POINTS = 3


def median_and_mad(values: Sequence[float]) -> tuple[float, float]:
    """Return the center and median absolute deviation of a nonempty sample."""
    center = median(values)
    return center, median(abs(value - center) for value in values)


def mad_z_score(deviation: float, mad: float, *, minimum_scale: float = 0.0) -> float:
    """Scale an absolute deviation using MAD and an optional dispersion floor."""
    return deviation / max(mad / _NORMAL_MAD_SCALE, minimum_scale)


def detect_robust_z(
    current: ProfilePoint,
    history: Sequence[ProfilePoint],
    *,
    column: str,
    metric: ProfileMetric,
    window_size: int = 24,
    threshold: float = 3.0,
) -> Detection | None:
    """Compare a column metric to the latest preceding profile points for that series."""
    if window_size < _MIN_REFERENCE_POINTS:
        raise ValueError(f"window_size must be at least {_MIN_REFERENCE_POINTS}")
    if not isfinite(threshold) or threshold <= 0:
        raise ValueError("threshold must be finite and positive")
    observed = current.value
    if observed is None or not isfinite(observed):
        return None

    cutoff = (current.measured_at, current.pipeline_run_id)
    previous = sorted(
        (point for point in history if (point.measured_at, point.pipeline_run_id) < cutoff),
        key=lambda point: (point.measured_at, point.pipeline_run_id),
    )[-window_size:]
    reference = [
        (point, value)
        for point in previous
        if (value := point.value) is not None and isfinite(value)
    ]
    if len(reference) < _MIN_REFERENCE_POINTS:
        return None

    center, mad = median_and_mad([value for _, value in reference])
    deviation = abs(observed - center)
    if not mad:
        if not deviation:
            return None
        score = threshold
        reason = "the reference MAD is zero"
    else:
        score = mad_z_score(deviation, mad)
        if score < threshold:
            return None
        reason = f"robust z-score {score:.3g}, threshold {threshold:.3g}"

    return Detection(
        kind=_KINDS[metric],
        detector="robust_z",
        column_name=column,
        score=score,
        threshold=threshold,
        reference_window={
            "start": reference[0][0].measured_at.isoformat(),
            "end": reference[-1][0].measured_at.isoformat(),
            "count": len(reference),
            "metric": metric,
            "observed": observed,
            "median": center,
            "mad": mad,
        },
        explanation=f"{column} {metric} was {observed:g} versus a median of {center:g} ({reason}).",
    )
