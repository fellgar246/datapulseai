"""Exact rollback restoration when post-execution verification fails."""

from collections.abc import Mapping, Sequence
from contextlib import suppress

from datapulse_core.errors import DataPulseError
from datapulse_core.interfaces import TableRef, Warehouse

__all__ = ["restore_snapshots", "run_rollback_statements"]


def restore_snapshots(
    warehouse: Warehouse,
    snapshots: Mapping[TableRef, TableRef],
) -> None:
    """Restore every target table to its exact pre-execution snapshot and clean up backups."""
    for target, backup in snapshots.items():
        warehouse.execute(
            f"CREATE OR REPLACE TABLE {target.qualified} AS SELECT * FROM {backup.qualified}"
        )
        with suppress(DataPulseError):
            warehouse.execute(f"DROP TABLE IF EXISTS {backup.qualified}")


def run_rollback_statements(warehouse: Warehouse, statements: Sequence[str]) -> None:
    """Execute explicit rollback SQL statements when no table snapshot is present."""
    for statement in statements:
        if statement.strip():
            warehouse.execute(statement)
