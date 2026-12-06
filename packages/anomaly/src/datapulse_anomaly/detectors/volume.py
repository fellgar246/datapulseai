"""Detect volume anomalies with STL and a robust residual z-score."""

from collections.abc import Sequence
from math import isfinite, sqrt
from statistics import median
from typing import Protocol, TypeGuard, cast

from statsmodels.tsa.seasonal import (  # pyright: ignore[reportMissingTypeStubs]
    STL,  # pyright: ignore[reportUnknownVariableType]
)

from datapulse_anomaly.detectors import Detection
from datapulse_anomaly.detectors.robust_z import mad_z_score, median_and_mad
from datapulse_profiling.repository import ProfilePoint

_MIN_REFERENCE_PERIODS = 3
_SEASONAL_HISTORY_PERIODS = 7
_COUNT_OFFSET = 3 / 8


class _STLResult(Protocol):
    """The fitted arrays returned by statsmodels for a list of observations."""

    trend: Sequence[float]
    seasonal: Sequence[float]
    resid: Sequence[float]


def detect_volume(
    current: ProfilePoint,
    history: Sequence[ProfilePoint],
    *,
    period: int = 24,
    window_size: int = 14 * 24,
    threshold: float = 4.5,
) -> Detection | None:
    """Score a tick's row count against the contiguous history available before it."""
    if period < 2:
        raise ValueError("period must be at least 2 ticks")
    minimum_points = _MIN_REFERENCE_PERIODS * period
    if window_size < minimum_points:
        raise ValueError(f"window_size must be at least {minimum_points} ticks")
    if not isfinite(threshold) or threshold <= 0:
        raise ValueError("threshold must be finite and positive")
    observed = current.value
    if not _valid_count(observed):
        return None

    reference = _reference_points(current, history, window_size)
    if len(reference) < minimum_points:
        return None

    # Stabilize count variance so high-volume hours do not dominate the residuals.
    counts = [_transform(cast(float, point.value)) for point in reference]
    fit = cast(
        _STLResult,
        STL(counts, period=period, seasonal=13, seasonal_deg=0, robust=True).fit(),  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    )
    level = median(fit.trend[-period:])
    seasonal = median(fit.seasonal[-period::-period][:_SEASONAL_HISTORY_PERIODS])
    predicted = max(_transform(0), float(level + seasonal))
    expected = max(0.0, (predicted / 2) ** 2 - _COUNT_OFFSET)
    residual = _transform(observed) - predicted
    center, mad = median_and_mad([float(value) for value in fit.resid])
    # Under Poisson sampling the transformed standard deviation is about one.
    score = mad_z_score(abs(residual - center), mad, minimum_scale=1.0)
    if score < threshold:
        return None

    return Detection(
        kind="volume",
        detector="stl",
        column_name=None,
        score=score,
        threshold=threshold,
        reference_window={
            "start": reference[0].measured_at.isoformat(),
            "end": reference[-1].measured_at.isoformat(),
            "start_tick": reference[0].tick,
            "end_tick": reference[-1].tick,
            "count": len(reference),
            "period": period,
            "observed": observed,
            "expected": expected,
            "transformed_residual": residual,
            "residual_median": center,
            "residual_mad": mad,
        },
        explanation=f"Volume was {observed:g} rows against a seasonal expectation of "
        f"{expected:.3g} rows (robust z-score {score:.3g}).",
    )


def _transform(count: float) -> float:
    return 2 * sqrt(count + _COUNT_OFFSET)


def _valid_count(value: float | None) -> TypeGuard[float]:
    return value is not None and isfinite(value) and value >= 0


def _reference_points(
    current: ProfilePoint, history: Sequence[ProfilePoint], window_size: int
) -> list[ProfilePoint]:
    """Select the latest available measurement per tick in the contiguous trailing window."""
    tick = current.tick
    if tick is None:
        return []

    first_tick = max(0, tick - window_size)
    cutoff = (current.measured_at, current.pipeline_run_id)
    latest_by_tick: dict[int, ProfilePoint] = {}
    for point in sorted(history, key=lambda point: (point.measured_at, point.pipeline_run_id)):
        if (
            point.tick is not None
            and first_tick <= point.tick < tick
            and (point.measured_at, point.pipeline_run_id) < cutoff
        ):
            latest_by_tick[point.tick] = point

    reference: list[ProfilePoint] = []
    for previous_tick in range(tick - 1, first_tick - 1, -1):
        point = latest_by_tick.get(previous_tick)
        if point is None or not _valid_count(point.value):
            break
        reference.append(point)
    reference.reverse()
    return reference
