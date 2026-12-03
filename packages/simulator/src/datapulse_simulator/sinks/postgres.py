"""Postgres sink: the ShopFlow operational database.

`customers` and `orders` live in the `shopflow_src` schema, which the simulator
role owns. Rows are upserted by primary key, so publishing a tick again (after a
failed run) leaves the tables exactly as one successful publish would. Rows whose
values did not change are not rewritten, which keeps `updated_at`-based
incremental extraction from seeing phantom changes.

Both tables index `updated_at`, the column incremental extraction filters on. The
tables declare no foreign keys, like many operational sources: integrity problems
upstream must reach the pipelines so DataPulse can detect them.

`publish_rows()` publishes rows that a fault may have reshaped, and evolves the
live table to accept them the way a careless upstream team would: a column the
table lacks is added (its type inferred from the values), and a column that rows
leave empty or omit becomes nullable. A renamed column therefore shows up as a
new column, while the old one turns null for new rows. `reset()` drops and
recreates the tables, restoring their original shape.
"""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Connection,
    Date,
    DateTime,
    Double,
    Engine,
    Index,
    Integer,
    MetaData,
    Numeric,
    Table,
    Text,
    text,
    tuple_,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.types import TypeEngine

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

    def reset(self) -> None:
        """Drop and recreate the source tables, discarding their rows and any schema drift."""
        with self._engine.begin() as connection:
            metadata.drop_all(connection, checkfirst=True)
        self.create_tables()

    def publish_rows(self, dataset: str, rows: Sequence[Mapping[str, Any]]) -> int:
        """Upsert raw `rows` of `dataset` (`customers` or `orders`), evolving the table.

        Returns how many rows were inserted or changed.

        Raises:
            ConfigurationError: If `dataset` has no table here, or the rows lack the
                primary key.
        """
        if dataset not in _TABLES:
            raise ConfigurationError(
                f"the Postgres source has no {dataset!r} table", context={"dataset": dataset}
            )
        if not rows:
            return 0
        definition = _TABLES[dataset]
        key = [c.name for c in definition.primary_key.columns]
        columns = list(dict.fromkeys(name for row in rows for name in row))
        if any(name not in columns for name in key):
            raise ConfigurationError(
                f"{dataset} rows must include the primary key", context={"key": key}
            )
        uniform = {tuple(row[k] for k in key): {c: row.get(c) for c in columns} for row in rows}
        with self._engine.begin() as connection:
            _evolve(connection, _reflect(connection, definition.name), list(uniform.values()))
        with self._engine.connect() as connection:
            live = _reflect(connection, definition.name)
        return upsert(self._engine, live, list(uniform.values()))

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

    Every row must have the same columns. Only those columns are written, and rows
    whose values are all unchanged are not rewritten.
    """
    if not rows:
        return 0
    key = [c.name for c in table.primary_key.columns]
    present = set(rows[0])
    values = [c for c in table.columns if c.name not in key and c.name in present]
    written = 0
    with engine.begin() as connection:
        for batch in _batches(rows, BATCH_SIZE):
            statement = insert(table).values(list(batch))
            if values:
                statement = statement.on_conflict_do_update(
                    index_elements=key,
                    set_={c.name: statement.excluded[c.name] for c in values},
                    where=tuple_(*values).is_distinct_from(
                        tuple_(*(statement.excluded[c.name] for c in values))
                    ),
                )
            else:
                statement = statement.on_conflict_do_nothing(index_elements=key)
            # RETURNING lists exactly the inserted and changed rows; rowcount is
            # not reliable for multi-row upserts across drivers.
            result = connection.execute(statement.returning(*table.primary_key.columns))
            written += len(result.all())
    return written


_TABLES = {"customers": customers_table, "orders": orders_table}


def _reflect(connection: Connection, name: str) -> Table:
    return Table(name, MetaData(schema=SOURCE_SCHEMA), autoload_with=connection)


def _evolve(connection: Connection, table: Table, rows: Sequence[Mapping[str, Any]]) -> None:
    """Add the columns `rows` bring and relax NOT NULL where rows leave a column empty."""
    quote = connection.dialect.identifier_preparer.quote
    qualified = f"{quote(SOURCE_SCHEMA)}.{quote(table.name)}"
    present = list(rows[0])
    for name in present:
        if name not in table.columns:
            sql_type = _sql_type(row[name] for row in rows).compile(dialect=connection.dialect)
            connection.execute(text(f"alter table {qualified} add column {quote(name)} {sql_type}"))
    for column in table.columns:
        if column.primary_key or column.nullable:
            continue
        if column.name not in present or any(row[column.name] is None for row in rows):
            connection.execute(
                text(f"alter table {qualified} alter column {quote(column.name)} drop not null")
            )


def _sql_type(values: Iterable[Any]) -> TypeEngine[Any]:
    sample = next((v for v in values if v is not None), None)
    if isinstance(sample, bool):
        return Boolean()
    if isinstance(sample, int):
        return BigInteger()
    if isinstance(sample, Decimal):
        return Numeric()
    if isinstance(sample, float):
        return Double()
    if isinstance(sample, datetime):
        return DateTime(timezone=True)
    if isinstance(sample, date):
        return Date()
    return Text()


def _batches(rows: Sequence[Mapping[str, Any]], size: int) -> Iterator[Sequence[Mapping[str, Any]]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]
