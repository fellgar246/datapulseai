"""The tick loop: generate a tick, inject faults, publish, advance the clock.

`Simulator` is what the CLI and the API drive. Each call reads the clock and the
activations from the simulator's DuckDB file, so separate commands share one
simulation:

- `run()` starts over: it resets the clock with a seed, clears the activations,
  the run's fault log and the published sources, activates the given scenarios
  and simulates a number of ticks.
- `tick()` simulates the next ticks of the current simulation (starting one with
  the configured seed if there is none).
- `activate()` and `deactivate()` change which scenarios apply from now on.
- `status()` reports the clock and every scenario's state.

Every tick, `TickGenerator` produces the orders and payments of that hour, plus
the customer and product catalogs at tick 0 and at the first tick of each
simulated day. The fault engine mutates the batch, a `Publisher` writes it to the
three ShopFlow sources, and only then does the clock advance, so a failed tick
is simply repeated.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import AliasChoices, AwareDatetime, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from datapulse_core.db.session import create_db_engine
from datapulse_core.errors import ConfigurationError, NotFoundError
from datapulse_simulator.clock import TICK, ClockState, DuckDBClockStore, SimulationClock
from datapulse_simulator.entities import Customer, Payment, Product
from datapulse_simulator.faults import (
    DEFAULT_MUTATIONS,
    Activation,
    DuckDBFaultLog,
    FaultEngine,
    Mutation,
    Scenario,
    TickBatch,
    load_scenarios,
)
from datapulse_simulator.faults.activations import DuckDBActivationStore
from datapulse_simulator.faults.models import ModelFaultWorkspace
from datapulse_simulator.generators import (
    DEFAULT_PROFILE,
    OrderProfile,
    generate_customers,
    generate_orders,
    generate_payments,
    generate_products,
)
from datapulse_simulator.sinks import (
    PostgresPaymentStore,
    PostgresSink,
    clear_products,
    write_products_rows,
)

__all__ = [
    "InMemoryPublisher",
    "Publisher",
    "ScenarioState",
    "ScenarioStatus",
    "Simulator",
    "SimulatorSettings",
    "SimulatorStatus",
    "SourcePublisher",
    "TickGenerator",
    "TickReport",
]

ScenarioState = Literal["inactive", "scheduled", "active", "ended"]


class SimulatorSettings(BaseSettings):
    """Configuration of the simulator, from `DATAPULSE_SIM_<NAME>` variables.

    The source database and the landing directory reuse `DATAPULSE_DB_SIMULATOR_URL`
    and `DATAPULSE_LANDING_DIR`.
    """

    model_config = SettingsConfigDict(
        env_prefix="DATAPULSE_SIM_",
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
        validate_by_name=True,
    )

    state_path: Path = Path("./data/sim.duckdb")
    """DuckDB file with the clock, the activations and the fault log."""
    scenarios_dir: Path = Path("./evals/scenarios")
    dbt_project_dir: Path = Path("./pipelines/dbt_shopflow")
    seed: int = 42
    """Seed of a simulation started by `tick` when none exists."""
    start: AwareDatetime = datetime(2026, 1, 5, tzinfo=UTC)
    """Start of tick 0 of a new simulation (a Monday at midnight UTC by default)."""
    customers: Annotated[int, Field(ge=1)] = 2_000
    products: Annotated[int, Field(ge=1)] = 300
    db_url: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("DATAPULSE_DB_SIMULATOR_URL")
    )
    landing_dir: Path = Field(
        default=Path("./data/landing"), validation_alias=AliasChoices("DATAPULSE_LANDING_DIR")
    )


@dataclass(frozen=True, slots=True)
class TickReport:
    """What one simulated tick published."""

    tick: int
    tick_start: datetime
    published: Mapping[str, int]
    """Rows written per dataset (for Postgres and the payments API: inserted or changed)."""
    faults: tuple[str, ...] = ()
    """IDs of the scenarios applied to this tick."""


@dataclass(frozen=True, slots=True)
class ScenarioStatus:
    """A scenario of the catalog and its state at the next tick."""

    scenario: Scenario
    state: ScenarioState
    activations: tuple[Activation, ...] = ()


@dataclass(frozen=True, slots=True)
class SimulatorStatus:
    """The clock (`None` before the first run) and every scenario's status."""

    clock: ClockState | None
    scenarios: tuple[ScenarioStatus, ...] = field(default_factory=tuple[ScenarioStatus, ...])


@runtime_checkable
class Publisher(Protocol):
    """Writes tick batches to the ShopFlow sources."""

    def reset(self) -> None:
        """Remove everything published so far."""
        ...

    def publish(self, batch: TickBatch) -> dict[str, int]:
        """Publish `batch` and return the rows written per dataset."""
        ...


