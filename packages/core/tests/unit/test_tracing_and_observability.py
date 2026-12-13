"""Unit tests for OpenTelemetry tracing, log trace_id correlation, and observability assets."""

import json
from io import StringIO
from pathlib import Path

import httpx
import yaml

from datapulse_core.logging import configure_logging, get_logger
from datapulse_core.tracing import (
    InMemorySpanExporter,
    OtlpHttpSpanExporter,
    configure_tracing,
    current_trace_id,
    start_span,
)


def test_nested_spans_share_trace_id_and_bind_trace_id_to_structured_logs() -> None:
    exporter = InMemorySpanExporter()
    configure_tracing(exporter=exporter)
    buf = StringIO()
    configure_logging("INFO", stream=buf)
    logger = get_logger("test.tracing")

    try:
        with start_span("rca.run", attributes={"incident_id": "inc-1"}):
            root_trace = current_trace_id()
            assert root_trace is not None
            logger.info("rca_started")
            with start_span("agent.tool.run_sql_readonly", attributes={"tool": "run_sql_readonly"}):
                assert current_trace_id() == root_trace
                logger.info("tool_called")
    finally:
        configure_tracing(exporter=None)

    assert len(exporter.spans) == 2
    child, parent = exporter.spans[0], exporter.spans[1]
    assert child.name == "agent.tool.run_sql_readonly"
    assert parent.name == "rca.run"
    assert child.trace_id == parent.trace_id
    assert child.parent_span_id == parent.span_id

    records = [json.loads(line) for line in buf.getvalue().strip().splitlines()]
    assert len(records) == 2
    assert all(rec["trace_id"] == parent.trace_id for rec in records)


def test_otlp_http_exporter_posts_valid_resource_spans() -> None:
    captured: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/v1/traces")
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200)

    exporter = OtlpHttpSpanExporter(
        "http://otel.test:4318",
        service_name="datapulse-api",
        transport=httpx.MockTransport(handler),
    )
    configure_tracing(exporter=exporter)
    try:
        with start_span("http GET /api/v1/incidents"):
            pass
    finally:
        configure_tracing(exporter=None)

    assert len(captured) == 1
    resource_spans = captured[0]["resourceSpans"]
    assert isinstance(resource_spans, list)
    assert len(resource_spans) == 1


def test_observability_configs_and_grafana_dashboards_are_valid() -> None:
    repo = Path(__file__).resolve().parents[4]
    collector = yaml.safe_load((repo / "infra/otel/collector.yaml").read_text(encoding="utf-8"))
    assert "otlp" in collector["receivers"]

    prom = yaml.safe_load((repo / "infra/prometheus/prometheus.yml").read_text(encoding="utf-8"))
    assert any(j["job_name"] == "datapulse-api" for j in prom["scrape_configs"])

    rel_dash = json.loads(
        (repo / "infra/grafana/dashboards/data-reliability.json").read_text(encoding="utf-8")
    )
    assert rel_dash["title"] == "Data reliability"
    assert len(rel_dash["panels"]) >= 4

    agent_dash = json.loads(
        (repo / "infra/grafana/dashboards/agents-and-cost.json").read_text(encoding="utf-8")
    )
    assert agent_dash["title"] == "Agents & cost"
    assert len(agent_dash["panels"]) >= 4
