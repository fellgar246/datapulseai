from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import inf, nan
from uuid import UUID

import pytest

from datapulse_anomaly.detectors.volume import _reference_points, detect_volume
from datapulse_profiling.repository import ProfilePoint
from datapulse_simulator.generators import generate_customers, generate_orders, generate_products

pytestmark = pytest.mark.unit

START = datetime(2026, 1, 5, tzinfo=UTC)
SEED = 42
HOURS_PER_DAY = 24
BASELINE_TICKS = 14 * HOURS_PER_DAY
MONITORING_TICKS = 7 * HOURS_PER_DAY


def _point(tick: int, value: float | None) -> ProfilePoint:
    return ProfilePoint(START + timedelta(hours=tick + 1), tick, value, UUID(int=tick))


@pytest.fixture(scope="module")
def simulated_points() -> list[ProfilePoint]:
    customers = generate_customers(seed=SEED, count=40, start=START)
    products = generate_products(seed=SEED, count=24, start=START)
    return [
        _point(
            tick,
            len(
                generate_orders(
                    seed=SEED,
                    tick=tick,
                    tick_start=START + timedelta(hours=tick),
                    customers=customers,
                    products=products,
                )
            ),
        )
        for tick in range(BASELINE_TICKS + MONITORING_TICKS)
    ]


def test_seven_simulated_days_without_faults_have_no_false_alarms(
    simulated_points: list[ProfilePoint],
) -> None:
    monitoring_week = simulated_points[BASELINE_TICKS:]
    assert len(monitoring_week) == MONITORING_TICKS
    for point in monitoring_week:
        assert detect_volume(point, simulated_points) is None, f"false alarm at tick {point.tick}"


def test_detects_a_forty_percent_drop_in_one_simulated_tick(
    simulated_points: list[ProfilePoint],
) -> None:
    # An evening peak in the monitoring week, with unmodified history on either side.
    tick = BASELINE_TICKS + 3 * HOURS_PER_DAY + 20
    point = simulated_points[tick]
    assert point.value is not None
    detection = detect_volume(replace(point, value=point.value * 0.6), simulated_points)

    assert detection is not None
    assert detection.kind == "volume"
    assert detection.detector == "stl"
    assert detection.column_name is None
    assert detection.score >= detection.threshold
    assert detection.reference_window["observed"] == 57.0
    assert detection.reference_window["count"] == BASELINE_TICKS
    assert detection.reference_window["start_tick"] == tick - BASELINE_TICKS
    assert detection.reference_window["end_tick"] == tick - 1
    assert detection.reference_window["expected"] == pytest.approx(point.value, rel=0.25)
    assert "seasonal expectation" in detection.explanation


def test_custom_season_follows_the_next_ticks_phase() -> None:
    cycle = [80.0, 175.0, 125.0, 40.0]
    history = [_point(tick, cycle[tick % len(cycle)]) for tick in range(13)]

    assert detect_volume(_point(13, 175.0), history, period=4, window_size=13) is None
    detection = detect_volume(_point(13, 105.0), history, period=4, window_size=13)

    assert detection is not None
    assert detection.reference_window["expected"] == pytest.approx(175.0)
    assert detection.reference_window["period"] == 4


def test_reference_respects_tick_order_retries_and_when_points_became_available() -> None:
    current = _point(5, 100.0)
    prior = _point(4, 90.0)
    retry = replace(prior, value=92.0, pipeline_run_id=UUID(int=10))
    late = replace(prior, measured_at=current.measured_at + timedelta(seconds=1), value=900.0)
    history = [
        retry,
        _point(2, 75.0),
        _point(3, 80.0),
        _point(1, 65.0),
        prior,
        late,
        replace(prior, tick=None),
        current,
        _point(6, 1000.0),
    ]

    assert _reference_points(current, history, window_size=3) == [
        _point(2, 75.0),
        _point(3, 80.0),
        retry,
    ]


@pytest.mark.parametrize("invalid", [None, nan, inf, -1.0])
def test_unusable_ticks_break_the_reference_window(invalid: float | None) -> None:
    history = [_point(1, 90.0), _point(2, invalid), _point(3, 100.0)]
    assert _reference_points(_point(4, 110.0), history, window_size=10) == [history[-1]]
    assert detect_volume(_point(4, invalid), history) is None


def test_missing_tick_breaks_the_reference_window() -> None:
    current = _point(3, 110.0)
    history = [_point(0, 95.0), _point(2, 100.0)]
    assert _reference_points(current, history, window_size=10) == [history[-1]]
    assert detect_volume(current, history) is None
    assert detect_volume(replace(current, tick=None), history) is None


@pytest.mark.parametrize(
    ("period", "window_size", "threshold", "message"),
    [
        (1, 24, 4.5, "period must be at least 2 ticks"),
        (24, 71, 4.5, "window_size must be at least 72 ticks"),
        (24, 72, nan, "threshold must be finite and positive"),
        (24, 72, 0.0, "threshold must be finite and positive"),
    ],
)
def test_volume_requires_a_valid_configuration(
    period: int, window_size: int, threshold: float, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        detect_volume(
            _point(0, 0.0), [], period=period, window_size=window_size, threshold=threshold
        )
