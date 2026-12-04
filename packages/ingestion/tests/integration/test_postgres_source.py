"""Integration tests: `PostgresSource` reading the ShopFlow source schema as the pipeline role."""

import shutil
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import BaseModel, SecretStr
from sqlalchemy import Engine, text

from datapulse_core.errors import ConfigurationError
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_ingestion.backfill import Backfiller
from datapulse_ingestion.sources import PostgresSource
from datapulse_ingestion.writer import RawWriter
from datapulse_simulator.runner import Simulator, SimulatorSettings
from datapulse_simulator.sinks import PostgresPaymentStore, PostgresSink

pytestmark = pytest.mark.integration

SCENARIOS_DIR = Path(__file__).resolve().parents[4] / "evals" / "scenarios"
START = datetime(2026, 1, 5, tzinfo=UTC)
PROBE = "shopflow_src.ingestion_probe"


class Record(BaseModel):
    id: int


@pytest.fixture
def owner(database: Database) -> Iterator[Engine]:
    """Engine of the role that owns `shopflow_src`, which writes the test tables."""
    engine = database.engine_for("datapulse_simulator")
    yield engine
    with engine.begin() as connection:
        connection.execute(text(f"drop table if exists {PROBE}"))
    engine.dispose()


@pytest.fixture
def pipeline(database: Database) -> Iterator[Engine]:
    engine = database.engine_for("datapulse_pipeline")
    yield engine
    engine.dispose()


def _probe(owner: Engine, rows: Sequence[tuple[int, datetime | None]], *, key: bool = True) -> None:
    primary_key = " primary key" if key else ""
    with owner.begin() as connection:
        connection.execute(text(f"drop table if exists {PROBE}"))
        connection.execute(
            text(
                f"create table {PROBE} (id bigint{primary_key}, note text, updated_at timestamptz)"
            )
        )
        for row_id, updated_at in rows:
            connection.execute(
                text(f"insert into {PROBE} (id, note, updated_at) values (:id, 'n', :at)"),
                {"id": row_id, "at": updated_at},
            )


@pytest.mark.integration
def test_ties_on_the_cursor_are_neither_skipped_nor_repeated(
    owner: Engine, pipeline: Engine
) -> None:
    later = START + timedelta(hours=1)
    _probe(owner, [(i, START) for i in range(7, 0, -1)] + [(i, later) for i in (10, 9, 8)])
    source = PostgresSource(pipeline, PROBE, contract=Record, batch_size=3)

    batches = list(source.extract(None, "run-1"))

    assert [b.batch_id for b in batches] == [
        "run-1-00000",
        "run-1-00001",
        "run-1-00002",
        "run-1-00003",
    ]
    assert [[r["id"] for r in b.records] for b in batches] == [
        [1, 2, 3],
        [4, 5, 6],
        [7, 8, 9],
        [10],
    ]
    assert batches[0].records[0] == {"id": 1, "note": "n", "updated_at": START}
    assert all(b.source == "ingestion_probe" for b in batches)


@pytest.mark.integration
def test_only_rows_after_the_watermark_are_extracted(owner: Engine, pipeline: Engine) -> None:
    _probe(owner, [(1, START), (2, START + timedelta(hours=1)), (3, None)])
    source = PostgresSource(pipeline, PROBE, contract=Record)

    assert [r["id"] for b in source.extract(START, "run-1") for r in b.records] == [2]
    assert [r["id"] for b in source.extract(None, "run-2") for r in b.records] == [1, 2]
    assert list(source.extract(START + timedelta(hours=1), "run-3")) == []


@pytest.mark.integration
def test_a_full_last_batch_ends_with_an_empty_query(owner: Engine, pipeline: Engine) -> None:
    _probe(owner, [(1, START), (2, START)])

    batches = list(
        PostgresSource(pipeline, PROBE, contract=Record, batch_size=2).extract(None, "r")
    )

    assert [len(b.records) for b in batches] == [2]


@pytest.mark.integration
def test_columns_added_upstream_are_extracted(owner: Engine, pipeline: Engine) -> None:
    _probe(owner, [(1, START)])
    with owner.begin() as connection:
        connection.execute(text(f"alter table {PROBE} add column amount_cents bigint default 5"))

    [batch] = PostgresSource(pipeline, PROBE, contract=Record).extract(None, "run-1")

    assert batch.records[0]["amount_cents"] == 5


