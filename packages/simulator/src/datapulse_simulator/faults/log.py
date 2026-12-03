"""The fault log: ground truth of every fault the simulator applied.

Each time a scenario's mutation is applied to a tick, the engine records one
`FaultRecord`: the scenario, the tick, what was mutated, and the root cause and
affected nodes the platform is expected to find. The evaluator compares the
platform's detections and root cause analyses against this log; nothing else
reads it, so the agents never see the answer.

`DuckDBFaultLog` keeps the records in the `sim.fault_log` table of the
simulator's private DuckDB file. Records are keyed by seed, scenario and tick, so
re-running a tick after a failure replaces its record instead of adding another.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import duckdb

from datapulse_simulator._duckdb import ensure_sim_table

__all__ = ["DuckDBFaultLog", "FaultLog", "FaultRecord", "InMemoryFaultLog"]


@dataclass(frozen=True, slots=True)
class FaultRecord:
    """One application of a scenario's mutation to one tick.

    Attributes:
        seed: Seed of the simulation run.
        scenario_id: ID of the scenario.
        tick: Tick the mutation was applied to.
        tick_start: Start of that tick (UTC).
        mutation: Mutation type, such as `rename_column`.
        target: Node the mutation changed, such as `source.orders`.
        root_node: Root cause node from the scenario's ground truth.
        category: Root cause category from the ground truth.
        affected: Nodes the fault is expected to affect.
        rows_affected: How many rows the mutation changed, added or removed.
        details: Mutation-specific facts, as JSON-compatible values.
    """

    seed: int
    scenario_id: str
    tick: int
    tick_start: datetime
    mutation: str
    target: str
    root_node: str
    category: str
    affected: tuple[str, ...]
    rows_affected: int = 0
    details: Mapping[str, Any] = field(default_factory=dict[str, Any])


@runtime_checkable
class FaultLog(Protocol):
    """Where the engine records the faults it applies."""

    def record(self, entry: FaultRecord) -> None:
        """Store `entry`, replacing any record of the same seed, scenario and tick."""
        ...

    def records(self, *, scenario_id: str | None = None) -> list[FaultRecord]:
        """Return the records, optionally of one scenario, ordered by tick and scenario."""
        ...

    def clear(self, *, seed: int) -> None:
        """Remove every record of the run with `seed`."""
        ...


def _order(entry: FaultRecord) -> tuple[int, str, int]:
    return (entry.tick, entry.scenario_id, entry.seed)


class InMemoryFaultLog:
    """A `FaultLog` that keeps records in memory, for tests."""

    def __init__(self) -> None:
        self._records: dict[tuple[int, str, int], FaultRecord] = {}

    def record(self, entry: FaultRecord) -> None:
        self._records[(entry.seed, entry.scenario_id, entry.tick)] = entry

    def records(self, *, scenario_id: str | None = None) -> list[FaultRecord]:
        selected = (
            r for r in self._records.values() if scenario_id is None or r.scenario_id == scenario_id
        )
        return sorted(selected, key=_order)

    def clear(self, *, seed: int) -> None:
        self._records = {k: v for k, v in self._records.items() if v.seed != seed}


class DuckDBFaultLog:
    """A `FaultLog` backed by the `sim.fault_log` table of the simulator's DuckDB file.

    Each call opens and closes its own connection, so the file is not kept locked.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def record(self, entry: FaultRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(str(self.path)) as connection:
            table = self._ensure_table(connection)
            connection.execute(
                f"""
                insert or replace into {table} (
                    seed, scenario_id, tick, tick_start_utc, mutation, target, root_node,
                    category, affected, rows_affected, details, logged_at
                )
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())
                """,
                [
                    entry.seed,
                    entry.scenario_id,
                    entry.tick,
                    entry.tick_start.astimezone(UTC).replace(tzinfo=None),
                    entry.mutation,
                    entry.target,
                    entry.root_node,
                    entry.category,
                    list(entry.affected),
                    entry.rows_affected,
                    json.dumps(entry.details, sort_keys=True, default=str),
                ],
            )

    def records(self, *, scenario_id: str | None = None) -> list[FaultRecord]:
        if not self.path.exists():
            return []
        with duckdb.connect(str(self.path)) as connection:
            table = self._ensure_table(connection)
            rows = connection.execute(
                f"""
                select seed, scenario_id, tick, tick_start_utc, mutation, target, root_node,
                       category, affected, rows_affected, details
                from {table}
                where ? is null or scenario_id = ?
                order by tick, scenario_id, seed
                """,
                [scenario_id, scenario_id],
            ).fetchall()
        return [
            FaultRecord(
                seed=seed,
                scenario_id=scenario,
                tick=tick,
                tick_start=tick_start.replace(tzinfo=UTC),
                mutation=mutation,
                target=target,
                root_node=root_node,
                category=category,
                affected=tuple(affected),
                rows_affected=rows_affected,
                details=json.loads(details),
            )
            for (
                seed,
                scenario,
                tick,
                tick_start,
                mutation,
                target,
                root_node,
                category,
                affected,
                rows_affected,
                details,
            ) in rows
        ]

    def clear(self, *, seed: int) -> None:
        if not self.path.exists():
            return
        with duckdb.connect(str(self.path)) as connection:
            table = self._ensure_table(connection)
            connection.execute(f"delete from {table} where seed = ?", [seed])

    @staticmethod
    def _ensure_table(connection: duckdb.DuckDBPyConnection) -> str:
        # Timestamps are stored as naive UTC so reading them needs no timezone package.
        return ensure_sim_table(
            connection,
            "fault_log",
            """
            seed bigint not null,
            scenario_id varchar not null,
            tick integer not null check (tick >= 0),
            tick_start_utc timestamp not null,
            mutation varchar not null,
            target varchar not null,
            root_node varchar not null,
            category varchar not null,
            affected varchar[] not null,
            rows_affected integer not null check (rows_affected >= 0),
            details json not null,
            logged_at timestamptz not null,
            primary key (seed, scenario_id, tick)
            """,
        )
