"""Amazon Athena (+ Iceberg) implementation of the `Warehouse` protocol."""

import importlib
import time
from collections.abc import Mapping
from typing import Any, Protocol

from datapulse_core.errors import (
    ConfigurationError,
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
    validate_identifier,
)
from datapulse_core.warehouse.duckdb import PROTECTED_SCHEMAS

__all__ = ["AthenaClient", "AthenaWarehouse"]


class AthenaClient(Protocol):
    """Minimal boto3 Athena client surface required by `AthenaWarehouse`."""

    def start_query_execution(self, **kwargs: Any) -> dict[str, Any]: ...
    def get_query_execution(self, **kwargs: Any) -> dict[str, Any]: ...
    def get_query_results(self, **kwargs: Any) -> dict[str, Any]: ...


class AthenaWarehouse:
    """`Warehouse` adapter backed by Amazon Athena with Iceberg tables on S3."""

    dialect = "athena"

    def __init__(
        self,
        *,
        workgroup: str,
        output_location: str,
        database: str = "datapulse",
        region: str = "us-east-1",
        poll_interval_s: float = 0.25,
        client: AthenaClient | None = None,
    ) -> None:
        self._workgroup = workgroup
        self._output_location = output_location
        self._database = database
        self._region = region
        self._poll_interval_s = poll_interval_s
        self._client = client

    def _get_client(self) -> AthenaClient:
        if self._client is not None:
            return self._client
        try:
            boto3 = importlib.import_module("boto3")
        except ImportError as exc:
            raise ConfigurationError(
                "boto3 is required to connect to Amazon Athena; install boto3 in AWS environments"
            ) from exc
        self._client = boto3.client("athena", region_name=self._region)
        assert self._client is not None
        return self._client

    def execute(self, sql: str, params: Mapping[str, Any] | None = None) -> None:
        """Run a DDL/DML statement in Athena and wait for completion."""
        rendered = _interpolate_params(sql, params)
        self._run_execution(rendered, timeout_s=60.0)

    def query(
        self,
        sql: str,
        params: Mapping[str, Any] | None = None,
        *,
        limit: int | None = None,
        timeout_s: float | None = None,
    ) -> QueryResult:
        """Execute a read query in Athena and return structured rows."""
        if limit is not None and limit <= 0:
            raise InvalidInputError("limit must be a positive integer", context={"limit": limit})

        statement = _interpolate_params(sql.strip().rstrip(";").strip(), params)
        if limit is not None:
            statement = f"SELECT * FROM ({statement}) AS limited_query LIMIT {limit + 1}"

        started = time.perf_counter()
        exec_id = self._run_execution(statement, timeout_s=timeout_s or 60.0)
        client = self._get_client()
        raw = client.get_query_results(QueryExecutionId=exec_id)
        elapsed_ms = (time.perf_counter() - started) * 1000

        result_set = raw.get("ResultSet", {})
        col_info = result_set.get("ResultSetMetadata", {}).get("ColumnInfo", [])
        columns = tuple(str(c["Name"]) for c in col_info)
        raw_rows = result_set.get("Rows", [])
        # Athena returns header row as row 0 in get_query_results.
        data_rows = raw_rows[1:] if raw_rows and _is_header_row(raw_rows[0], columns) else raw_rows
        rows = tuple(
            tuple(cell.get("VarCharValue") for cell in row.get("Data", [])) for row in data_rows
        )
        truncated = limit is not None and len(rows) > limit
        if truncated:
            rows = rows[:limit]
        return QueryResult(columns=columns, rows=rows, truncated=truncated, elapsed_ms=elapsed_ms)

    def list_tables(self, schema: str | None = None) -> list[TableRef]:
        """List user tables in the Glue/Athena catalog."""
        where = f"WHERE table_schema = '{schema}'" if schema else ""
        res = self.query(
            f"SELECT table_schema, table_name FROM information_schema.tables {where} "
            "ORDER BY table_schema, table_name"
        )
        return [
            TableRef(schema=str(row[0]), name=str(row[1]))
            for row in res.rows
            if row[0] not in ("information_schema",)
        ]

    def get_schema(self, table: TableRef) -> list[ColumnSchema]:
        """Return ordered column metadata for `table`."""
        res = self.query(
            "SELECT column_name, data_type, is_nullable, ordinal_position "
            "FROM information_schema.columns "
            f"WHERE table_schema = '{table.schema}' AND table_name = '{table.name}' "
            "ORDER BY ordinal_position"
        )
        if not res.rows:
            raise NotFoundError(f"table {table} does not exist", context={"table": str(table)})
        return [
            ColumnSchema(
                name=str(name),
                data_type=str(dtype),
                nullable=str(nullable).upper() == "YES",
                ordinal=int(ordinal),
            )
            for name, dtype, nullable, ordinal in res.rows
        ]

    def clone_partition(
        self, table: TableRef, partition: PartitionSpec, target_schema: str
    ) -> TableRef:
        """Clone a partition into `target_schema.<table.name>` (never a protected schema)."""
        validate_identifier(target_schema, "target schema")
        if target_schema in PROTECTED_SCHEMAS:
            raise InvalidInputError(
                f"cannot clone into protected schema {target_schema!r}",
                context={"target_schema": target_schema},
            )
        target = TableRef(schema=target_schema, name=table.name)
        predicate = ""
        if partition.values:
            clauses = [f"{col} = {_sql_literal(val)}" for col, val in partition.values.items()]
            predicate = " WHERE " + " AND ".join(clauses)
        self.execute(f"DROP TABLE IF EXISTS {target.qualified}")
        self.execute(
            f"CREATE TABLE {target.qualified} AS SELECT * FROM {table.qualified}{predicate}"
        )
        return target

    def _run_execution(self, sql: str, *, timeout_s: float) -> str:
        client = self._get_client()
        started = client.start_query_execution(
            QueryString=sql,
            WorkGroup=self._workgroup,
            QueryExecutionContext={"Database": self._database},
            ResultConfiguration={"OutputLocation": self._output_location},
        )
        exec_id = str(started["QueryExecutionId"])
        deadline = time.monotonic() + timeout_s
        while True:
            status_resp = client.get_query_execution(QueryExecutionId=exec_id)
            status = status_resp.get("QueryExecution", {}).get("Status", {})
            state = str(status.get("State", "RUNNING"))
            if state == "SUCCEEDED":
                return exec_id
            if state in ("FAILED", "CANCELLED"):
                reason = str(status.get("StateChangeReason", state))
                raise WarehouseError(
                    f"Athena query {state}: {reason}", context={"query_id": exec_id}
                )
            if time.monotonic() > deadline:
                raise QueryTimeoutError(
                    f"Athena query exceeded {timeout_s}s", context={"query_id": exec_id}
                )
            time.sleep(self._poll_interval_s)


def _is_header_row(row: dict[str, Any], columns: tuple[str, ...]) -> bool:
    values = tuple(str(c.get("VarCharValue", "")) for c in row.get("Data", []))
    return values == columns


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    escaped = str(value).replace("'", "''")
    return f"'{escaped}'"


def _interpolate_params(sql: str, params: Mapping[str, Any] | None) -> str:
    if not params:
        return sql
    rendered = sql
    for key, val in params.items():
        rendered = rendered.replace(f"${key}", _sql_literal(val))
    return rendered
