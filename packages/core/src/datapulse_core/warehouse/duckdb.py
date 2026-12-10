"""DuckDB implementation of the `Warehouse` protocol.

Agents open the warehouse file through `for_agent()`; pipelines and the executor
open it read-write. DuckDB allows one read-write process per file at a time, so
writers must coordinate through the orchestrator.
"""

import threading
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import duckdb

from datapulse_core.errors import (
    DependencyUnavailableError,
    InvalidInputError,
    NotFoundError,
    QueryTimeoutError,
    WarehouseError,
)
from datapulse_core.interfaces import (
    ColumnSchema,
    PartitionSpec,
    QueryResult,
    TableRef,
    Warehouse,
    validate_identifier,
)

__all__ = ["PROTECTED_SCHEMAS", "DuckDBWarehouse"]

PROTECTED_SCHEMAS = frozenset({"raw", "staging", "marts", "sim"})
"""Schemas that hold real or ground-truth data and can never be a clone target."""

_SYSTEM_SCHEMAS = frozenset({"information_schema", "pg_catalog"})
_WRITE_LOCK = threading.Lock()


class _DuckDBSession:
    dialect = "duckdb"

    def __init__(
        self, cursor: Callable[[], AbstractContextManager[duckdb.DuckDBPyConnection]]
    ) -> None:
        self._cursor = cursor

    # Warehouse protocol -----------------------------------------------------------

    def execute(self, sql: str, params: Mapping[str, Any] | None = None) -> None:
        """Run a statement that returns no rows."""
        with self._cursor() as cursor:
            try:
                cursor.execute(sql, _params(params))
            except duckdb.Error as exc:
                raise _wrap(exc, sql) from exc

    def query(
        self,
        sql: str,
        params: Mapping[str, Any] | None = None,
        *,
        limit: int | None = None,
        timeout_s: float | None = None,
    ) -> QueryResult:
        """Run a read query.

        When `limit` is set the query is wrapped so the database stops after
        `limit + 1` rows; the extra row only tells whether the result was truncated.
        When `timeout_s` is set the query is interrupted after that many seconds and
        `QueryTimeoutError` is raised.
        """
        if limit is not None and limit <= 0:
            raise InvalidInputError("limit must be a positive integer", context={"limit": limit})

        statement = sql.strip().rstrip(";").strip()
        if limit is not None:
            statement = f"SELECT * FROM ({statement}) AS limited_query LIMIT {limit + 1}"

        with self._cursor() as cursor:
            timer = _start_timer(cursor, timeout_s)
            started = time.perf_counter()
            try:
                relation = cursor.execute(statement, _params(params))
                columns = tuple(str(description[0]) for description in relation.description or ())
                rows = tuple(tuple(row) for row in relation.fetchall())
            except duckdb.InterruptException as exc:
                raise QueryTimeoutError(
                    f"query exceeded {timeout_s} s and was cancelled",
                    context={"timeout_s": timeout_s},
                ) from exc
            except duckdb.Error as exc:
                raise _wrap(exc, sql) from exc
            finally:
                if timer is not None:
                    timer.cancel()
        elapsed_ms = (time.perf_counter() - started) * 1000

        truncated = limit is not None and len(rows) > limit
        if truncated:
            rows = rows[:limit]
        return QueryResult(columns=columns, rows=rows, truncated=truncated, elapsed_ms=elapsed_ms)

    def list_tables(self, schema: str | None = None) -> list[TableRef]:
        """List user tables and views, sorted by schema and name."""
        result = self.query(
            """
            select table_schema, table_name
            from information_schema.tables
            where table_catalog = current_database()
              and ($schema is null or table_schema = $schema)
            order by table_schema, table_name
            """,
            {"schema": schema},
        )
        return [
            TableRef(schema=str(row[0]), name=str(row[1]))
            for row in result.rows
            if row[0] not in _SYSTEM_SCHEMAS
        ]

    def get_schema(self, table: TableRef) -> list[ColumnSchema]:
        """Return the columns of `table` ordered by position.

        Raises:
            NotFoundError: If the table does not exist.
        """
        result = self.query(
            """
            select column_name, data_type, is_nullable, ordinal_position
            from information_schema.columns
            where table_catalog = current_database()
              and table_schema = $schema and table_name = $name
            order by ordinal_position
            """,
            {"schema": table.schema, "name": table.name},
        )
        if not result.rows:
            raise NotFoundError(f"table {table} does not exist", context={"table": str(table)})
        return [
            ColumnSchema(
                name=str(name),
                data_type=str(data_type),
                nullable=str(nullable).upper() == "YES",
                ordinal=int(ordinal),
            )
            for name, data_type, nullable, ordinal in result.rows
        ]

    def clone_partition(
        self, table: TableRef, partition: PartitionSpec, target_schema: str
    ) -> TableRef:
        """Copy the rows of `partition` into `target_schema.<table name>`, replacing it.

        The copy is an independent table: changes to it never affect the source.

        Raises:
            InvalidInputError: If `target_schema` is not a plain identifier, is the
                source schema, or is one of `PROTECTED_SCHEMAS`.
        """
        try:
            validate_identifier(target_schema, "schema identifier")
        except ValueError as exc:
            raise InvalidInputError(str(exc), context={"target_schema": target_schema}) from None
        if target_schema in PROTECTED_SCHEMAS or target_schema == table.schema:
            raise InvalidInputError(
                f"cannot clone into protected schema {target_schema!r}",
                context={"target_schema": target_schema, "table": str(table)},
            )

        target = TableRef(schema=target_schema, name=table.name)
        predicates = " AND ".join(f'"{column}" = ${column}' for column in partition.values)
        where = f" WHERE {predicates}" if predicates else ""
        self.execute(f'CREATE SCHEMA IF NOT EXISTS "{target.schema}"')
        self.execute(
            f'CREATE OR REPLACE TABLE "{target.schema}"."{target.name}" AS '
            f'SELECT * FROM "{table.schema}"."{table.name}"{where}',
            partition.values,
        )
        return target


