"""Backfill through the same REST and CSV connectors used for ingestion."""

from datetime import date
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from datapulse_core.errors import InvalidInputError, WarehouseError
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_ingestion.backfill import Backfiller
from datapulse_ingestion.sources import CsvSource, RestSource
from datapulse_ingestion.writer import RawWriter

pytestmark = pytest.mark.unit

DAY = date(2026, 11, 26)
NEXT_DAY = date(2026, 11, 27)


class Record(BaseModel):
    id: int


def _payment(payment_id: int | str, day: date, status: str = "old") -> dict[str, str | int]:
    return {
        "id": payment_id,
        "status": status,
        "created_at": f"{day}T08:00:00Z",
        "updated_at": "2026-11-28T08:00:00Z",
    }


def test_rest_backfill_replaces_the_day_across_pages_and_can_clear_it() -> None:
    rows = [_payment(1, DAY), _payment(2, NEXT_DAY), _payment(3, DAY)]

    def respond(request: httpx.Request) -> httpx.Response:
        assert "since" not in request.url.params
        index = int(request.url.params.get("cursor", "0"))
        next_cursor = str(index + 1) if index + 1 < len(rows) else None
        return httpx.Response(
            200, json={"data": rows[index : index + 1], "next_cursor": next_cursor}
        )

    with (
        DuckDBWarehouse() as warehouse,
        httpx.Client(transport=httpx.MockTransport(respond), base_url="http://test") as client,
    ):
        source = RestSource(client, contract=Record)
        writer = RawWriter(warehouse)
        for batch in source.extract(None, "original"):
            writer.write("payments", batch)
        backfiller = Backfiller(writer, {"payments": source})
        rows[:] = [_payment(1, DAY, "new"), _payment(2, NEXT_DAY, "changed"), _payment(4, DAY)]

        for _ in range(2):
            assert backfiller.backfill("payments", DAY) == 2
            assert warehouse.query("select id, status from raw.payments order by id").rows == (
                (1, "new"),
                (2, "old"),
                (4, "old"),
            )

        rows[:] = [_payment(2, NEXT_DAY)]
        assert backfiller.backfill("payments", DAY) == 0
        assert warehouse.query("select id, _batch_id from raw.payments").rows == (
            (2, "original-00001"),
        )


def test_rest_backfill_rolls_back_the_whole_partition_on_a_failed_insert() -> None:
    rows = [_payment(1, DAY)]

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("cursor") is not None:
            return httpx.Response(200, json={"data": [_payment("invalid", DAY)]})
        cursor = "next" if len(rows) > 1 else None
        return httpx.Response(200, json={"data": rows[:1], "next_cursor": cursor})

    with (
        DuckDBWarehouse() as warehouse,
        httpx.Client(transport=httpx.MockTransport(respond), base_url="http://test") as client,
    ):
        source = RestSource(client, contract=Record)
        writer = RawWriter(warehouse)
        for batch in source.extract(None, "original"):
            writer.write("payments", batch)
        before = warehouse.query("select * from raw.payments").rows
        rows[:] = [_payment(1, DAY, "new"), _payment("invalid", DAY)]

        with pytest.raises(WarehouseError, match=r"(?i)could not convert"):
            Backfiller(writer, {"payments": source}).backfill("payments", DAY)

        assert warehouse.query("select * from raw.payments").rows == before


def test_csv_backfill_replays_processed_files_without_updating_markers(tmp_path: Path) -> None:
    first = tmp_path / "first.csv"
    second = tmp_path / "second.csv"
    header = "id,created_at,updated_at,name\n"
    first.write_text(header + f"1,{DAY},{DAY},original\n", encoding="utf-8")
    second.write_text(
        header + f"2,{NEXT_DAY},{NEXT_DAY},untouched\n3,{DAY},{DAY},from processed file\n",
        encoding="utf-8",
    )
    source = CsvSource(tmp_path, contract=Record, name="products")
    with DuckDBWarehouse() as warehouse:
        writer = RawWriter(warehouse)
        for batch in source.extract(None, "original"):
            writer.write("products", batch)
        assert source.pending_files() == []
        first.write_text(header + f"1,{DAY},{DAY},new\n", encoding="utf-8")

        assert Backfiller(writer, {"products": source}).backfill("products", DAY) == 2

        assert source.pending_files() == [first]
        assert warehouse.query("select id, name from raw.products order by id").rows == (
            ("1", "new"),
            ("2", "untouched"),
            ("3", "from processed file"),
        )


@pytest.mark.parametrize("dataset", ["payments", "products"])
def test_backfill_rejects_a_country_for_datasets_without_a_country(dataset: str) -> None:
    with (
        DuckDBWarehouse() as warehouse,
        pytest.raises(InvalidInputError, match="does not have a country"),
    ):
        Backfiller(RawWriter(warehouse), {}).backfill(dataset, DAY, country="MX")