def test_postgres_backfill_replaces_only_the_requested_date_and_country(
    owner: Engine, pipeline: Engine
) -> None:
    _probe(owner, [(1, START), (2, START), (3, START)])
    with pipeline.begin() as connection:
        connection.execute(text("set time zone 'America/Mexico_City'"))
    with owner.begin() as connection:
        connection.execute(
            text(f"alter table {PROBE} add column created_at timestamptz, add column country text")
        )
        connection.execute(
            text(
                f"update {PROBE} set country = case when id = 2 then 'US' else 'MX' end, "
                "created_at = case when id = 3 then :later else :start end"
            ),
            {"start": START, "later": START + timedelta(days=1)},
        )
    source = PostgresSource(pipeline, PROBE, contract=Record, batch_size=1)
    with DuckDBWarehouse() as warehouse:
        writer = RawWriter(warehouse)
        for batch in source.extract(None, "original"):
            writer.write("orders", batch)
        with owner.begin() as connection:
            connection.execute(text(f"update {PROBE} set note = 'new', updated_at = null"))
            connection.execute(
                text(
                    f"insert into {PROBE} (id, note, created_at, country) "
                    "values (4, 'new', :start, 'MX')"
                ),
                {"start": START},
            )
        # Query the connector directly to verify it applies both filters before yielding batches.
        batches = source.extract_partition(START.date(), "probe", country="MX")
        assert [row["id"] for batch in batches for row in batch.records] == [1, 4]

        backfiller = Backfiller(writer, {"orders": source})
        assert backfiller.backfill("orders", START.date(), country="MX") == 2
        assert warehouse.query("select id, note from raw.orders order by id").rows == (
            (1, "new"),
            (2, "n"),
            (3, "n"),
            (4, "new"),
        )


@pytest.mark.integration
def test_a_table_without_a_primary_key_needs_key_columns(owner: Engine, pipeline: Engine) -> None:
    _probe(owner, [(2, START), (1, START)], key=False)

    with pytest.raises(ConfigurationError, match="no primary key"):
        list(PostgresSource(pipeline, PROBE, contract=Record).extract(None, "run-1"))
    source = PostgresSource(pipeline, PROBE, contract=Record, key_columns=["id"], batch_size=1)
    assert [r["id"] for b in source.extract(None, "run-1") for r in b.records] == [1, 2]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("table", "kwargs", "message"),
    [
        ("shopflow_src.missing", {}, "does not exist"),
        (PROBE, {"cursor_column": "changed_at"}, r"no column\(s\) changed_at"),
        (PROBE, {"key_columns": ["code"]}, r"no column\(s\) code"),
    ],
)
def test_missing_tables_and_columns_are_configuration_errors(
    owner: Engine, pipeline: Engine, table: str, kwargs: dict[str, object], message: str
) -> None:
    _probe(owner, [(1, START)])
    source = PostgresSource(pipeline, table, contract=Record, **kwargs)  # pyright: ignore[reportArgumentType]

    with pytest.raises(ConfigurationError, match=message):
        list(source.extract(None, "run-1"))


@pytest.fixture
def simulator(database: Database, owner: Engine, tmp_path: Path) -> Iterator[Simulator]:
    shutil.copytree(SCENARIOS_DIR, tmp_path / "scenarios")
    simulator = Simulator(
        SimulatorSettings(
            state_path=tmp_path / "sim.duckdb",
            scenarios_dir=tmp_path / "scenarios",
            start=START,
            customers=40,
            products=10,
            db_url=SecretStr(database.url_for("datapulse_simulator")),
            landing_dir=tmp_path / "landing",
        )
    )
    yield simulator
    # Leave empty source tables of the original shape for the other integration tests.
    PostgresSink(owner).reset()
    PostgresPaymentStore(owner).reset()


@pytest.mark.integration
def test_incremental_extraction_follows_the_simulated_orders(
    simulator: Simulator, pipeline: Engine
) -> None:
    orders = PostgresSource(pipeline, "shopflow_src.orders", contract=Record, batch_size=50)

    with DuckDBWarehouse() as warehouse:
        writer = RawWriter(warehouse)
        first_run = simulator.run(seed=4, ticks=6)
        first = []
        for batch in orders.extract(writer.watermark("orders", orders.name), "run-1"):
            writer.write("orders", batch)
            first.extend(batch.records)
        watermark = writer.watermark("orders", orders.name)
        assert watermark is not None
        later_ticks = simulator.tick(3)
        second = [r for b in orders.extract(watermark, "run-2") for r in b.records]

    assert len(first) == sum(r.published["orders"] for r in first_run)
    assert len(second) == sum(r.published["orders"] for r in later_ticks)
    assert {r["order_id"] for r in first}.isdisjoint(r["order_id"] for r in second)
    assert all(r["updated_at"] > watermark for r in second)
