from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from dagster import ExecuteInProcessResult, materialize
from sqlalchemy import Engine, create_engine

from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_dagster_shopflow.assets.raw import RAW_ASSETS, payments, products
from datapulse_dagster_shopflow.hooks import PipelineMetadata
from datapulse_dagster_shopflow.openlineage import OpenLineageEmitter
from datapulse_lineage.ingest.openlineage import RunEvent

pytestmark = pytest.mark.unit

INITIAL = datetime(2026, 1, 5, 1, tzinfo=UTC)
LATER = INITIAL + timedelta(hours=1)


@pytest.fixture
def metadata_store() -> Mock:
    metadata = Mock(spec=PipelineMetadata)
    metadata.contract_policy.return_value = "warn"
    return metadata


@pytest.fixture
def lineage() -> Iterator[tuple[OpenLineageEmitter, list[RunEvent]]]:
    events: list[RunEvent] = []

    def collect(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/lineage/events"
        events.append(RunEvent.model_validate_json(request.content))
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(collect)) as client:
        yield OpenLineageEmitter(client, "http://lineage.test/api/v1/lineage/events"), events


@pytest.fixture
def pipeline_db() -> Iterator[Engine]:
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("attach database ':memory:' as shopflow_src")
        for table in ("orders", "customers"):
            connection.exec_driver_sql(
                f"create table shopflow_src.{table} "
                "(id integer primary key, created_at text, updated_at text)"
            )
            connection.exec_driver_sql(
                f"insert into shopflow_src.{table} values (?, ?, ?)",
                (1, str(INITIAL), str(INITIAL)),
            )
    yield engine
    engine.dispose()


def _metadata(result: ExecuteInProcessResult) -> dict[str, tuple[object, object]]:
    return {
        event.asset_key.path[-1]: (
            event.metadata["rows_written"].value,
            event.metadata["schema_hash"].value,
        )
        for entry in result.get_asset_materialization_events()
        if (event := entry.step_materialization_data.materialization) is not None
    }


def test_materialize_raw_assets_incrementally(
    tmp_path: Path,
    pipeline_db: Engine,
    metadata_store: Mock,
    lineage: tuple[OpenLineageEmitter, list[RunEvent]],
) -> None:
    warehouse_path = tmp_path / "warehouse.duckdb"
    landing_products = tmp_path / "products"
    landing_products.mkdir()
    (landing_products / "2026-01-05.csv").write_text(
        f"id,created_at,updated_at\n1,{INITIAL.isoformat()},{INITIAL.isoformat()}\n"
    )
    requests: list[str | None] = []

    def api(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/payments"
        since = request.url.params.get("since")
        requests.append(since)
        timestamp = INITIAL if since is None else LATER
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": len(requests),
                        "created_at": INITIAL.isoformat(),
                        "updated_at": timestamp.isoformat(),
                    }
                ]
            },
        )

    with httpx.Client(
        base_url="http://payments.test", transport=httpx.MockTransport(api)
    ) as client:
        resources = {
            "warehouse": lambda: DuckDBWarehouse(warehouse_path),
            "pipeline_db": pipeline_db,
            "landing_dir": tmp_path,
            "payments_api_url": client,
            "pipeline_metadata": metadata_store,
            "openlineage": lineage[0],
        }
        first_run = materialize(RAW_ASSETS, resources=resources)
        assert first_run.success
        first_metadata = _metadata(first_run)
        assert set(first_metadata) == {"orders", "customers", "products", "payments"}
        with DuckDBWarehouse(warehouse_path, read_only=True) as warehouse:
            for table, (rows, digest) in first_metadata.items():
                assert rows == 1
                assert isinstance(digest, str)
                assert len(digest) == 64
                assert warehouse.query(f"select _schema_hash from raw.{table}").rows == ((digest,),)

        with pipeline_db.begin() as connection:
            connection.exec_driver_sql(
                "insert into shopflow_src.orders values (?, ?, ?)", (2, str(INITIAL), str(LATER))
            )
        second_run = materialize(RAW_ASSETS, resources=resources, tags={"tick": "1"})

    assert second_run.success
    attempts: dict[str, list[RunEvent]] = {}
    for event in lineage[1]:
        attempts.setdefault(str(event.run.run_id), []).append(event)
    assert len(attempts) == 8
    assert {event.job.name for event in lineage[1]} == {
        "raw.orders",
        "raw.customers",
        "raw.products",
        "raw.payments",
    }
    for start, complete in attempts.values():
        assert (start.event_type, complete.event_type) == ("START", "COMPLETE")
        assert start.event_time <= complete.event_time
        assert start.job.name == complete.job.name == start.outputs[0].name
        assert start.inputs[0].name == start.job.name.replace("raw.", "source.")
    assert second_run.dagster_run.tags["tick"] == "1"
    assert requests == [None, INITIAL.isoformat()]
    assert _metadata(second_run) == {
        "orders": (1, first_metadata["orders"][1]),
        "customers": (0, None),
        "products": (0, None),
        "payments": (1, first_metadata["payments"][1]),
    }
    with DuckDBWarehouse(warehouse_path, read_only=True) as warehouse:
        for table in ("orders", "payments"):
            assert warehouse.query(f"select id from raw.{table} order by id").rows == ((1,), (2,))


