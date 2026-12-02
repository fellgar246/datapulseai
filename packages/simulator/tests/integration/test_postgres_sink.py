"""Integration tests for publishing to the ShopFlow source schema in Postgres."""

from collections.abc import Iterator
from dataclasses import asdict, replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import ProgrammingError

from datapulse_core.errors import ConfigurationError
from datapulse_core.testing.postgres import Database
from datapulse_simulator.clock import TICK
from datapulse_simulator.entities import Customer, Order, Product
from datapulse_simulator.generators import generate_customers, generate_orders, generate_products
from datapulse_simulator.sinks import SOURCE_SCHEMA, PostgresSink
from datapulse_simulator.sinks.postgres import BATCH_SIZE, customers_table, orders_table

pytestmark = pytest.mark.integration

START = datetime(2026, 1, 5, tzinfo=UTC)
SEED = 42


@pytest.fixture(scope="module")
def catalog() -> tuple[list[Customer], list[Product]]:
    return (
        generate_customers(seed=SEED, count=200, start=START),
        generate_products(seed=SEED, count=50, start=START),
    )


@pytest.fixture
def simulator_engine(database: Database) -> Iterator[Engine]:
    engine = database.engine_for("datapulse_simulator")
    PostgresSink(engine).create_tables()
    with engine.begin() as connection:
        connection.execute(text(f"truncate {SOURCE_SCHEMA}.customers, {SOURCE_SCHEMA}.orders"))
    yield engine
    engine.dispose()


@pytest.fixture
def sink(simulator_engine: Engine) -> PostgresSink:
    return PostgresSink(simulator_engine)


def _orders(catalog: tuple[list[Customer], list[Product]], tick: int = 20) -> list[Order]:
    customers, products = catalog
    return generate_orders(
        seed=SEED,
        tick=tick,
        tick_start=START + tick * TICK,
        customers=customers,
        products=products,
    )


@pytest.mark.integration
def test_published_rows_read_back_unchanged(
    sink: PostgresSink, simulator_engine: Engine, catalog: tuple[list[Customer], list[Product]]
) -> None:
    customers = catalog[0]
    orders = _orders(catalog)

    assert sink.publish_customers(customers) == len(customers)
    assert sink.publish_orders(orders) == len(orders)

    with simulator_engine.connect() as connection:
        stored_customers = connection.execute(
            select(customers_table).order_by(customers_table.c.customer_id)
        ).mappings()
        stored_orders = connection.execute(
            select(orders_table).order_by(orders_table.c.order_id)
        ).mappings()
        assert [dict(row) for row in stored_customers] == [asdict(c) for c in customers]
        assert [dict(row) for row in stored_orders] == [asdict(o) for o in orders]


@pytest.mark.integration
def test_republishing_is_idempotent_and_only_rewrites_changed_rows(
    sink: PostgresSink, simulator_engine: Engine, catalog: tuple[list[Customer], list[Product]]
) -> None:
    orders = _orders(catalog)
    sink.publish_orders(orders)

    assert sink.publish_orders(orders) == 0

    changed = replace(
        orders[0], status="cancelled", updated_at=orders[0].updated_at.replace(minute=59)
    )
    assert sink.publish_orders([changed, *orders[1:]]) == 1
    with simulator_engine.connect() as connection:
        status, count = connection.execute(
            text(
                f"select (select status from {SOURCE_SCHEMA}.orders where order_id = :id),"
                f" (select count(*) from {SOURCE_SCHEMA}.orders)"
            ),
            {"id": changed.order_id},
        ).one()
    assert (status, count) == ("cancelled", len(orders))


@pytest.mark.integration
def test_large_publishes_are_split_into_batches(sink: PostgresSink) -> None:
    customers = generate_customers(seed=SEED, count=BATCH_SIZE * 2 + 17, start=START)

    assert sink.publish_customers(customers) == len(customers)
    assert sink.publish_customers([]) == 0


@pytest.mark.integration
def test_tables_index_updated_at(simulator_engine: Engine) -> None:
    inspector = inspect(simulator_engine)

    for table in ("customers", "orders"):
        indexes = inspector.get_indexes(table, schema=SOURCE_SCHEMA)
        assert any(index["column_names"] == ["updated_at"] for index in indexes)


@pytest.mark.integration
def test_pipeline_role_can_read_but_not_write_the_source(
    database: Database, sink: PostgresSink, catalog: tuple[list[Customer], list[Product]]
) -> None:
    sink.publish_customers(catalog[0][:5])
    pipeline = database.engine_for("datapulse_pipeline")
    try:
        with pipeline.connect() as connection:
            count = connection.execute(text(f"select count(*) from {SOURCE_SCHEMA}.customers"))
            assert count.scalar_one() == 5
        with (
            pytest.raises(ProgrammingError, match="permission denied"),
            pipeline.begin() as connection,
        ):
            connection.execute(text(f"delete from {SOURCE_SCHEMA}.customers"))
    finally:
        pipeline.dispose()


@pytest.mark.integration
@pytest.mark.parametrize("role", ["datapulse_api", "datapulse_agent", "datapulse_executor"])
def test_other_roles_cannot_see_the_source(
    database: Database, simulator_engine: Engine, role: str
) -> None:
    engine = database.engine_for(role)
    try:
        with (
            pytest.raises(ProgrammingError, match="permission denied"),
            engine.connect() as connection,
        ):
            connection.execute(text(f"select count(*) from {SOURCE_SCHEMA}.orders"))
    finally:
        engine.dispose()


@pytest.mark.integration
def test_simulator_role_cannot_read_the_metadata(migrated: Database) -> None:
    engine = migrated.engine_for("datapulse_simulator")
    try:
        with (
            pytest.raises(ProgrammingError, match="permission denied"),
            engine.connect() as connection,
        ):
            connection.execute(text("select count(*) from public.incidents"))
    finally:
        engine.dispose()


@pytest.mark.integration
def test_create_tables_requires_the_bootstrapped_schema(database: Database) -> None:
    admin = database.admin_engine()
    simulator = database.engine_for("datapulse_simulator")
    try:
        with admin.begin() as connection:
            connection.execute(text(f"alter schema {SOURCE_SCHEMA} rename to shopflow_src_away"))
        with pytest.raises(ConfigurationError, match=r"init\.sql"):
            PostgresSink(simulator).create_tables()
    finally:
        with admin.begin() as connection:
            connection.execute(text(f"alter schema shopflow_src_away rename to {SOURCE_SCHEMA}"))
        admin.dispose()
        simulator.dispose()