class DuckDBWarehouse(_DuckDBSession):
    """A DuckDB database file (or an in-memory database for tests).

    Args:
        path: Database file, or `":memory:"` for a private in-memory database.
        read_only: Open the file without write access; any write raises `WarehouseError`.
        allow_external_access: Permit DuckDB to access external files and install extensions.
    """

    def __init__(
        self,
        path: str | Path = ":memory:",
        *,
        read_only: bool = False,
        allow_external_access: bool = True,
    ) -> None:
        self.path = str(path)
        self.read_only = read_only
        self._connection: duckdb.DuckDBPyConnection | None = duckdb.connect(
            self.path,
            read_only=read_only,
            config={}
            if allow_external_access
            else {
                "enable_external_access": False,
                "autoload_known_extensions": False,
                "autoinstall_known_extensions": False,
                "lock_configuration": True,
            },
        )
        super().__init__(self._new_cursor)

    @classmethod
    def for_agent(cls, path: str | Path) -> Self:
        """Open a warehouse reader with external access and extension loading disabled."""
        try:
            return cls(path, read_only=True, allow_external_access=False)
        except duckdb.Error:
            raise DependencyUnavailableError("could not open the agent warehouse") from None

    def close(self) -> None:
        """Close the connection; further calls raise `WarehouseError`."""
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Generator[Warehouse]:
        """Yield a session on one cursor and serialize write transactions in this process."""
        with _WRITE_LOCK, self._new_cursor() as cursor:
            session = _DuckDBSession(lambda: nullcontext(cursor))
            session.execute("begin transaction")
            try:
                yield session
            except BaseException:
                session.execute("rollback")
                raise
            session.execute("commit")

    @contextmanager
    def _new_cursor(self) -> Generator[duckdb.DuckDBPyConnection]:
        if self._connection is None:
            raise WarehouseError("the warehouse connection is closed")
        with self._connection.cursor() as cursor:
            yield cursor


def _params(params: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return dict(params) if params else None


def _start_timer(
    cursor: duckdb.DuckDBPyConnection, timeout_s: float | None
) -> threading.Timer | None:
    if timeout_s is None:
        return None
    if timeout_s <= 0:
        raise InvalidInputError("timeout_s must be positive", context={"timeout_s": timeout_s})
    timer = threading.Timer(timeout_s, cursor.interrupt)
    timer.daemon = True
    timer.start()
    return timer


def _wrap(exc: duckdb.Error, sql: str) -> WarehouseError:
    return WarehouseError(str(exc), context={"error_type": type(exc).__name__, "sql": sql})
