from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import inf, nan
from uuid import UUID

import pytest

from datapulse_anomaly.detectors.segments import detect_segment_volume
from datapulse_profiling.repository import ProfilePoint
from datapulse_profiling.segments import segment_key

pytestmark = pytest.mark.unit

START = datetime(2026, 1, 5, tzinfo=UTC)
COUNTRY = segment_key("country", "BR")


def _point(tick: int, value: float | None) -> ProfilePoint:
    return ProfilePoint(START + timedelta(hours=tick), tick, value, UUID(int=tick))


def test_disappearance_is_detected_even_when_total_falls_less_than_ten_percent() -> None:
    totals = [_point(tick, 100.0) for tick in (1, 2, 3)]
    counts = [_point(1, 5.0), _point(2, 6.0), _point(3, 7.0)]
    current = _point(4, 94.0)

    detection = detect_segment_volume(current, totals, counts, segment=COUNTRY)

    assert detection is not None
    assert (detection.kind, detection.detector, detection.column_name) == (
        "segment_volume",
        "segment_median",
        "country",
    )
    assert (detection.score, detection.threshold) == (1.0, 0.5)
    assert detection.reference_window == {
        "start": totals[0].measured_at.isoformat(),
        "end": totals[-1].measured_at.isoformat(),
        "count": 3,
        "segment": COUNTRY,
        "observed": 0.0,
        "median": 6.0,
        "observed_total": 94.0,
    }
    assert "country=BR volume fell to 0 rows" in detection.explanation


def test_compares_prior_runs_by_id_and_decodes_the_dimension() -> None:
    current = _point(5, 100.0)
    prior = replace(_point(4, 100.0), measured_at=current.measured_at)
    totals = [current, _point(6, 100.0), prior, _point(3, 100.0), _point(2, 100.0)]
    counts = [_point(2, 100.0), _point(3, 20.0), _point(4, 20.0), _point(5, 10.0)]
    segment = segment_key("market region", "north=central")

    detection = detect_segment_volume(current, totals, counts, segment=segment, window_size=3)

    assert detection is not None
    assert detection.column_name == "market region"
    assert detection.score == 0.5
    assert detection.reference_window["segment"] == segment
    assert detection.reference_window["end"] == current.measured_at.isoformat()
    assert "market region=north=central" in detection.explanation


def test_sparse_segment_does_not_have_a_positive_baseline() -> None:
    totals = [_point(tick, 100.0) for tick in range(4)]
    counts = [_point(0, 80.0)]

    assert detect_segment_volume(_point(4, 100.0), totals, counts, segment=COUNTRY) is None


def test_ignores_a_drop_below_the_threshold() -> None:
    totals = [_point(tick, 100.0) for tick in (1, 2, 3)]
    counts = [_point(1, 8.0), _point(2, 8.0), _point(3, 8.0), _point(4, 6.0)]
    assert detect_segment_volume(_point(4, 100.0), totals, counts, segment=COUNTRY) is None


@pytest.mark.parametrize("invalid", [None, -1.0, 101.0, nan])
def test_invalid_segment_metrics_are_excluded_instead_of_imputed(invalid: float | None) -> None:
    totals = [_point(tick, 100.0) for tick in (1, 2, 3)]
    counts = [_point(1, 8.0), _point(2, 8.0), _point(3, invalid)]
    current = _point(4, 100.0)
    assert detect_segment_volume(current, totals, counts, segment=COUNTRY) is None
    assert (
        detect_segment_volume(current, totals, [*counts, _point(4, invalid)], segment=COUNTRY)
        is None
    )


@pytest.mark.parametrize("invalid", [None, -1.0, inf, nan])
def test_invalid_current_total_cannot_imply_a_missing_segment(invalid: float | None) -> None:
    totals = [_point(tick, 100.0) for tick in (1, 2, 3)]
    counts = [_point(tick, 8.0) for tick in (1, 2, 3)]
    assert detect_segment_volume(_point(4, invalid), totals, counts, segment=COUNTRY) is None


@pytest.mark.parametrize(
    ("segment", "window_size", "threshold", "message"),
    [
        ("country", 24, 0.5, "segment must be a key from segment_key"),
        ("=BR", 24, 0.5, "segment must be a key from segment_key"),
        (COUNTRY, 2, 0.5, "window_size must be at least 3"),
        (COUNTRY, 24, 0.0, "threshold must be greater than 0 and at most 1"),
        (COUNTRY, 24, 2.0, "threshold must be greater than 0 and at most 1"),
    ],
)
def test_validates_segment_parameters(
    segment: str, window_size: int, threshold: float, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        detect_segment_volume(
            _point(4, 100.0), [], [], segment=segment, window_size=window_size, threshold=threshold
        )
