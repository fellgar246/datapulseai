"""Tests for the customer catalog generator."""

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone

import pytest

from datapulse_core.errors import InvalidInputError
from datapulse_simulator.entities import Country, fingerprint
from datapulse_simulator.generators import DEFAULT_COUNTRY_WEIGHTS, generate_customers
from datapulse_simulator.generators.customers import SIGNUP_WINDOW

START = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.unit
def test_same_seed_produces_identical_customers() -> None:
    first = generate_customers(seed=42, count=300, start=START)
    second = generate_customers(seed=42, count=300, start=START)

    assert fingerprint(first) == fingerprint(second)
    assert first == second


@pytest.mark.unit
def test_different_seeds_produce_different_customers() -> None:
    first = generate_customers(seed=42, count=50, start=START)
    second = generate_customers(seed=43, count=50, start=START)

    assert fingerprint(first) != fingerprint(second)


@pytest.mark.unit
def test_output_does_not_depend_on_hash_randomisation() -> None:
    script = (
        "from datetime import UTC, datetime;"
        "from datapulse_simulator.entities import fingerprint;"
        "from datapulse_simulator.generators import generate_customers;"
        "print(fingerprint(generate_customers(seed=7, count=100,"
        " start=datetime(2026, 1, 1, tzinfo=UTC))))"
    )
    digests = {
        subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "PYTHONHASHSEED": hash_seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for hash_seed in ("1", "2")
    }

    assert digests == {fingerprint(generate_customers(seed=7, count=100, start=START))}


@pytest.mark.unit
def test_a_larger_count_keeps_existing_customers_unchanged() -> None:
    small = generate_customers(seed=42, count=40, start=START)
    large = generate_customers(seed=42, count=80, start=START)

    assert large[:40] == small


@pytest.mark.unit
def test_customers_span_at_least_five_countries_with_default_weights() -> None:
    customers = generate_customers(seed=42, count=500, start=START)

    countries = {customer.country for customer in customers}

    assert len(countries) >= 5
    assert countries <= set(DEFAULT_COUNTRY_WEIGHTS)


@pytest.mark.unit
def test_customer_fields_are_well_formed() -> None:
    customers = generate_customers(seed=42, count=200, start=START)

    assert [c.customer_id for c in customers] == list(range(1, 201))
    assert len({c.email for c in customers}) == len(customers)
    for customer in customers:
        local_part, domain = customer.email.split("@")
        assert domain in {"example.com", "example.net", "example.org"}
        assert local_part.endswith(f".{customer.customer_id}")
        assert local_part.isascii()
        assert customer.full_name.strip()
        assert customer.phone.strip()
        assert customer.city.strip()
        assert START - SIGNUP_WINDOW <= customer.created_at < START
        assert customer.created_at.tzinfo is UTC
        assert customer.created_at.microsecond == 0
        assert customer.updated_at == customer.created_at


@pytest.mark.unit
def test_start_in_another_timezone_yields_utc_timestamps() -> None:
    start = datetime(2026, 1, 1, 6, tzinfo=timezone(timedelta(hours=6)))

    customers = generate_customers(seed=1, count=20, start=start)

    assert customers == generate_customers(seed=1, count=20, start=START)


@pytest.mark.unit
def test_country_weights_restrict_and_skew_the_mix() -> None:
    weights: dict[Country, float] = {"DE": 3.0, "BR": 1.0}

    customers = generate_customers(seed=42, count=400, start=START, country_weights=weights)
    german = sum(1 for c in customers if c.country == "DE")

    assert {c.country for c in customers} == {"DE", "BR"}
    assert german > 250


@pytest.mark.unit
def test_country_weight_order_does_not_change_the_output() -> None:
    forward: dict[Country, float] = {"US": 1.0, "ES": 2.0}
    backward: dict[Country, float] = {"ES": 2.0, "US": 1.0}

    assert generate_customers(
        seed=3, count=30, start=START, country_weights=forward
    ) == generate_customers(seed=3, count=30, start=START, country_weights=backward)


@pytest.mark.unit
def test_zero_customers_is_an_empty_catalog() -> None:
    assert generate_customers(seed=42, count=0, start=START) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"count": -1}, "count must not be negative"),
        ({"start": datetime(2026, 1, 1)}, "start must be timezone-aware"),
        ({"country_weights": {}}, "at least one country"),
        ({"country_weights": {"FR": 1.0}}, "unsupported countries"),
        ({"country_weights": {"US": 0.0}}, "must be positive"),
        ({"country_weights": {"US": float("nan")}}, "must be positive"),
    ],
)
def test_invalid_arguments_are_rejected(kwargs: dict[str, object], message: str) -> None:
    arguments: dict[str, object] = {"seed": 42, "count": 10, "start": START, **kwargs}

    with pytest.raises(InvalidInputError, match=message):
        generate_customers(**arguments)  # type: ignore[arg-type]
