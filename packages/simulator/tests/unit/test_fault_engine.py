"""Tests for the fault engine: activation windows, mutation calls and logging."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from datapulse_core.errors import (
    ConfigurationError,
    ConflictError,
    InvalidInputError,
    NotFoundError,
)
from datapulse_simulator.clock import TICK
from datapulse_simulator.faults import (
    Activation,
    DuckDBFaultLog,
    FaultEngine,
    InMemoryFaultLog,
    MutationContext,
    MutationOutcome,
    Scenario,
    TickBatch,
)
from datapulse_simulator.generators import (
    generate_customers,
    generate_orders,
    generate_payments,
    generate_products,
)

START = datetime(2026, 1, 5, tzinfo=UTC)
SEED = 99


def _scenario(
    scenario_id: str = "null_customer_fk",
    *,
    start_tick: int = 3,
    end_tick: int | None = 5,
    mutation: dict[str, Any] | None = None,
    target: str = "source.orders",
) -> Scenario:
    return Scenario.model_validate(
        {
            "id": scenario_id,
            "title": "Extractor drops customer_id",
            "target": target,
            "start_tick": start_tick,
            "end_tick": end_tick,
            "mutation": mutation or {"type": "null_out", "column": "customer_id", "fraction": 0.3},
            "ground_truth": {
                "root_node": target,
                "category": "upstream_bug",
                "affected": ["raw.orders", "staging.stg_orders"],
            },
            "expected": {
                "detection_kinds": ["null_rate"],
                "max_ticks_to_detect": 2,
                "acceptable_actions": ["quarantine", "add_rule"],
            },
        }
    )


def _null_out(batch: TickBatch, context: MutationContext) -> MutationOutcome:
    """A test double for the null_out mutation."""
    spec = context.scenario.mutation
    assert spec.type == "null_out"
    dataset = context.scenario.dataset
    assert dataset is not None
    rows = list(batch.rows(dataset))
    chosen = sorted(context.rng.sample(range(len(rows)), round(len(rows) * spec.fraction)))
    for index in chosen:
        rows[index] = {**rows[index], spec.column: None}
    return MutationOutcome(
        batch.with_rows(dataset, rows), rows_affected=len(chosen), details={"indexes": chosen[:3]}
    )


def _drop_all(batch: TickBatch, context: MutationContext) -> MutationOutcome:
    dataset = context.scenario.dataset
    assert dataset is not None
    return MutationOutcome(batch.with_rows(dataset, []), rows_affected=len(batch.rows(dataset)))


MUTATIONS = {"null_out": _null_out, "drop_partition": _drop_all}

_CUSTOMERS = generate_customers(seed=SEED, count=80, start=START)
_PRODUCTS = generate_products(seed=SEED, count=25, start=START)


def _batch(tick: int) -> TickBatch:
    tick_start = START + tick * TICK
    orders = generate_orders(
        seed=SEED, tick=tick, tick_start=tick_start, customers=_CUSTOMERS, products=_PRODUCTS
    )
    payments = generate_payments(seed=SEED, tick=tick, tick_start=tick_start, orders=orders)
    return TickBatch.from_entities(tick, tick_start, orders=orders, payments=payments)


def _engine(log: InMemoryFaultLog | DuckDBFaultLog | None = None) -> FaultEngine:
    return FaultEngine(seed=SEED, log=log or InMemoryFaultLog(), mutations=MUTATIONS)


def _nulls(batch: TickBatch) -> int:
    return sum(row["customer_id"] is None for row in batch.rows("orders"))


@pytest.mark.unit
def test_the_mutation_applies_only_inside_its_window() -> None:
    log = InMemoryFaultLog()
    engine = _engine(log)
    engine.activate(_scenario(start_tick=3, end_tick=5))

    results = {tick: engine.apply(_batch(tick)) for tick in range(10)}

    assert [t for t, b in results.items() if _nulls(b)] == [3, 4, 5]
    assert all(results[t] == _batch(t) for t in (0, 1, 2, 6, 7, 8, 9))
    assert [r.tick for r in log.records()] == [3, 4, 5]


@pytest.mark.unit
def test_each_application_is_recorded_with_its_ground_truth() -> None:
    log = InMemoryFaultLog()
    engine = _engine(log)
    engine.activate(_scenario())

    mutated = engine.apply(_batch(4))

    [record] = log.records()
    assert record.seed == SEED
    assert (record.scenario_id, record.tick, record.tick_start) == (
        "null_customer_fk",
        4,
        START + 4 * TICK,
    )
    assert (record.mutation, record.target) == ("null_out", "source.orders")
    assert (record.root_node, record.category) == ("source.orders", "upstream_bug")
    assert record.affected == ("raw.orders", "staging.stg_orders")
    assert record.rows_affected == _nulls(mutated) == round(len(mutated.rows("orders")) * 0.3)
    assert record.details == {"indexes": record.details["indexes"]}


@pytest.mark.unit
def test_other_datasets_are_left_alone() -> None:
    engine = _engine()
    engine.activate(_scenario())
    batch = _batch(4)

    mutated = engine.apply(batch)

    assert mutated.rows("payments") == batch.rows("payments")
    assert len(mutated.rows("orders")) == len(batch.rows("orders"))


@pytest.mark.unit
def test_an_open_window_lasts_until_deactivated() -> None:
    log = InMemoryFaultLog()
    engine = _engine(log)
    engine.activate(_scenario(start_tick=2, end_tick=None))

    for tick in range(6):
        engine.apply(_batch(tick))
    engine.deactivate("null_customer_fk", at_tick=6)
    for tick in range(6, 9):
        engine.apply(_batch(tick))

    assert [r.tick for r in log.records()] == [2, 3, 4, 5]
    assert engine.activations == (Activation(_scenario(start_tick=2, end_tick=None), 2, 5),)


@pytest.mark.unit
def test_deactivating_before_the_start_cancels_the_activation() -> None:
    engine = _engine()
    engine.activate(_scenario(start_tick=10, end_tick=None))

    engine.deactivate("null_customer_fk", at_tick=4)

    assert engine.activations == ()


@pytest.mark.unit
def test_deactivating_an_inactive_scenario_is_not_found() -> None:
    engine = _engine()
    engine.activate(_scenario(start_tick=1, end_tick=3))

    with pytest.raises(NotFoundError, match="not active"):
        engine.deactivate("null_customer_fk", at_tick=4)
    with pytest.raises(NotFoundError):
        engine.deactivate("unknown", at_tick=0)


@pytest.mark.unit
def test_activate_can_override_the_window() -> None:
    engine = _engine()
    scenario = _scenario(start_tick=3, end_tick=5)

    assert engine.activate(scenario, start_tick=7) == Activation(scenario, 7, None)
    assert engine.activate(scenario, start_tick=0, end_tick=1) == Activation(scenario, 0, 1)
    assert [a.start_tick for a in engine.activations] == [0, 7]


@pytest.mark.unit
@pytest.mark.parametrize(("start", "end"), [(-1, None), (5, 4)])
def test_an_invalid_window_is_rejected(start: int, end: int | None) -> None:
    with pytest.raises(InvalidInputError, match="activation window"):
        _engine().activate(_scenario(), start_tick=start, end_tick=end)


@pytest.mark.unit
def test_overlapping_activations_of_one_scenario_conflict() -> None:
    engine = _engine()
    engine.activate(_scenario(start_tick=3, end_tick=5))

    with pytest.raises(ConflictError) as raised:
        engine.activate(_scenario(), start_tick=5, end_tick=None)

    assert raised.value.context["active"] == [(3, 5)]
    engine.activate(_scenario(), start_tick=6, end_tick=None)
    engine.activate(_scenario("other"), start_tick=4, end_tick=4)


@pytest.mark.unit
def test_a_mutation_type_without_implementation_cannot_be_activated() -> None:
    scenario = _scenario(mutation={"type": "delay_source", "hours": 6}, target="source.payments")

    with pytest.raises(ConfigurationError, match="no mutation implements 'delay_source'"):
        _engine().activate(scenario)
    with pytest.raises(ConfigurationError):
        FaultEngine(
            seed=1, log=InMemoryFaultLog(), mutations={}, activations=[Activation(scenario, 0)]
        )


@pytest.mark.unit
def test_restored_activations_apply_like_new_ones() -> None:
    log = InMemoryFaultLog()
    engine = FaultEngine(
        seed=SEED, log=log, mutations=MUTATIONS, activations=[Activation(_scenario(), 3, 5)]
    )

    engine.apply(_batch(4))

    assert len(log.records()) == 1


@pytest.mark.unit
def test_concurrent_scenarios_apply_in_start_order_and_chain() -> None:
    log = InMemoryFaultLog()
    engine = _engine(log)
    engine.activate(
        _scenario(
            "missing_country_partition",
            mutation={"type": "drop_partition", "column": "country", "value": "BR"},
        ),
        start_tick=2,
        end_tick=None,
    )
    engine.activate(_scenario(start_tick=1, end_tick=None))

    mutated = engine.apply(_batch(3))

    assert [a.scenario.id for a in engine.active_at(3)] == [
        "null_customer_fk",
        "missing_country_partition",
    ]
    assert mutated.rows("orders") == ()
    [dropped, nulled] = sorted(log.records(), key=lambda r: r.scenario_id)
    assert dropped.rows_affected == len(_batch(3).rows("orders"))
    assert nulled.rows_affected > 0


@pytest.mark.unit
def test_rerunning_a_tick_mutates_it_identically_and_keeps_one_record() -> None:
    log = InMemoryFaultLog()
    engine = _engine(log)
    engine.activate(_scenario())

    first = engine.apply(_batch(4))
    again = engine.apply(_batch(4))
    other_tick = engine.apply(_batch(5))

    assert first == again
    assert len(log.records()) == 2
    nulls_4 = [i for i, r in enumerate(first.rows("orders")) if r["customer_id"] is None]
    nulls_5 = [i for i, r in enumerate(other_tick.rows("orders")) if r["customer_id"] is None]
    assert nulls_4 != nulls_5


@pytest.mark.unit
def test_a_different_seed_mutates_different_rows() -> None:
    def nulled(seed: int) -> list[int]:
        engine = FaultEngine(seed=seed, log=InMemoryFaultLog(), mutations=MUTATIONS)
        engine.activate(_scenario())
        batch = engine.apply(_batch(4))
        return [i for i, r in enumerate(batch.rows("orders")) if r["customer_id"] is None]

    assert nulled(1) == nulled(1)
    assert nulled(1) != nulled(2)


@pytest.mark.unit
def test_a_mutation_returning_another_tick_is_a_configuration_error() -> None:
    def wrong(batch: TickBatch, context: MutationContext) -> MutationOutcome:
        return MutationOutcome(replace(batch, tick=batch.tick + 1))

    engine = FaultEngine(seed=1, log=InMemoryFaultLog(), mutations={"null_out": wrong})
    engine.activate(_scenario())

    with pytest.raises(ConfigurationError, match="invalid outcome"):
        engine.apply(_batch(3))


@pytest.mark.unit
def test_every_application_writes_a_row_to_sim_fault_log(tmp_path: Path) -> None:
    path = tmp_path / "sim.duckdb"
    engine = _engine(DuckDBFaultLog(path))
    engine.activate(_scenario(start_tick=3, end_tick=5))

    for tick in range(8):
        engine.apply(_batch(tick))

    with duckdb.connect(str(path)) as connection:
        rows = connection.execute(
            "select scenario_id, tick, root_node, category from sim.sim.fault_log order by tick"
        ).fetchall()
    assert rows == [("null_customer_fk", t, "source.orders", "upstream_bug") for t in (3, 4, 5)]


# --- TickBatch -----------------------------------------------------------------


@pytest.mark.unit
def test_from_entities_keeps_every_dataset() -> None:
    batch = TickBatch.from_entities(0, START, customers=_CUSTOMERS[:2], products=_PRODUCTS[:3])

    assert len(batch.rows("customers")) == 2
    assert len(batch.rows("products")) == 3
    assert batch.rows("orders") == ()
    assert batch.rows("refunds") == ()
    assert batch.rows("products")[0]["sku"] == _PRODUCTS[0].sku


@pytest.mark.unit
def test_with_rows_returns_a_new_batch() -> None:
    batch = _batch(2)

    emptied = batch.with_rows("orders", [])

    assert emptied.rows("orders") == ()
    assert batch.rows("orders") != ()
    assert emptied.rows("payments") == batch.rows("payments")


@pytest.mark.unit
def test_a_batch_needs_a_valid_tick_and_an_aware_start() -> None:
    with pytest.raises(InvalidInputError, match="tick"):
        TickBatch(-1, START)
    with pytest.raises(InvalidInputError, match="timezone-aware"):
        TickBatch(0, datetime(2026, 1, 5))
