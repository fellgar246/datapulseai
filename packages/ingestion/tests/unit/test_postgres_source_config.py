"""Tests for `PostgresSource` settings that need no database."""

from datetime import datetime

import pytest
from pydantic import BaseModel
from sqlalchemy import create_engine

from datapulse_core.interfaces import Source, TableRef
from datapulse_ingestion.sources import PostgresSource
from datapulse_ingestion.sources._common import part_id

# Creating an engine does not connect, so these tests need no server.
ENGINE = create_engine("postgresql+psycopg://nobody@localhost:1/none")


class Order(BaseModel):
    order_id: int


@pytest.mark.unit
def test_defaults_come_from_the_table() -> None:
    source = PostgresSource(ENGINE, "shopflow_src.orders", contract=Order)

    assert isinstance(source, Source)
    assert source.table == TableRef("shopflow_src", "orders")
    assert source.name == "orders"
    assert (source.cursor_column, source.key_columns, source.batch_size) == (
        "updated_at",
        None,
        1_000,
    )
    assert source.contract() is Order


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"cursor_column": "updated_at; drop table x"}, "invalid column identifier"),
        ({"key_columns": ["order id"]}, "invalid column identifier"),
        ({"batch_size": 0}, "batch_size must be at least 1"),
    ],
)
def test_invalid_settings_are_rejected(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        PostgresSource(ENGINE, TableRef("shopflow_src", "orders"), contract=Order, **kwargs)  # pyright: ignore[reportArgumentType]


@pytest.mark.unit
def test_an_invalid_table_reference_is_rejected() -> None:
    with pytest.raises(ValueError, match=r"expected schema\.table"):
        PostgresSource(ENGINE, "orders", contract=Order)


@pytest.mark.unit
def test_since_must_have_a_time_zone() -> None:
    source = PostgresSource(ENGINE, "shopflow_src.orders", contract=Order)

    with pytest.raises(ValueError, match="timezone-aware"):
        next(source.extract(datetime(2026, 1, 5), "run-1"))


@pytest.mark.unit
def test_part_ids_pad_numbers_and_keep_names() -> None:
    assert part_id("run", 7) == "run-00007"
    assert part_id("run", "2026-01-05", 0) == "run-2026-01-05-00000"
