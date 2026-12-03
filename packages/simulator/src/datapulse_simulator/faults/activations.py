"""Persistence of scenario activations between simulator commands.

`datapulse sim activate` and `datapulse sim tick` run in different processes, so
the activations live in the `sim.activations` table of the simulator's DuckDB
file. Only the scenario ID and the window are stored; the scenario itself is
reloaded from its file, so editing a scenario takes effect on the next tick.
"""

from collections.abc import Iterable, Mapping
from pathlib import Path

import duckdb

from datapulse_core.errors import ConfigurationError
from datapulse_simulator._duckdb import ensure_sim_table
from datapulse_simulator.faults.engine import Activation
from datapulse_simulator.faults.schema import Scenario

__all__ = ["DuckDBActivationStore"]


class DuckDBActivationStore:
    """Keeps activations in the `sim.activations` table of the simulator's DuckDB file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self, scenarios: Mapping[str, Scenario]) -> list[Activation]:
        """Return the saved activations, resolving each scenario ID in `scenarios`.

        Raises:
            ConfigurationError: If a saved activation names a scenario that no longer exists.
        """
        if not self.path.exists():
            return []
        with duckdb.connect(str(self.path)) as connection:
            table = self._ensure_table(connection)
            rows = connection.execute(
                f"select scenario_id, start_tick, end_tick from {table} "
                "order by start_tick, scenario_id"
            ).fetchall()
        missing = sorted({scenario_id for scenario_id, _, _ in rows} - set(scenarios))
        if missing:
            raise ConfigurationError(
                "active scenarios have no scenario file: " + ", ".join(missing),
                context={"missing": missing},
            )
        return [Activation(scenarios[s], start, end) for s, start, end in rows]

    def save(self, activations: Iterable[Activation]) -> None:
        """Replace the saved activations with `activations`."""
        rows = [(a.scenario.id, a.start_tick, a.end_tick) for a in activations]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(str(self.path)) as connection:
            table = self._ensure_table(connection)
            connection.execute("begin transaction")
            connection.execute(f"delete from {table}")
            if rows:
                connection.executemany(
                    f"insert into {table} (scenario_id, start_tick, end_tick) values (?, ?, ?)",
                    rows,
                )
            connection.execute("commit")

    @staticmethod
    def _ensure_table(connection: duckdb.DuckDBPyConnection) -> str:
        return ensure_sim_table(
            connection,
            "activations",
            """
            scenario_id varchar not null,
            start_tick integer not null check (start_tick >= 0),
            end_tick integer check (end_tick >= start_tick),
            primary key (scenario_id, start_tick)
            """,
        )
