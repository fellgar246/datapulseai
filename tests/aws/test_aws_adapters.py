"""Contract and unit tests for AWS adapters: AthenaWarehouse, BedrockProvider, S3, and SNS."""

import json
from datetime import UTC, datetime
from io import BytesIO
from typing import Any

import pytest

from datapulse_agents.llm.bedrock import BedrockProvider
from datapulse_core.errors import InvalidInputError, PermissionDeniedError
from datapulse_core.events import plan_executed_event
from datapulse_core.ids import new_id
from datapulse_core.interfaces import (
    LLMMessage,
    LLMRequest,
    PartitionSpec,
    Source,
    TableRef,
    ToolSpec,
)
from datapulse_core.notifiers.sns import SnsNotifier
from datapulse_core.warehouse.athena import AthenaWarehouse
from datapulse_ingestion.sources.s3 import S3LandingSource
from datapulse_quality.compiler import compile_rule
from datapulse_quality.schema import RangeRule


class FakeAthenaClient:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def start_query_execution(self, **kwargs: Any) -> dict[str, Any]:
        self.queries.append(str(kwargs["QueryString"]))
        return {"QueryExecutionId": f"qid-{len(self.queries)}"}

    def get_query_execution(self, **_kwargs: Any) -> dict[str, Any]:
        return {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}}

    def get_query_results(self, **_kwargs: Any) -> dict[str, Any]:
        return {
            "ResultSet": {
                "ResultSetMetadata": {"ColumnInfo": [{"Name": "order_id"}, {"Name": "amount"}]},
                "Rows": [
                    {"Data": [{"VarCharValue": "order_id"}, {"VarCharValue": "amount"}]},
                    {"Data": [{"VarCharValue": "1"}, {"VarCharValue": "120.5"}]},
                ],
            }
        }


def test_athena_warehouse_query_clone_and_athena_rule_compilation() -> None:
    client = FakeAthenaClient()
    wh = AthenaWarehouse(
        workgroup="datapulse-demo",
        output_location="s3://bucket/results/",
        client=client,
        poll_interval_s=0.0,
    )

    res = wh.query("SELECT order_id, amount FROM raw.orders", limit=10)
    assert res.columns == ("order_id", "amount")
    assert res.rows == (("1", "120.5"),)
    assert res.truncated is False

    cloned = wh.clone_partition(
        TableRef("marts", "daily_revenue"), PartitionSpec({"country": "MX"}), "sandbox"
    )
    assert cloned == TableRef("sandbox", "daily_revenue")
    assert any("CREATE TABLE sandbox.daily_revenue" in q for q in client.queries)

    with pytest.raises(InvalidInputError, match="protected schema"):
        wh.clone_partition(TableRef("raw", "orders"), PartitionSpec(), "marts")

    rule = RangeRule(
        id="marts.daily_revenue.range",
        type="range",
        column="revenue",
        min=0,
        max=500,
        severity="high",
    )
    compiled = compile_rule(TableRef("marts", "daily_revenue"), rule, dialect="athena")
    assert '"marts"."daily_revenue"' in compiled.sql
    assert "query_table" not in compiled.sql


def test_bedrock_provider_converse_tool_calls_and_allowlist() -> None:
    class FakeBedrock:
        def converse(self, **_kwargs: Any) -> dict[str, Any]:
            return {
                "output": {
                    "message": {
                        "content": [
                            {"text": "Checking revenue"},
                            {
                                "toolUse": {
                                    "toolUseId": "tu_1",
                                    "name": "run_sql_readonly",
                                    "input": {"query": "SELECT 1"},
                                }
                            },
                        ]
                    }
                },
                "usage": {"inputTokens": 200, "outputTokens": 50},
            }

    provider = BedrockProvider(client=FakeBedrock())
    req = LLMRequest(
        model="anthropic.claude-sonnet-4-6-20250514-v1:0",
        system="Investigate.",
        messages=[LLMMessage(role="user", content="check revenue")],
        tools=[
            ToolSpec(
                name="run_sql_readonly", description="Run SQL", input_schema={"type": "object"}
            )
        ],
        max_tokens=512,
    )
    resp = provider.complete(req)
    assert resp.content == "Checking revenue"
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].id == "tu_1"
    assert resp.usage.input_tokens == 200
    assert resp.cost_usd > 0

    disallowed = req.model_copy(update={"model": "meta.llama3-not-allowed"})
    with pytest.raises(PermissionDeniedError, match="allowlist"):
        provider.complete(disallowed)


def test_s3_landing_source_and_sns_notifier() -> None:
    t1 = datetime(2026, 12, 10, tzinfo=UTC)
    t2 = datetime(2026, 12, 12, tzinfo=UTC)
    objects = {
        "orders/batch_01.jsonl": (
            t1,
            b'{"order_id": 1, "amount": 10}\n{"order_id": 2, "amount": 20}\n',
        ),
        "orders/batch_02.csv": (t2, b"order_id,amount\n3,30\n"),
    }

    class FakeS3:
        def list_objects_v2(self, **_kwargs: Any) -> dict[str, Any]:
            return {
                "Contents": [
                    {"Key": k, "LastModified": ts} for k, (ts, _) in sorted(objects.items())
                ]
            }

        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            return {"Body": BytesIO(objects[kwargs["Key"]][1])}

    src = S3LandingSource(name="source.orders", bucket="landing", prefix="orders/", client=FakeS3())
    assert isinstance(src, Source)
    all_batches = list(src.extract(since=None, batch_id="b1"))
    assert len(all_batches) == 1
    assert len(all_batches[0].records) == 3

    inc_batches = list(src.extract(since=t1, batch_id="b2"))
    assert len(inc_batches) == 1
    assert len(inc_batches[0].records) == 1
    assert inc_batches[0].records[0]["order_id"] == "3"

    published: list[dict[str, Any]] = []

    class FakeSns:
        def publish(self, **kwargs: Any) -> dict[str, Any]:
            published.append(kwargs)
            return {"MessageId": "msg-1"}

    notifier = SnsNotifier("arn:aws:sns:us-east-1:123456789012:datapulse", client=FakeSns())
    ev = plan_executed_event(plan_id=new_id(), outcome="promoted")
    notifier.notify(ev)
    assert len(published) == 1
    assert published[0]["MessageAttributes"]["event_name"]["StringValue"] == "plan.executed"
    assert json.loads(published[0]["Message"])["payload"]["outcome"] == "promoted"