class SourcePublisher:
    """Publishes to Postgres (customers, orders), the payments API and the products CSV."""

    def __init__(
        self, sink: PostgresSink, payments: PostgresPaymentStore, landing_dir: str | Path
    ) -> None:
        self._sink = sink
        self._payments = payments
        self._landing_dir = Path(landing_dir)

    @classmethod
    def from_settings(cls, settings: SimulatorSettings) -> "SourcePublisher":
        """Build the publisher for the configured database and landing directory.

        Raises:
            ConfigurationError: If `DATAPULSE_DB_SIMULATOR_URL` is not set.
        """
        if settings.db_url is None:
            raise ConfigurationError(
                "DATAPULSE_DB_SIMULATOR_URL must be set to publish the ShopFlow sources",
                context={"missing": ["DATAPULSE_DB_SIMULATOR_URL"]},
            )
        engine = create_db_engine(settings.db_url)
        sink, payments = PostgresSink(engine), PostgresPaymentStore(engine)
        sink.create_tables()
        payments.create_tables()
        return cls(sink, payments, settings.landing_dir)

    def reset(self) -> None:
        self._sink.reset()
        self._payments.reset()
        clear_products(self._landing_dir)

    def publish(self, batch: TickBatch) -> dict[str, int]:
        published: dict[str, int] = {}
        for dataset in ("customers", "orders"):
            if dataset in batch.datasets:
                published[dataset] = self._sink.publish_rows(dataset, batch.rows(dataset))
        if "payments" in batch.datasets:
            published["payments"] = self._payments.publish(
                [_payment(row) for row in batch.rows("payments")]
            )
        if "products" in batch.datasets:
            rows = batch.rows("products")
            write_products_rows(rows, self._landing_dir, batch.tick_start.date())
            published["products"] = len(rows)
        return published


class InMemoryPublisher:
    """A `Publisher` that keeps the batches it receives, for tests."""

    def __init__(self) -> None:
        self.batches: list[TickBatch] = []

    def reset(self) -> None:
        self.batches.clear()

    def publish(self, batch: TickBatch) -> dict[str, int]:
        self.batches.append(batch)
        return {name: len(rows) for name, rows in batch.datasets.items()}


class TickGenerator:
    """Produces the unmutated batch of any tick of a simulation."""

    def __init__(
        self,
        *,
        seed: int,
        start: datetime,
        customers: int,
        products: int,
        profile: OrderProfile = DEFAULT_PROFILE,
    ) -> None:
        self._seed = seed
        self._start = start
        self._customer_count = customers
        self._product_count = products
        self._profile = profile

    @cached_property
    def _catalog(self) -> tuple[list[Customer], list[Product]]:
        return (
            generate_customers(seed=self._seed, count=self._customer_count, start=self._start),
            generate_products(seed=self._seed, count=self._product_count, start=self._start),
        )

    def batch_at(self, tick: int) -> TickBatch:
        """Return the batch of `tick`; catalog ticks also carry customers and products."""
        tick_start = self._start + tick * TICK
        customers, products = self._catalog
        orders = generate_orders(
            seed=self._seed,
            tick=tick,
            tick_start=tick_start,
            customers=customers,
            products=products,
            profile=self._profile,
        )
        payments = generate_payments(
            seed=self._seed, tick=tick, tick_start=tick_start, orders=orders
        )
        if tick == 0 or tick_start.hour == 0:
            return TickBatch.from_entities(
                tick,
                tick_start,
                customers=customers,
                products=products,
                orders=orders,
                payments=payments,
            )
        full = TickBatch.from_entities(tick, tick_start, orders=orders, payments=payments)
        return TickBatch(
            tick, tick_start, {"orders": full.rows("orders"), "payments": full.rows("payments")}
        )