def test_failed_payment_page_does_not_advance_watermark(
    tmp_path: Path, metadata_store: Mock, lineage: tuple[OpenLineageEmitter, list[RunEvent]]
) -> None:
    warehouse_path = tmp_path / "warehouse.duckdb"
    fail_second_page = True

    def api(request: httpx.Request) -> httpx.Response:
        assert "since" not in request.url.params
        second_page = "cursor" in request.url.params
        if second_page and fail_second_page:
            return httpx.Response(400)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": 2 if second_page else 1,
                        "created_at": INITIAL.isoformat(),
                        "updated_at": INITIAL.isoformat(),
                    }
                ],
                "next_cursor": None if second_page else "second",
            },
        )

    with httpx.Client(
        base_url="http://payments.test", transport=httpx.MockTransport(api)
    ) as client:
        resources = {
            "warehouse": lambda: DuckDBWarehouse(warehouse_path),
            "payments_api_url": client,
            "pipeline_metadata": metadata_store,
            "openlineage": lineage[0],
        }
        failed_run = materialize([payments], resources=resources, raise_on_error=False)
        assert not failed_run.success
        with DuckDBWarehouse(warehouse_path, read_only=True) as warehouse:
            assert warehouse.list_tables("raw") == []

        fail_second_page = False
        retry = materialize([payments], resources=resources)
    assert retry.success
    start, fail, retry_start, complete = lineage[1]
    assert [start.event_type, fail.event_type, retry_start.event_type, complete.event_type] == [
        "START",
        "FAIL",
        "START",
        "COMPLETE",
    ]
    assert start.run.run_id == fail.run.run_id
    assert retry_start.run.run_id == complete.run.run_id
    assert start.run.run_id != retry_start.run.run_id
    assert _metadata(retry)["payments"][0] == 2


def test_products_can_replay_a_file_after_its_marker_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, metadata_store: Mock
) -> None:
    warehouse_path = tmp_path / "warehouse.duckdb"
    landing_products = tmp_path / "products"
    landing_products.mkdir()
    (landing_products / "products.csv").write_text(
        f"id,created_at,updated_at\n1,{INITIAL.isoformat()},{INITIAL.isoformat()}\n"
    )
    resources = {
        "warehouse": lambda: DuckDBWarehouse(warehouse_path),
        "landing_dir": tmp_path,
        "pipeline_metadata": metadata_store,
        "openlineage": OpenLineageEmitter(),
    }

    def cannot_mark(*args: object) -> None:
        raise OSError("marker write failed")

    with monkeypatch.context() as patches:
        patches.setattr(
            "datapulse_ingestion.sources.csv.FileMarkerStore.mark_processed", cannot_mark
        )
        assert not materialize([products], resources=resources, raise_on_error=False).success
    with DuckDBWarehouse(warehouse_path, read_only=True) as warehouse:
        original = warehouse.query("select _batch_id from raw.products").rows
        assert len(original) == 1

    assert materialize([products], resources=resources).success
    with DuckDBWarehouse(warehouse_path, read_only=True) as warehouse:
        assert warehouse.query("select _batch_id from raw.products").rows == original
