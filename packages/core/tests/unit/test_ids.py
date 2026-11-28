"""Tests for time-ordered identifiers."""

import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from datapulse_core.ids import id_timestamp, new_id


@pytest.mark.unit
def test_new_id_is_a_version_7_uuid() -> None:
    value = new_id()

    assert isinstance(value, uuid.UUID)
    assert value.version == 7
    assert value.variant == uuid.RFC_4122


@pytest.mark.unit
def test_ids_are_unique_and_strictly_increasing() -> None:
    values = [new_id() for _ in range(10_000)]

    assert len(set(values)) == len(values)
    assert values == sorted(values)
    assert [str(v) for v in values] == sorted(str(v) for v in values)


@pytest.mark.unit
def test_ids_created_later_sort_after_earlier_ones() -> None:
    first = new_id()
    time.sleep(0.002)
    second = new_id()

    assert first < second
    assert id_timestamp(first) <= id_timestamp(second)


@pytest.mark.unit
def test_id_timestamp_matches_creation_time() -> None:
    before = datetime.now(UTC) - timedelta(milliseconds=5)
    value = new_id()
    after = datetime.now(UTC) + timedelta(milliseconds=5)

    assert before <= id_timestamp(value) <= after


@pytest.mark.unit
def test_id_timestamp_rejects_other_uuid_versions() -> None:
    with pytest.raises(ValueError, match="version 7"):
        id_timestamp(uuid.uuid4())


@pytest.mark.unit
def test_counter_overflow_moves_to_the_next_millisecond(monkeypatch: pytest.MonkeyPatch) -> None:
    from datapulse_core import ids

    future_ms = time.time_ns() // 1_000_000 + 60_000
    monkeypatch.setattr(ids, "_last_ms", future_ms)
    monkeypatch.setattr(ids, "_counter", ids._COUNTER_MAX)  # pyright: ignore[reportPrivateUsage]

    value = new_id()

    assert value.int >> 80 == future_ms + 1