class Simulator:
    """Drives one simulation whose state lives in the simulator's DuckDB file.

    Args:
        settings: Paths, catalog sizes and defaults.
        publisher: Where batches are published; built from `settings` on first use
            when omitted.
        mutations: Mutation implementations by type.
    """

    def __init__(
        self,
        settings: SimulatorSettings,
        *,
        publisher: Publisher | None = None,
        mutations: Mapping[str, Mutation] = DEFAULT_MUTATIONS,
    ) -> None:
        self.settings = settings
        self._publisher = publisher
        self._model_faults = ModelFaultWorkspace(
            settings.state_path, settings.dbt_project_dir, settings.scenarios_dir
        )
        self._mutations = {"alter_model": self._model_faults.apply, **mutations}
        self._clocks = DuckDBClockStore(settings.state_path)
        self._log = DuckDBFaultLog(settings.state_path)
        self._activations = DuckDBActivationStore(settings.state_path)

    @property
    def publisher(self) -> Publisher:
        """The publisher, built from the settings the first time it is needed."""
        if self._publisher is None:
            self._publisher = SourcePublisher.from_settings(self.settings)
        return self._publisher

    def scenarios(self) -> dict[str, Scenario]:
        """Load the scenario catalog."""
        return load_scenarios(self.settings.scenarios_dir)

    def status(self) -> SimulatorStatus:
        """Return the clock and each scenario's state at the next tick."""
        clock = self._clocks.load()
        next_tick = clock.current_tick if clock else 0
        scenarios = self.scenarios()
        activations = self._activations.load(scenarios)
        statuses = tuple(
            _status(scenario, [a for a in activations if a.scenario.id == scenario.id], next_tick)
            for scenario in scenarios.values()
        )
        return SimulatorStatus(clock=clock, scenarios=statuses)

    def activate(
        self, scenario_id: str, *, start_tick: int | None = None, end_tick: int | None = None
    ) -> Activation:
        """Activate a scenario; the window defaults to the one in its file.

        Raises:
            NotFoundError: If there is no scenario with that ID.
            ConflictError: If it is already active during part of the window.
        """
        scenarios = self.scenarios()
        engine = self._engine(scenarios, seed=self.settings.seed)
        activation = engine.activate(
            _scenario(scenarios, scenario_id), start_tick=start_tick, end_tick=end_tick
        )
        self._activations.save(engine.activations)
        return activation

    def deactivate(self, scenario_id: str, *, at_tick: int | None = None) -> None:
        """Stop applying a scenario from `at_tick`, by default the next tick.

        Raises:
            NotFoundError: If the scenario does not exist or is not active then.
        """
        scenarios = self.scenarios()
        _scenario(scenarios, scenario_id)
        clock = self._clocks.load()
        next_tick = clock.current_tick if clock else 0
        engine = self._engine(scenarios, seed=self.settings.seed)
        engine.deactivate(scenario_id, at_tick=next_tick if at_tick is None else at_tick)
        self._activations.save(engine.activations)
        self._model_faults.reconcile(engine.activations, next_tick)

    def tick(self, count: int = 1) -> list[TickReport]:
        """Simulate the next `count` ticks, starting a simulation if there is none."""
        if self._clocks.load() is None:
            clock = SimulationClock.open(
                self._clocks, seed=self.settings.seed, start=self.settings.start
            )
        else:
            clock = SimulationClock.open(self._clocks)
        return self._simulate(clock, count)

    def run(self, *, seed: int, ticks: int, scenario_ids: Sequence[str] = ()) -> list[TickReport]:
        """Start a fresh simulation with `seed`, activate scenarios and simulate `ticks`.

        The published sources, the activations and the fault log of `seed` are
        cleared first.

        Raises:
            NotFoundError: If a scenario ID does not exist (nothing is reset then).
        """
        scenarios = self.scenarios()
        chosen = [_scenario(scenarios, scenario_id) for scenario_id in scenario_ids]
        publisher = self.publisher
        self._model_faults.reset()
        clock = SimulationClock.reset(self._clocks, seed=seed, start=self.settings.start)
        self._log.clear(seed=seed)
        publisher.reset()
        engine = self._engine({}, seed=seed)
        for scenario in chosen:
            engine.activate(scenario)
        self._activations.save(engine.activations)
        return self._simulate(clock, ticks)

    def _simulate(self, clock: SimulationClock, count: int) -> list[TickReport]:
        generator = TickGenerator(
            seed=clock.seed,
            start=clock.start,
            customers=self.settings.customers,
            products=self.settings.products,
        )
        engine = self._engine(self.scenarios(), seed=clock.seed, history=generator.batch_at)
        reports: list[TickReport] = []
        self._model_faults.reconcile(engine.activations, clock.current_tick)
        for _ in range(count):
            tick = clock.current_tick
            batch = engine.apply(generator.batch_at(tick))
            published = self.publisher.publish(batch)
            clock.advance()
            self._model_faults.reconcile(engine.activations, clock.current_tick)
            applied = tuple(a.scenario.id for a in engine.active_at(tick))
            reports.append(TickReport(tick, batch.tick_start, published, applied))
        return reports

    def _engine(
        self,
        scenarios: Mapping[str, Scenario],
        *,
        seed: int,
        history: Callable[[int], TickBatch] | None = None,
    ) -> FaultEngine:
        return FaultEngine(
            seed=seed,
            log=self._log,
            mutations=self._mutations,
            activations=self._activations.load(scenarios) if scenarios else (),
            history=history,
        )


def _scenario(scenarios: Mapping[str, Scenario], scenario_id: str) -> Scenario:
    try:
        return scenarios[scenario_id]
    except KeyError:
        raise NotFoundError(
            f"no scenario {scenario_id!r}; known: " + ", ".join(scenarios),
            context={"scenario_id": scenario_id},
        ) from None


def _status(scenario: Scenario, activations: list[Activation], tick: int) -> ScenarioStatus:
    state: ScenarioState = "inactive"
    if any(a.covers(tick) for a in activations):
        state = "active"
    elif any(a.start_tick > tick for a in activations):
        state = "scheduled"
    elif activations:
        state = "ended"
    return ScenarioStatus(scenario, state, tuple(activations))


def _payment(row: Mapping[str, Any]) -> Payment:
    try:
        return Payment(**row)
    except TypeError:
        raise ConfigurationError(
            "the payments API only serves the payment schema; a fault changed its columns",
            context={"columns": sorted(row)},
        ) from None
