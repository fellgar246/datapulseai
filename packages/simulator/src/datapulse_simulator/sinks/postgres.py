"""Postgres sink: the ShopFlow operational database.

`customers` and `orders` live in the `shopflow_src` schema, which the simulator
role owns. Rows are upserted by primary key, so publishing a tick again (after a
failed run) leaves the tables exactly as one successful publish would. Rows whose
values did not change are not rewritten, which keeps `updated_at`-based
incremental extraction from seeing phantom changes.

Both tables index `updated_at`, the column incremental extraction filters on. The
tables declare no foreign keys, like many operational sources: integrity problems
upstream must reach the pipelines so DataPulse can detect them.
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict
from typing import Any

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Engine,
    Index,
    Integer,
    MetaData,
    Numeric,
    Table,
    Text,
    tuple_,
)
from sqlalchemy.dialects.postgresql import insert

from datapulse_core.errors import ConfigurationError
from datapulse_simulator.entities import Customer, Order

__all__ = [
    "BATCH_SIZE",
    "SOURCE_SCHEMA",
    "PostgresSink",
    "create_schema_tables",
    "customers_table",
    "orders_table",
    "upsert",
]

SOURCE_SCHEMA = "shopflow_src"
BATCH_SIZE = 1_000
"""Rows per INSERT statement; keeps statements well below Postgres' parameter limit."""

metadata = MetaData(schema=SOURCE_SCHEMA)

customers_table = Table(
    "customers",
    metadata,
    Column("customer_id", BigInteger, primary_key=True, autoincrement=False),
    Column("full_name", Text, nullable=False),
    Column("email", Text, nullable=False),
    Column("phone", Text, nullable=False),
    Column("country", Text, nullable=False),
    Column("city", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("ix_customers_updated_at", "updated_at"),
)

orders_table = Table(
    "orders",
    metadata,
    Column("order_id", BigInteger, primary_key=True, autoincrement=False),
    # Nullable on purpose: a broken extractor upstream may lose the customer.
    Column("customer_id", BigInteger),
    Column("product_id", BigInteger, nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("amount", Numeric(12, 2), nullable=False),
    Column("currency", Text, nullable=False),
    Column("country", Text, nullable=False),
    Column("channel", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("ix_orders_updated_at", "updated_at"),
)


class PostgresSink:
    """Publishes customers and orders to the ShopFlow source schema.

    The engine must connect as the role that owns `shopflow_src` (`datapulse_simulator`).
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create_tables(self) -> None:
        """Create the source tables and indexes if they do not exist yet.

        Raises:
            ConfigurationError: If the `shopflow_src` schema does not exist, which
                means the database was not bootstrapped with `init.sql`.
        """
        create_schema_tables(self._engine, metadata)

    def publish_customers(self, customers: Sequence[Customer]) -> int:
        """Upsert `customers` and return how many rows were inserted or changed."""
        return upsert(self._engine, customers_table, [asdict(c) for c in customers])

    def publish_orders(self, orders: Sequence[Order]) -> int:
        """Upsert `orders` and return how many rows were inserted or changed."""
        return upsert(self._engine, orders_table, [asdict(o) for o in orders])


def create_schema_tables(engine: Engine, schema_metadata: MetaData) -> None:
    """Create the tables of `schema_metadata` in its schema if they do not exist yet.

    Raises:
        ConfigurationError: If the schema does not exist, which means the database
            was not bootstrapped with `init.sql`.
    """
    schema = schema_metadata.schema
    with engine.begin() as connection:
        if schema is not None and not connection.dialect.has_schema(connection, schema):
            raise ConfigurationError(
                f"schema {schema!r} does not exist; bootstrap the database with "
                "infra/docker/postgres/init.sql",
                context={"schema": schema},
            )
        schema_metadata.create_all(connection, checkfirst=True)


def upsert(engine: Engine, table: Table, rows: Sequence[Mapping[str, Any]]) -> int:
    """Upsert `rows` into `table` by primary key; return how many were inserted or changed.

    Rows whose values are all unchanged are not rewritten.
    """
    if not rows:
        return 0
    key = [c.name for c in table.primary_key.columns]
    values = [c for c in table.columns if c.name not in key]
    written = 0
    with engine.begin() as connection:
        for batch in _batches(rows, BATCH_SIZE):
            statement = insert(table).values(list(batch))
            statement = statement.on_conflict_do_update(
                index_elements=key,
                set_={c.name: statement.excluded[c.name] for c in values},
                where=tuple_(*values).is_distinct_from(
                    tuple_(*(statement.excluded[c.name] for c in values))
                ),
            )
            # RETURNING lists exactly the inserted and changed rows; rowcount is
            # not reliable for multi-row upserts across drivers.
            result = connection.execute(statement.returning(*table.primary_key.columns))
            written += len(result.all())
    return written


def _batches(rows: Sequence[Mapping[str, Any]], size: int) -> Iterator[Sequence[Mapping[str, Any]]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]
