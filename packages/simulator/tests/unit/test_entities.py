"""Tests for the ShopFlow entity definitions and helpers."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from datapulse_simulator.entities import (
    COUNTRIES,
    PRODUCT_CATEGORIES,
    Customer,
    Product,
    column_names,
    fingerprint,
    pii_columns,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _customer(**overrides: object) -> Customer:
    values: dict[str, object] = {
        "customer_id": 1,
        "full_name": "Ada Lovelace",
        "email": "ada.lovelace.1@example.com",
        "phone": "+44 20 7946 0000",
        "country": "GB",
        "city": "London",
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return Customer(**values)  # type: ignore[arg-type]


@pytest.mark.unit
def test_customer_contact_columns_are_tagged_as_pii() -> None:
    assert pii_columns(Customer) == ("full_name", "email", "phone")


@pytest.mark.unit
def test_product_has_no_pii_columns() -> None:
    assert pii_columns(Product) == ()


@pytest.mark.unit
def test_column_names_follow_declaration_order() -> None:
    assert column_names(Customer) == (
        "customer_id",
        "full_name",
        "email",
        "phone",
        "country",
        "city",
        "created_at",
        "updated_at",
    )
    assert column_names(Product)[0] == "product_id"


@pytest.mark.unit
def test_enumerations_list_every_literal_value() -> None:
    assert COUNTRIES == ("US", "MX", "BR", "GB", "DE", "ES")
    assert len(PRODUCT_CATEGORIES) == 6


@pytest.mark.unit
def test_entities_are_immutable() -> None:
    customer = _customer()

    with pytest.raises(FrozenInstanceError):
        customer.email = "other@example.com"  # type: ignore[misc]


@pytest.mark.unit
def test_fingerprint_is_stable_and_sensitive_to_every_field() -> None:
    customer = _customer()
    product = Product(
        product_id=1,
        sku="BOO-00001",
        name="Classic Cookbook",
        category="books",
        price=Decimal("19.99"),
        is_active=True,
        created_at=NOW,
        updated_at=NOW,
    )

    assert fingerprint([customer, product]) == fingerprint([_customer(), product])
    assert fingerprint([customer]) != fingerprint([replace(customer, city="Leeds")])
    assert fingerprint([product]) != fingerprint([replace(product, price=Decimal("19.98"))])
    assert fingerprint([customer, product]) != fingerprint([product, customer])


@pytest.mark.unit
def test_fingerprint_of_no_records_is_the_empty_digest() -> None:
    assert fingerprint([]) == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
