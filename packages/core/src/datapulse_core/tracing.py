"""Lightweight OpenTelemetry-compatible tracing with automatic `trace_id` log correlation."""

import secrets
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Protocol

import httpx

from datapulse_core.logging import bind_context, get_logger

__all__ = [
    "InMemorySpanExporter",
    "OtlpHttpSpanExporter",
    "SpanRecord",
    "TraceExporter",
    "configure_tracing",
    "current_span_id",
    "current_trace_id",
    "start_span",
]

_logger = get_logger(__name__)

_TRACE_ID: ContextVar[str | None] = ContextVar("datapulse_trace_id", default=None)
_SPAN_ID: ContextVar[str | None] = ContextVar("datapulse_span_id", default=None)


@dataclass(frozen=True, slots=True)
class SpanRecord:
    """Completed trace span in OTLP-compatible shape."""

    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    start_time_ns: int
    end_time_ns: int
    attributes: dict[str, Any] = field(default_factory=dict[str, Any])
    status: str = "OK"
    error: str | None = None

    def to_otlp_dict(self) -> dict[str, Any]:
        return {
            "traceId": self.trace_id,
            "spanId": self.span_id,
            "parentSpanId": self.parent_span_id or "",
            "name": self.name,
            "startTimeUnixNano": str(self.start_time_ns),
            "endTimeUnixNano": str(self.end_time_ns),
            "attributes": [
                {"key": k, "value": {"stringValue": str(v)}} for k, v in self.attributes.items()
            ],
            "status": {"code": 2 if self.status == "ERROR" else 1, "message": self.error or ""},
        }


class TraceExporter(Protocol):
    """Sink that receives finished `SpanRecord` objects."""

    def export(self, span: SpanRecord) -> None: ...


class InMemorySpanExporter:
    """Thread-safe in-memory span collector for unit and integration tests."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._spans: list[SpanRecord] = []

    def export(self, span: SpanRecord) -> None:
        with self._lock:
            self._spans.append(span)

    @property
    def spans(self) -> list[SpanRecord]:
        with self._lock:
            return list(self._spans)

    def clear(self) -> None:
        with self._lock:
            self._spans.clear()


class OtlpHttpSpanExporter:
    """Best-effort OTLP/HTTP JSON span exporter to an OpenTelemetry Collector."""

    def __init__(
        self,
        endpoint: str,
        *,
        service_name: str = "datapulse",
        timeout_s: float = 2.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = endpoint.rstrip("/") + "/v1/traces"
        self._service_name = service_name
        self._timeout_s = timeout_s
        self._transport = transport

    def export(self, span: SpanRecord) -> None:
        payload = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "service.name", "value": {"stringValue": self._service_name}}
                        ]
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": "datapulse_core.tracing"},
                            "spans": [span.to_otlp_dict()],
                        }
                    ],
                }
            ]
        }
        try:
            with httpx.Client(timeout=self._timeout_s, transport=self._transport) as client:
                client.post(self._url, json=payload)
        except Exception as exc:
            _logger.warning("otel_export_failed", error=type(exc).__name__)


_exporter_lock = Lock()
_active_exporter: TraceExporter | None = None


def configure_tracing(
    *,
    endpoint: str | None = None,
    exporter: TraceExporter | None = None,
    service_name: str = "datapulse",
) -> None:
    """Configure the process-wide span exporter (or disable exporting when both are None)."""
    global _active_exporter
    with _exporter_lock:
        if exporter is not None:
            _active_exporter = exporter
        elif endpoint:
            _active_exporter = OtlpHttpSpanExporter(endpoint, service_name=service_name)
        else:
            _active_exporter = None


def current_trace_id() -> str | None:
    """Return the active W3C 32-hex trace ID, if inside a span."""
    return _TRACE_ID.get()


def current_span_id() -> str | None:
    """Return the active 16-hex span ID, if inside a span."""
    return _SPAN_ID.get()


@contextmanager
def start_span(
    name: str,
    *,
    attributes: Mapping[str, Any] | None = None,
    trace_id: str | None = None,
) -> Generator[dict[str, Any]]:
    """Run a block inside a traced span and bind `trace_id` into structured logs."""
    resolved_trace_id = trace_id or _TRACE_ID.get() or secrets.token_hex(16)
    parent_span_id = _SPAN_ID.get()
    span_id = secrets.token_hex(8)
    span_attrs: dict[str, Any] = dict(attributes or {})

    trace_token = _TRACE_ID.set(resolved_trace_id)
    span_token = _SPAN_ID.set(span_id)
    started_ns = time.time_ns()
    status = "OK"
    error_msg: str | None = None

    try:
        with bind_context(trace_id=resolved_trace_id):
            yield span_attrs
    except Exception as exc:
        status = "ERROR"
        error_msg = type(exc).__name__
        raise
    finally:
        ended_ns = time.time_ns()
        _SPAN_ID.reset(span_token)
        _TRACE_ID.reset(trace_token)
        with _exporter_lock:
            exporter = _active_exporter
        if exporter is not None:
            exporter.export(
                SpanRecord(
                    trace_id=resolved_trace_id,
                    span_id=span_id,
                    parent_span_id=parent_span_id,
                    name=name,
                    start_time_ns=started_ns,
                    end_time_ns=ended_ns,
                    attributes=span_attrs,
                    status=status,
                    error=error_msg,
                )
            )
