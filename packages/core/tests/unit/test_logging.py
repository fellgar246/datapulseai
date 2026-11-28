"""Tests for structured JSON logging."""

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from datapulse_core.logging import bind_context, configure_logging, get_logger


@pytest.fixture
def stream() -> Iterator[io.StringIO]:
    buffer = io.StringIO()
    configure_logging(level="DEBUG", stream=buffer)
    yield buffer
    configure_logging(level="INFO")


def _records(buffer: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in buffer.getvalue().splitlines() if line]


@pytest.mark.unit
def test_logs_are_json_with_standard_fields(stream: io.StringIO) -> None:
    get_logger("datapulse.test").info("check_completed", dataset="staging.orders", passed=3)

    (record,) = _records(stream)
    assert record["event"] == "check_completed"
    assert record["level"] == "info"
    assert record["logger"] == "datapulse.test"
    assert record["dataset"] == "staging.orders"
    assert record["passed"] == 3
    assert record["timestamp"].endswith("Z")


@pytest.mark.unit
def test_bound_context_adds_trace_id_and_is_removed_afterwards(stream: io.StringIO) -> None:
    log = get_logger("datapulse.test")

    with bind_context(trace_id="trace-123", incident_id="inc-1"):
        log.info("inside")
    log.info("outside")

    inside, outside = _records(stream)
    assert inside["trace_id"] == "trace-123"
    assert inside["incident_id"] == "inc-1"
    assert "trace_id" not in outside
    assert "incident_id" not in outside


@pytest.mark.unit
def test_none_context_values_are_skipped(stream: io.StringIO) -> None:
    with bind_context(trace_id="trace-1", agent_run_id=None):
        get_logger().info("event")

    (record,) = _records(stream)
    assert record["trace_id"] == "trace-1"
    assert "agent_run_id" not in record


@pytest.mark.unit
def test_standard_library_logs_are_rendered_as_json(stream: io.StringIO) -> None:
    with bind_context(trace_id="trace-std"):
        logging.getLogger("third_party").warning("disk %s", "almost full")

    (record,) = _records(stream)
    assert record["event"] == "disk almost full"
    assert record["level"] == "warning"
    assert record["logger"] == "third_party"
    assert record["trace_id"] == "trace-std"


@pytest.mark.unit
def test_level_filters_lower_records() -> None:
    buffer = io.StringIO()
    configure_logging(level="WARNING", stream=buffer)
    try:
        log = get_logger("datapulse.test")
        log.info("hidden")
        log.warning("shown")
    finally:
        configure_logging(level="INFO")

    assert [record["event"] for record in _records(buffer)] == ["shown"]


@pytest.mark.unit
def test_exceptions_are_serialized(stream: io.StringIO) -> None:
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        get_logger().exception("failed")

    (record,) = _records(stream)
    assert record["event"] == "failed"
    assert record["level"] == "error"
    assert record["exception"][0]["exc_type"] == "RuntimeError"
    assert record["exception"][0]["exc_value"] == "boom"


@pytest.mark.unit
def test_configure_logging_rejects_unknown_levels() -> None:
    with pytest.raises(ValueError, match="VERBOSE"):
        configure_logging(level="VERBOSE")
