from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import inf, isfinite, nan
from random import Random

import pytest

from datapulse_anomaly.detectors.distribution import NumericSample, detect_distribution

pytestmark = pytest.mark.unit


def test_twentyfold_amount_shift_exceeds_psi_threshold_and_passes_ks() -> None:
    rng = Random(42)
    baseline = [Decimal(rng.randrange(2000, 7000)) / 100 for _ in range(150)]
    observed = [Decimal(rng.randrange(2000, 7000)) / 100 * 20 for _ in range(80)]
    start = datetime(2026, 1, 5, tzinfo=UTC)
    end = start + timedelta(days=7)

    detection = detect_distribution(
        [*observed, None, Decimal("sNaN"), Decimal("1e500"), nan, inf],
        baseline,
        column="amount",
        reference_window=(start, end),
    )

    assert detection is not None
    assert (detection.kind, detection.detector, detection.column_name) == (
        "distribution",
        "psi_ks",
        "amount",
    )
    assert detection.score > detection.threshold == 0.25
    assert isfinite(detection.score)
    evidence = detection.reference_window.copy()
    pvalue = evidence.pop("ks_pvalue")
    assert isinstance(pvalue, float)
    assert 0 <= pvalue < 0.05
    assert evidence == {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "reference_count": 150,
        "observed_count": 80,
        "ks_statistic": 1.0,
        "ks_significance": 0.05,
    }
    assert "distribution of amount shifted" in detection.explanation


@pytest.mark.parametrize("current", [0.0, 40.0])
def test_detects_both_tails_of_a_constant_baseline(current: float) -> None:
    detection = detect_distribution([current] * 20, [20.0] * 30, column="amount")

    assert detection is not None
    assert detection.reference_window["start"] is None
    assert detection.reference_window["end"] is None
    assert detection.reference_window["ks_statistic"] == 1.0


def test_same_sample_in_a_different_order_is_not_a_shift() -> None:
    sample = [0.0, 1.0, 2.0, 3.0, 4.0] * 10
    assert detect_distribution(sample[::-1], sample, column="amount") is None


def test_requires_significant_ks_even_when_psi_exceeds_threshold() -> None:
    baseline = [0.0] * 10
    observed = [0.0] * 8 + [4.0] * 2
    assert detect_distribution(observed, baseline, column="amount", significance=0.999) is not None
    assert detect_distribution(observed, baseline, column="amount") is None


@pytest.mark.parametrize("sample", [[], [1.0] * 9, [None, nan, inf] * 10])
def test_requires_enough_finite_samples_in_both_windows(sample: NumericSample) -> None:
    assert detect_distribution(sample, [10.0] * 20, column="amount") is None
    assert detect_distribution([10.0] * 20, sample, column="amount") is None


@pytest.mark.parametrize(
    ("threshold", "significance", "bins", "message"),
    [
        (inf, 0.05, 10, "threshold must be finite and positive"),
        (0.0, 0.05, 10, "threshold must be finite and positive"),
        (0.25, 1.0, 10, "significance must be between 0 and 1"),
        (0.25, 0.05, 1, "bins must be at least 2"),
    ],
)
def test_validates_distribution_parameters(
    threshold: float, significance: float, bins: int, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        detect_distribution(
            [], [], column="amount", threshold=threshold, significance=significance, bins=bins
        )
