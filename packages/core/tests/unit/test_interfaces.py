"""Tests for interface value types and protocol conformance."""

import pytest
from pydantic import ValidationError

from datapulse_core.interfaces import (
    ColumnSchema,
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMUsage,
    Notifier,
    PartitionSpec,
    QueryResult,
    TableRef,
    TaskQueue,
    ToolCall,
    Warehouse,
)
from datapulse_core.models import DomainEvent
from datapulse_core.testing import InlineTaskQueue, InMemoryNotifier
from datapulse_core.warehouse.duckdb import DuckDBWarehouse


@pytest.mark.unit
def test_table_ref_parses_and_renders_qualified_names() -> None:
    ref = TableRef.parse("staging.stg_orders")

    assert ref == TableRef(schema="staging", name="stg_orders")
    assert ref.qualified == "staging.stg_orders"
    assert str(ref) == "staging.stg_orders"


@pytest.mark.unit
@pytest.mark.parametrize("value", ["orders", "a.b.c", "staging.", ".orders", "raw.or ders"])
def test_table_ref_rejects_invalid_names(value: str) -> None:
    with pytest.raises(ValueError, match=r"schema\.table"):
        TableRef.parse(value)


@pytest.mark.unit
def test_table_ref_rejects_unsafe_identifiers() -> None:
    with pytest.raises(ValueError, match="identifier"):
        TableRef(schema="raw", name='orders"; drop table x; --')


@pytest.mark.unit
def test_partition_spec_validates_column_names() -> None:
    assert PartitionSpec({"country": "MX"}).values == {"country": "MX"}
    assert PartitionSpec().values == {}
    with pytest.raises(ValueError, match="identifier"):
        PartitionSpec({"1=1 or country": "MX"})


@pytest.mark.unit
def test_query_result_exposes_rows_as_dicts() -> None:
    result = QueryResult(columns=("id", "name"), rows=((1, "a"), (2, "b")), truncated=False)

    assert result.row_count == 2
    assert result.as_dicts() == [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]


@pytest.mark.unit
def test_column_schema_is_immutable() -> None:
    column = ColumnSchema(name="id", data_type="BIGINT", nullable=False, ordinal=1)

    with pytest.raises(AttributeError):
        column.name = "other"  # type: ignore[misc]


@pytest.mark.unit
def test_llm_types_validate_and_total_tokens() -> None:
    request = LLMRequest(
        model="claude-haiku-5-5",
        messages=[LLMMessage(role="user", content="Classify this incident")],
        max_tokens=256,
    )
    response = LLMResponse(
        model=request.model,
        content="investigate",
        tool_calls=[ToolCall(id="t1", name="get_lineage", arguments={"node": "raw.orders"})],
        usage=LLMUsage(input_tokens=120, output_tokens=8),
        cost_usd=0.0002,
    )

    assert response.usage.total_tokens == 128
    assert request.temperature == 0.0
    with pytest.raises(ValidationError):
        LLMRequest(model="m", messages=[], max_tokens=0)


@pytest.mark.unit
def test_concrete_implementations_satisfy_the_protocols() -> None:
    warehouse = DuckDBWarehouse()
    try:
        assert isinstance(warehouse, Warehouse)
    finally:
        warehouse.close()
    assert isinstance(InMemoryNotifier(), Notifier)
    assert isinstance(InlineTaskQueue(), TaskQueue)


@pytest.mark.unit
def test_domain_events_have_ids_and_utc_timestamps() -> None:
    event = DomainEvent(name="incident.opened", payload={"incident_id": "inc-1"})

    assert event.event_id.version == 7
    assert event.occurred_at.tzinfo is not None
    with pytest.raises(ValidationError):
        DomainEvent(name="incident.exploded", payload={})  # type: ignore[arg-type]
