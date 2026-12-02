"""Tests for the Postgres sink table definitions that need no database."""

import pytest
from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from datapulse_simulator.entities import Customer, Order, column_names
from datapulse_simulator.sinks.postgres import SOURCE_SCHEMA, customers_table, orders_table


@pytest.mark.unit
@pytest.mark.parametrize(("table", "entity"), [(customers_table, Customer), (orders_table, Order)])
def test_tables_mirror_their_entities(table: Table, entity: type) -> None:
    assert tuple(table.c.keys()) == column_names(entity)
    assert table.schema == SOURCE_SCHEMA


@pytest.mark.unit
def test_tables_index_updated_at_and_declare_no_foreign_keys() -> None:
    for table in (customers_table, orders_table):
        indexed = {tuple(c.name for c in index.columns) for index in table.indexes}
        assert ("updated_at",) in indexed
        assert not table.foreign_keys


@pytest.mark.unit
def test_orders_ddl_allows_a_missing_customer() -> None:
    ddl = str(CreateTable(orders_table).compile(dialect=postgresql.dialect()))

    assert "customer_id BIGINT," in ddl
    assert "amount NUMERIC(12, 2) NOT NULL" in ddl
