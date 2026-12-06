from datetime import UTC, datetime, timedelta
from math import inf, nan
from uuid import UUID

import pytest

from datapulse_anomaly.detectors.robust_z import ProfileMetric, detect_robust_z
from datapulse_profiling.repository import ProfilePoint

pytestmark = pytest.mark.unit

START = datetime(2026, 1, 5, tzinfo=UTC)


def _point(tick: int, value: float | None) -> ProfilePoint:
    return ProfilePoint(START + timedelta(hours=tick), tick, value, UUID(int=tick))


@pytest.mark.parametrize(
    ("metric", "observed", "kind"),
    [("null_pct", 20.0, "null_rate"), ("distinct_count", 0.0, "distinct_count")],
)
def test_detects_a_five_mad_departure_despite_an_outlier_in_the_reference(
    metric: ProfileMetric, observed: float, kind: str
) -> None:
    values = [6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0, 100.0]
    history = [_point(tick, value) for tick, value in enumerate(values)]
    detection = detect_robust_z(_point(9, observed), history, column="amount", metric=metric)

    assert detection is not None
    assert detection.kind == kind
    assert detection.detector == "robust_z"
    assert detection.column_name == "amount"
    assert detection.score == pytest.approx(3.37244875098)
    assert detection.threshold == 3.0
    assert detection.reference_window == {
        "start": history[0].measured_at.isoformat(),
        "end": history[-1].measured_at.isoformat(),
        "count": 9,
        "metric": metric,
        "observed": observed,
        "median": 10.0,
        "mad": 2.0,
    }
    assert f"amount {metric} was {observed:g}" in detection.explanation


def test_rolling_window_uses_only_preceding_points_and_ignores_undefined_metrics() -> None:
    current = _point(7, 10.0)
    same_time = ProfilePoint(current.measured_at, 6, 3.0, UUID(int=6))
    history = [
        _point(0, 500.0),
        _point(3, 1.0),
        _point(4, inf),
        _point(5, 2.0),
        _point(6, None),
        same_time,
        current,
        _point(8, 50.0),
    ]
    detection = detect_robust_z(
        current, history[::-1], column="order_id", metric="distinct_count", window_size=5
    )

    assert detection is not None
    assert detection.reference_window["count"] == 3
    assert detection.reference_window["start"] == _point(3, 1.0).measured_at.isoformat()
    assert detection.reference_window["end"] == same_time.measured_at.isoformat()
    assert detection.reference_window["median"] == 2.0


def test_configurable_threshold_ignores_smaller_changes() -> None:
    history = [_point(0, 9.0), _point(1, 10.0), _point(2, 11.0)]
    assert (
        detect_robust_z(_point(3, 15.0), history, column="amount", metric="null_pct", threshold=4.0)
        is None
    )


def test_zero_mad_detects_change_with_a_finite_score() -> None:
    history = [_point(0, 0.0), _point(1, 0.0), _point(2, 0.0)]
    assert detect_robust_z(_point(3, 0.0), history, column="amount", metric="null_pct") is None
    detection = detect_robust_z(_point(3, 1.0), history, column="amount", metric="null_pct")

    assert detection is not None
    assert detection.score == detection.threshold
    assert detection.reference_window["mad"] == 0.0
    assert "reference MAD is zero" in detection.explanation


@pytest.mark.parametrize("value", [None, nan, inf])
def test_undefined_current_value_is_ignored(value: float | None) -> None:
    history = [_point(tick, 1.0) for tick in range(3)]
    assert detect_robust_z(_point(3, value), history, column="amount", metric="null_pct") is None


def test_insufficient_history_yields_no_detection() -> None:
    history = [_point(0, 1.0), _point(1, None), _point(2, 1.0)]
    assert detect_robust_z(_point(3, 10.0), history, column="amount", metric="null_pct") is None


@pytest.mark.parametrize("threshold", [0.0, -1.0, inf, nan])
def test_requires_a_positive_finite_threshold(threshold: float) -> None:
    with pytest.raises(ValueError, match="threshold must be finite and positive"):
        detect_robust_z(_point(0, 0.0), [], column="amount", metric="null_pct", threshold=threshold)


def test_window_must_have_room_for_a_reference_sample() -> None:
    with pytest.raises(ValueError, match="window_size must be at least 3"):
        detect_robust_z(_point(0, 0.0), [], column="amount", metric="null_pct", window_size=2)
