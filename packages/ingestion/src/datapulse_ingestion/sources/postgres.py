"""Incremental extraction from a Postgres table.

`PostgresSource` reads the rows of one table whose cursor column (`updated_at` by
default) is later than the `since` watermark. Rows come in batches ordered by the
cursor and then the primary key, and each batch continues after the last row of
the previous one (keyset pagination). Rows that share a cursor value are therefore
never skipped or repeated across batches, however many there are.

Each batch is a short query of its own, so no transaction stays open while the
caller loads a batch. A row updated during the extraction gets a later cursor and
is picked up again further on (or by the next extraction). As with any watermark, a row written
with a cursor older than the watermark (a late commit, a clock behind the
database's) is not seen; rows whose cursor is null are never extracted.

The columns are read as they are when each batch runs (`select *`), so a column
the source adds or renames reaches the raw layer instead of being dropped; the
data contract decides what to make of it.
"""

from collections.abc import Iterator, Sequence
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import NoSuchTableError

from datapulse_core.errors import ConfigurationError
from datapulse_core.interfaces import RecordBatch, TableRef, validate_identifier
from datapulse_ingestion.sources._common import (
    DEFAULT_BATCH_SIZE,
    Now,
    check_batch_size,
    part_id,
    utc_now,
)

__all__ = ["PostgresSource"]


class PostgresSource:
    """Extracts the rows of one Postgres table changed since a watermark.

    Args:
        engine: Engine of a role that can read the table (`datapulse_pipeline`).
        table: The table, as a `TableRef` or a `schema.table` string.
        contract: The model every extracted record must satisfy.
        name: Source name recorded on each batch; defaults to the table name.
        cursor_column: Timestamp column that grows whenever a row changes.
        key_columns: Columns that order rows sharing a cursor value; default to
            the table's primary key.
        batch_size: Most rows per batch.
        now: Clock for `RecordBatch.extracted_at`.
    """

    def __init__(
        self,
        engine: Engine,
        table: TableRef | str,
        *,
        contract: type[BaseModel],
        name: str | None = None,
        cursor_column: str = "updated_at",
        key_columns: Sequence[str] | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        now: Now = utc_now,
    ) -> None:
        self._engine = engine
        self.table = table if isinstance(table, TableRef) else TableRef.parse(table)
        self.name = name or self.table.name
        self.cursor_column = validate_identifier(cursor_column, "column identifier")
        self.key_columns = (
            None
            if key_columns is None
            else tuple(validate_identifier(c, "column identifier") for c in key_columns)
        )
        self.batch_size = check_batch_size(batch_size)
        self._contract = contract
        self._now = now

    def contract(self) -> type[BaseModel]:
        return self._contract

    def extract(self, since: datetime | None, batch_id: str) -> Iterator[RecordBatch]:
        """Yield the rows whose cursor is later than `since` (all rows when `None`).

        The batches are named `<batch_id>-00000`, `<batch_id>-00001`, and so on. A
        table with no matching rows yields nothing.

        Raises:
            ValueError: If `since` has no time zone.
            ConfigurationError: If the table, its cursor column or its key is missing.
        """
        if since is not None and since.utcoffset() is None:
            raise ValueError("since must be timezone-aware")
        order = (self.cursor_column, *self._resolve_keys(self.cursor_column))
        conditions = [f"{self.cursor_column} is not null"]
        params: dict[str, Any] = {}
        if since is not None:
            conditions.append(f"{self.cursor_column} > :since")
            params["since"] = since
        yield from self._extract(order, batch_id, conditions, params)

    def extract_partition(
        self, day: date, batch_id: str, *, country: str | None = None
    ) -> Iterator[RecordBatch]:
        """Yield a UTC creation-date partition, optionally filtered by country in SQL."""
        conditions = [
            "case when pg_typeof(created_at) = 'timestamptz'::regtype "
            "then cast(created_at at time zone 'UTC' as date) "
            "else cast(created_at as date) end = :day"
        ]
        params: dict[str, Any] = {"day": day}
        required = ["created_at"]
        if country is not None:
            conditions.append("country = :country")
            params["country"] = country
            required.append("country")
        order = self._resolve_keys(*required)
        yield from self._extract(order, batch_id, conditions, params)

    def _extract(
        self,
        order: tuple[str, ...],
        batch_id: str,
        conditions: list[str],
        params: dict[str, Any],
    ) -> Iterator[RecordBatch]:
        after: tuple[Any, ...] | None = None
        sequence = 0
        while True:
            rows = self._fetch(order, conditions, params, after)
            if not rows:
                return
            yield RecordBatch(
                source=self.name,
                batch_id=part_id(batch_id, sequence),
                records=rows,
                extracted_at=self._now(),
            )
            if len(rows) < self.batch_size:
                return
            after = tuple(rows[-1][column] for column in order)
            sequence += 1

    def _resolve_keys(self, *required: str) -> tuple[str, ...]:
        inspector = inspect(self._engine)
        try:
            columns = {c["name"] for c in inspector.get_columns(self.table.name, self.table.schema)}
            primary_key = inspector.get_pk_constraint(self.table.name, self.table.schema)
        except NoSuchTableError:
            raise ConfigurationError(
                f"source table {self.table} does not exist", context={"table": str(self.table)}
            ) from None
        keys = self.key_columns or tuple(primary_key["constrained_columns"])
        if not keys:
            raise ConfigurationError(
                f"source table {self.table} has no primary key; pass key_columns",
                context={"table": str(self.table)},
            )
        missing = [c for c in (*required, *keys) if c not in columns]
        if missing:
            raise ConfigurationError(
                f"source table {self.table} has no column(s) {', '.join(missing)}",
                context={"table": str(self.table), "missing": missing},
            )
        return keys

    def _fetch(
        self,
        order: tuple[str, ...],
        conditions: list[str],
        params: dict[str, Any],
        after: tuple[Any, ...] | None,
    ) -> list[dict[str, Any]]:
        conditions = conditions.copy()
        params = {**params, "limit": self.batch_size}
        if after is not None:
            placeholders = [f":after_{i}" for i in range(len(order))]
            conditions.append(f"({', '.join(order)}) > ({', '.join(placeholders)})")
            params.update({f"after_{i}": value for i, value in enumerate(after)})
        sql = (
            f"select * from {self.table.qualified} where {' and '.join(conditions)} "
            f"order by {', '.join(order)} limit :limit"
        )
        with self._engine.connect() as connection:
            result = connection.execute(text(sql), params)
            return [dict(row) for row in result.mappings()]
