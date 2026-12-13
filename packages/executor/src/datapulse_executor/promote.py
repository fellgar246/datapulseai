"""Snapshot, statement application, and promotion helpers for the plan executor."""

from collections.abc import Mapping, Sequence
from contextlib import suppress

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from datapulse_core.errors import DataPulseError, InvalidInputError
from datapulse_core.interfaces import TableRef, Warehouse

__all__ = ["apply_statements", "cleanup_snapshots", "snapshot_tables"]

_DISALLOWED_NODES = (exp.Command, exp.Copy, exp.Pragma, exp.Transaction)


def snapshot_tables(
    warehouse: Warehouse,
    tables: Sequence[TableRef],
    *,
    backup_schema: str = "sandbox",
) -> dict[TableRef, TableRef]:
    """Capture an exact pre-execution copy of each target table inside `backup_schema`."""
    warehouse.execute(f"CREATE SCHEMA IF NOT EXISTS {backup_schema}")
    snapshots: dict[TableRef, TableRef] = {}
    for table in tables:
        if table in snapshots:
            continue
        backup = TableRef(backup_schema, f"__dp_exec_backup_{table.schema}_{table.name}")
        warehouse.execute(
            f"CREATE OR REPLACE TABLE {backup.qualified} AS SELECT * FROM {table.qualified}"
        )
        snapshots[table] = backup
    return snapshots


def apply_statements(
    warehouse: Warehouse,
    statements: Sequence[str],
    *,
    strict_sql: bool,
) -> None:
    """Execute the plan's remediation statements against the warehouse."""
    for statement in statements:
        try:
            parsed = parse(statement, read=warehouse.dialect)
        except SqlglotError as exc:
            if strict_sql:
                raise InvalidInputError(
                    f"invalid SQL statement in remediation plan: {exc}",
                    context={"statement": statement},
                ) from exc
            continue

        expressions = [expr for expr in parsed if expr is not None]
        for expr in expressions:
            if isinstance(expr, _DISALLOWED_NODES):
                if not strict_sql and isinstance(expr, exp.Command):
                    continue
                raise InvalidInputError(
                    f"disallowed SQL operation {type(expr).__name__} in remediation plan",
                    context={"statement": statement},
                )
            warehouse.execute(expr.sql(dialect=warehouse.dialect))


def cleanup_snapshots(
    warehouse: Warehouse,
    snapshots: Mapping[TableRef, TableRef],
) -> None:
    """Drop temporary pre-execution snapshots after successful promotion."""
    for backup in snapshots.values():
        with suppress(DataPulseError):
            warehouse.execute(f"DROP TABLE IF EXISTS {backup.qualified}")
