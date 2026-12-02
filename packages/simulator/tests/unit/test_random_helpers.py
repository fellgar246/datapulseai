"""Tests for the seeded random helpers."""

import random
import statistics

import pytest

from datapulse_simulator.generators._random import derive_seed, poisson


@pytest.mark.unit
def test_derived_seeds_depend_on_seed_and_stream() -> None:
    assert derive_seed(1, "orders:0") == derive_seed(1, "orders:0")
    assert derive_seed(1, "orders:0") != derive_seed(1, "orders:1")
    assert derive_seed(1, "orders:0") != derive_seed(2, "orders:0")
    assert 0 <= derive_seed(1, "x") < 2**64


@pytest.mark.unit
@pytest.mark.parametrize("lam", [0.0, -3.0])
def test_poisson_with_no_mean_is_zero(lam: float) -> None:
    assert poisson(random.Random(1), lam) == 0


@pytest.mark.unit
@pytest.mark.parametrize("lam", [0.5, 4.0, 29.0, 30.0, 150.0])
def test_poisson_mean_and_variance_match(lam: float) -> None:
    rng = random.Random(1234)

    samples = [poisson(rng, lam) for _ in range(20_000)]

    assert min(samples) >= 0
    assert statistics.fmean(samples) == pytest.approx(lam, rel=0.05)
    assert statistics.pvariance(samples) == pytest.approx(lam, rel=0.1)
