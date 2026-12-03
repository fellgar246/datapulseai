"""Tests for the products CSV sink."""

import csv
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from datapulse_simulator.entities import Product, column_names
from datapulse_simulator.generators import generate_products
from datapulse_simulator.sinks import (
    clear_products,
    products_csv_path,
    write_products_csv,
    write_products_rows,
)

START = datetime(2026, 1, 5, tzinfo=UTC)
DAY = date(2026, 1, 5)


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


@pytest.mark.unit
def test_snapshot_lands_in_a_dated_products_file(tmp_path: Path) -> None:
    products = generate_products(seed=1, count=25, start=START)

    path = write_products_csv(products, tmp_path / "landing", DAY)

    assert path == tmp_path / "landing" / "products" / "2026-01-05.csv"
    assert path == products_csv_path(tmp_path / "landing", DAY)
    assert path.read_text(encoding="utf-8").splitlines()[0] == ",".join(column_names(Product))
    assert len(_read(path)) == 25


@pytest.mark.unit
def test_values_round_trip_as_text(tmp_path: Path) -> None:
    product = Product(
        product_id=7,
        sku="HOM-00007",
        name='Classic "Chef" Knife, 20cm',
        category="home",
        price=Decimal("49.99"),
        is_active=False,
        created_at=datetime(2025, 6, 1, 12, 30, tzinfo=UTC),
        updated_at=datetime(2025, 7, 1, 8, 0, 5, tzinfo=UTC),
    )

    [row] = _read(write_products_csv([product], tmp_path, DAY))

    assert row == {
        "product_id": "7",
        "sku": "HOM-00007",
        "name": 'Classic "Chef" Knife, 20cm',
        "category": "home",
        "price": "49.99",
        "is_active": "false",
        "created_at": "2025-06-01T12:30:00+00:00",
        "updated_at": "2025-07-01T08:00:05+00:00",
    }
    assert datetime.fromisoformat(row["updated_at"]) == product.updated_at


@pytest.mark.unit
def test_writing_the_same_day_replaces_the_file(tmp_path: Path) -> None:
    products = generate_products(seed=1, count=10, start=START)
    write_products_csv(products, tmp_path, DAY)

    path = write_products_csv([replace(products[0], name="Renamed")], tmp_path, DAY)

    assert [row["name"] for row in _read(path)] == ["Renamed"]
    assert sorted(p.name for p in path.parent.iterdir()) == ["2026-01-05.csv"]


@pytest.mark.unit
def test_each_day_gets_its_own_file(tmp_path: Path) -> None:
    products = generate_products(seed=1, count=3, start=START)

    write_products_csv(products, tmp_path, DAY)
    write_products_csv(products, tmp_path, date(2026, 1, 6))

    assert sorted(p.name for p in (tmp_path / "products").iterdir()) == [
        "2026-01-05.csv",
        "2026-01-06.csv",
    ]


@pytest.mark.unit
def test_an_empty_catalog_writes_only_the_header(tmp_path: Path) -> None:
    path = write_products_csv([], tmp_path, DAY)

    assert path.read_text(encoding="utf-8") == ",".join(column_names(Product)) + "\n"


@pytest.mark.unit
def test_a_failed_write_leaves_no_partial_file(tmp_path: Path) -> None:
    broken = replace(generate_products(seed=1, count=1, start=START)[0], name="\ud800")

    with pytest.raises(UnicodeEncodeError):
        write_products_csv([broken], tmp_path, DAY)

    assert list((tmp_path / "products").iterdir()) == []


@pytest.mark.unit
def test_raw_rows_keep_their_own_columns_and_write_nulls_empty(tmp_path: Path) -> None:
    rows = [
        {"product_id": 1, "sku": "ELE-00001", "price_cents": 1999, "is_active": None},
        {"product_id": 2, "sku": "ELE-00002", "price_cents": None, "is_active": True},
    ]

    path = write_products_rows(rows, tmp_path, DAY)

    assert path.read_text(encoding="utf-8").splitlines() == [
        "product_id,sku,price_cents,is_active",
        "1,ELE-00001,1999,",
        "2,ELE-00002,,true",
    ]


@pytest.mark.unit
def test_no_raw_rows_write_the_entity_header(tmp_path: Path) -> None:
    path = write_products_rows([], tmp_path, DAY)

    assert path.read_text(encoding="utf-8") == ",".join(column_names(Product)) + "\n"


@pytest.mark.unit
def test_clear_products_removes_every_snapshot(tmp_path: Path) -> None:
    products = generate_products(seed=1, count=2, start=START)
    write_products_csv(products, tmp_path, DAY)
    write_products_csv(products, tmp_path, date(2026, 1, 6))

    assert clear_products(tmp_path) == 2
    assert list((tmp_path / "products").iterdir()) == []
    assert clear_products(tmp_path / "missing") == 0
