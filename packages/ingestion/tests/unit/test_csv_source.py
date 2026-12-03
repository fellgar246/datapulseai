"""Tests for `CsvSource`: landing files read in batches, each file once."""

import json
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel

from datapulse_core.interfaces import Source
from datapulse_ingestion.sources import CsvSource, FileMarkerStore, ProcessedMarkers
from datapulse_ingestion.sources.csv import EXTRA_FIELDS, MARKERS_DIR

NOW = datetime(2026, 1, 6, 12, tzinfo=UTC)


class Product(BaseModel):
    product_id: int
    name: str


class InMemoryMarkers:
    def __init__(self) -> None:
        self.marked: list[tuple[str, str, str]] = []

    def is_processed(self, name: str, sha256: str) -> bool:
        return any((n, s) == (name, sha256) for n, s, _ in self.marked)

    def mark_processed(self, name: str, sha256: str, batch_id: str) -> None:
        self.marked.append((name, sha256, batch_id))


@pytest.fixture
def landing(tmp_path: Path) -> Path:
    directory = tmp_path / "products"
    directory.mkdir()
    return directory


def _write(directory: Path, name: str, *lines: str) -> Path:
    path = directory / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _source(directory: Path, **kwargs: object) -> CsvSource:
    return CsvSource(directory, contract=Product, now=lambda: NOW, **kwargs)  # pyright: ignore[reportArgumentType]


@pytest.mark.unit
def test_files_are_read_in_name_order_and_split_into_batches(landing: Path) -> None:
    _write(landing, "2026-01-06.csv", "product_id,name", "3,c")
    _write(landing, "2026-01-05.csv", "product_id,name", "1,a", "2,", "4,d")

    batches = list(_source(landing, batch_size=2).extract(None, "run-1"))

    assert [b.batch_id for b in batches] == [
        "run-1-2026-01-05-00000",
        "run-1-2026-01-05-00001",
        "run-1-2026-01-06-00000",
    ]
    assert [list(b.records) for b in batches] == [
        [{"product_id": "1", "name": "a"}, {"product_id": "2", "name": None}],
        [{"product_id": "4", "name": "d"}],
        [{"product_id": "3", "name": "c"}],
    ]
    assert all(b.source == "products" and b.extracted_at == NOW for b in batches)


@pytest.mark.unit
def test_each_file_is_processed_once(landing: Path) -> None:
    _write(landing, "2026-01-05.csv", "product_id,name", "1,a")
    source = _source(landing)

    assert len(list(source.extract(None, "run-1"))) == 1
    assert list(source.extract(None, "run-2")) == []
    assert list(_source(landing).extract(None, "run-3")) == []  # markers persist
    _write(landing, "2026-01-06.csv", "product_id,name", "2,b")
    assert [b.batch_id for b in source.extract(None, "run-4")] == ["run-4-2026-01-06-00000"]


@pytest.mark.unit
def test_a_replaced_file_is_read_again_but_an_identical_copy_is_not(landing: Path) -> None:
    _write(landing, "2026-01-05.csv", "product_id,name", "1,a")
    source = _source(landing)
    list(source.extract(None, "run-1"))

    _write(landing, "2026-01-05.csv", "product_id,name", "1,a")
    assert list(source.extract(None, "run-2")) == []
    _write(landing, "2026-01-05.csv", "product_id,name", "1,renamed")
    [batch] = source.extract(None, "run-3")
    assert list(batch.records) == [{"product_id": "1", "name": "renamed"}]


