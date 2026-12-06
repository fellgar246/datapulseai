"""Detect numeric distribution shifts with PSI and the two-sample KS test."""

from bisect import bisect_right
from collections.abc import Sequence
from decimal import Decimal
from math import isfinite, log
from typing import Protocol, cast

from scipy.stats import (  # pyright: ignore[reportMissingTypeStubs]
    ks_2samp,  # pyright: ignore[reportUnknownVariableType]
)

from datapulse_anomaly.detectors import Detection
from datapulse_profiling.repository import SeriesWindow

type NumericSample = Sequence[float | Decimal | None]

_MIN_SAMPLE_SIZE = 10
_PSEUDOCOUNT = 0.5


class _KSResult(Protocol):
    statistic: float
    pvalue: float


def detect_distribution(
    current: NumericSample,
    reference: NumericSample,
    *,
    column: str,
    reference_window: SeriesWindow = (None, None),
    threshold: float = 0.25,
    significance: float = 0.05,
    bins: int = 10,
) -> Detection | None:
    """Compare two samples of the same column from separate observation windows."""
    if not isfinite(threshold) or threshold <= 0:
        raise ValueError("threshold must be finite and positive")
    if not 0 < significance < 1:
        raise ValueError("significance must be between 0 and 1")
    if bins < 2:
        raise ValueError("bins must be at least 2")

    observed = _finite_values(current)
    expected = sorted(_finite_values(reference))
    if min(len(observed), len(expected)) < _MIN_SAMPLE_SIZE:
        return None

    size = min(bins, len(expected))
    quantiles = [expected[i * len(expected) // size] for i in range(1, size)]
    cutoffs = sorted({expected[0], *quantiles, expected[-1]})
    observed_shares = _bin_shares(observed, cutoffs)
    expected_shares = _bin_shares(expected, cutoffs)
    psi = sum(
        (actual - baseline) * log(actual / baseline)
        for actual, baseline in zip(observed_shares, expected_shares, strict=True)
    )
    if psi <= threshold:
        return None

    ks = cast(_KSResult, ks_2samp(observed, expected))  # pyright: ignore[reportUnknownArgumentType]
    pvalue = float(ks.pvalue)
    if pvalue > significance:
        return None

    statistic = float(ks.statistic)
    start, end = reference_window
    return Detection(
        kind="distribution",
        detector="psi_ks",
        column_name=column,
        score=psi,
        threshold=threshold,
        reference_window={
            "start": start.isoformat() if start is not None else None,
            "end": end.isoformat() if end is not None else None,
            "reference_count": len(expected),
            "observed_count": len(observed),
            "ks_statistic": statistic,
            "ks_pvalue": pvalue,
            "ks_significance": significance,
        },
        explanation=f"The distribution of {column} shifted (PSI {psi:.3g}, "
        f"KS statistic {statistic:.3g}, p-value {pvalue:.3g}).",
    )


def _finite_values(sample: NumericSample) -> list[float]:
    return [
        number
        for value in sample
        if value is not None
        and not (isinstance(value, Decimal) and not value.is_finite())
        and isfinite(number := float(value))
    ]


def _bin_shares(values: Sequence[float], cutoffs: Sequence[float]) -> list[float]:
    # Keep separate tails on both sides of the baseline range, including a constant range.
    counts = [_PSEUDOCOUNT] * (len(cutoffs) + 2)
    for value in values:
        bucket = len(cutoffs) + 1 if value > cutoffs[-1] else bisect_right(cutoffs, value)
        counts[bucket] += 1
    total = len(values) + _PSEUDOCOUNT * len(counts)
    return [count / total for count in counts]
