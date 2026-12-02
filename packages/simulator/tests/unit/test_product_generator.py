"""Tests for the product catalog generator."""

import re
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from datapulse_core.errors import InvalidInputError
from datapulse_simulator.entities import PRODUCT_CATEGORIES, fingerprint
from datapulse_simulator.generators import generate_customers, generate_products
from datapulse_simulator.generators.products import LISTING_WINDOW, _price

START = datetime(2026, 1, 1, tzinfo=UTC)
SKU = re.compile(r"^[A-Z]{3}-\d{5}$")


@pytest.mark.unit
def test_same_seed_produces_identical_products() -> None:
    first = generate_products(seed=42, count=200, start=START)
    second = generate_products(seed=42, count=200, start=START)

    assert fingerprint(first) == fingerprint(second)


@pytest.mark.unit
def test_different_seeds_produce_different_products() -> None:
    assert fingerprint(generate_products(seed=1, count=50, start=START)) != fingerprint(
        generate_products(seed=2, count=50, start=START)
    )


@pytest.mark.unit
def test_products_do_not_depend_on_other_generators() -> None:
    before = generate_products(seed=42, count=50, start=START)
    generate_customers(seed=42, count=50, start=START)

    assert generate_products(seed=42, count=50, start=START) == before


@pytest.mark.unit
def test_a_larger_count_keeps_existing_products_unchanged() -> None:
    small = generate_products(seed=42, count=30, start=START)

    assert generate_products(seed=42, count=60, start=START)[:30] == small


@pytest.mark.unit
def test_product_fields_are_well_formed() -> None:
    products = generate_products(seed=42, count=300, start=START)

    assert [p.product_id for p in products] == list(range(1, 301))
    assert {p.category for p in products} == set(PRODUCT_CATEGORIES)
    assert len({p.sku for p in products}) == len(products)
    for product in products:
        assert SKU.match(product.sku)
        assert product.sku.endswith(f"{product.product_id:05d}")
        assert product.price > 0
        assert product.price.as_tuple().exponent == -2
        assert START - LISTING_WINDOW <= product.created_at < START
        assert product.updated_at == product.created_at
    assert 0.85 < sum(p.is_active for p in products) / len(products) < 1.0


@pytest.mark.unit
@pytest.mark.parametrize(
    ("fraction", "expected"),
    [(0.0, Decimal("9.99")), (0.5, Decimal("99.99")), (0.999999, Decimal("999.99"))],
)
def test_price_is_log_uniform_and_ends_in_99(fraction: float, expected: Decimal) -> None:
    assert _price(fraction, Decimal("9.99"), Decimal("999.99")) == expected


@pytest.mark.unit
def test_price_never_leaves_the_category_range() -> None:
    low, high = Decimal("4.99"), Decimal("5.50")

    assert _price(0.0, low, high) == low
    assert _price(0.99, low, high) == high


@pytest.mark.unit
def test_invalid_arguments_are_rejected() -> None:
    with pytest.raises(InvalidInputError, match="count must not be negative"):
        generate_products(seed=1, count=-5, start=START)
    with pytest.raises(InvalidInputError, match="timezone-aware"):
        generate_products(seed=1, count=5, start=datetime(2026, 1, 1))