@pytest.mark.unit
def test_a_file_is_marked_only_after_its_batches_are_handled(landing: Path) -> None:
    _write(landing, "2026-01-05.csv", "product_id,name", "1,a", "2,b")
    _write(landing, "2026-01-06.csv", "product_id,name", "3,c")
    markers = InMemoryMarkers()
    source = _source(landing, markers=markers, batch_size=1)

    batches = source.extract(None, "run-1")
    assert isinstance(batches, Generator)
    next(batches)
    next(batches)
    assert markers.marked == []  # the caller may still fail on the second batch
    next(batches)
    assert [name for name, _, _ in markers.marked] == ["2026-01-05.csv"]
    batches.close()  # the caller stops before handling 2026-01-06

    assert [p.name for p in source.pending_files()] == ["2026-01-06.csv"]
    assert [b.batch_id for b in source.extract(None, "run-1")] == ["run-1-2026-01-06-00000"]
    assert [b for _, _, b in markers.marked] == ["run-1", "run-1"]


@pytest.mark.unit
def test_files_without_rows_are_marked_without_a_batch(landing: Path) -> None:
    _write(landing, "2026-01-05.csv", "product_id,name")
    (landing / "2026-01-06.csv").write_bytes(b"")
    source = _source(landing)

    assert list(source.extract(None, "run-1")) == []
    assert source.pending_files() == []


@pytest.mark.unit
def test_only_visible_csv_files_are_read(landing: Path) -> None:
    _write(landing, "2026-01-05.csv", "product_id,name", "1,a")
    _write(landing, ".2026-01-06.csv", "product_id,name", "2,b")  # still being written
    _write(landing, "notes.txt", "product_id,name", "3,c")
    (landing / "folder.csv").mkdir()

    assert [p.name for p in _source(landing).pending_files()] == ["2026-01-05.csv"]


@pytest.mark.unit
def test_a_missing_directory_has_no_files(tmp_path: Path) -> None:
    source = _source(tmp_path / "products")

    assert list(source.extract(None, "run-1")) == []
    assert source.pending_files() == []


@pytest.mark.unit
def test_ragged_rows_and_a_byte_order_mark_are_kept_visible(landing: Path) -> None:
    (landing / "2026-01-05.csv").write_bytes("﻿product_id,name\n1\n2,b,surplus,more\n".encode())

    [batch] = _source(landing).extract(None, "run-1")

    assert list(batch.records) == [
        {"product_id": "1", "name": None},
        {"product_id": "2", "name": "b", EXTRA_FIELDS: ["surplus", "more"]},
    ]


@pytest.mark.unit
def test_since_is_ignored(landing: Path) -> None:
    _write(landing, "2026-01-05.csv", "product_id,name", "1,a")

    assert len(list(_source(landing).extract(datetime(2030, 1, 1, tzinfo=UTC), "run-1"))) == 1


@pytest.mark.unit
def test_file_markers_record_the_file_hash_and_batch(landing: Path) -> None:
    _write(landing, "2026-01-05.csv", "product_id,name", "1,a")
    list(_source(landing).extract(None, "run-1"))

    [marker] = (landing / MARKERS_DIR).iterdir()
    content = json.loads(marker.read_text(encoding="utf-8"))
    assert content["file"] == "2026-01-05.csv"
    assert marker.name == f"2026-01-05.csv.{content['sha256']}.json"
    assert content["batch_id"] == "run-1"
    assert content["processed_at"] == NOW.isoformat()


@pytest.mark.unit
def test_a_failed_marker_write_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FileMarkerStore(tmp_path / "markers")

    def fail(*_: object, **__: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("datapulse_ingestion.sources.csv.json.dump", fail)
    with pytest.raises(OSError, match="disk full"):
        store.mark_processed("a.csv", "abc", "run-1")

    assert list((tmp_path / "markers").iterdir()) == []
    assert not store.is_processed("a.csv", "abc")


@pytest.mark.unit
def test_csv_source_satisfies_the_interfaces(landing: Path) -> None:
    source = _source(landing, name="catalog")

    assert isinstance(source, Source)
    assert isinstance(FileMarkerStore(landing), ProcessedMarkers)
    assert isinstance(InMemoryMarkers(), ProcessedMarkers)
    assert source.contract() is Product
    assert source.name == "catalog"
    with pytest.raises(ValueError, match="batch_size"):
        _source(landing, batch_size=0)
