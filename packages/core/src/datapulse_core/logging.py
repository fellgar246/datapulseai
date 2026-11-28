"""Structured JSON logging.

Call `configure_logging()` once at process start. Afterwards every record, from
structlog loggers and from the standard library (`logging.getLogger`) alike, is
written as one JSON object per line with `timestamp` (UTC, ISO 8601), `level`,
`logger` and `event`, plus any fields bound with `bind_context()`.

Correlation fields bound through `bind_context()` follow these names whenever the
value exists: `trace_id`, `incident_id`, `pipeline_run_id` and `agent_run_id`.
"""

import logging
import sys
from collections.abc import Generator
from contextlib import contextmanager
from typing import IO, Any

import structlog
from structlog.typing import Processor

__all__ = ["bind_context", "configure_logging", "get_logger"]

_SHARED_PROCESSORS: list[Processor] = [
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.stdlib.PositionalArgumentsFormatter(),
    structlog.processors.TimeStamper(fmt="iso", utc=True),
    structlog.processors.StackInfoRenderer(),
]


def configure_logging(level: str = "INFO", *, stream: IO[str] | None = None) -> None:
    """Route all logging through structlog and render it as JSON lines.

    Calling it again replaces the previous configuration, which is useful in tests.

    Args:
        level: Minimum level name to emit (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`).
        stream: Where to write records; defaults to standard output.

    Raises:
        ValueError: If `level` is not a known level name.
    """
    numeric_level = logging.getLevelNamesMapping().get(level.upper())
    if numeric_level is None:
        raise ValueError(f"unknown log level {level!r}")

    structlog.configure(
        processors=[
            *_SHARED_PROCESSORS,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=_SHARED_PROCESSORS,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(numeric_level)


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a structured logger; `name` becomes the `logger` field of each record."""
    return structlog.stdlib.get_logger(name)


@contextmanager
def bind_context(**fields: Any) -> Generator[None]:
    """Add `fields` to every record logged inside the block, in this thread or task.

    Fields whose value is `None` are skipped, so callers can pass optional IDs
    without checking them first. Previous values are restored when the block exits.
    """
    present = {key: value for key, value in fields.items() if value is not None}
    with structlog.contextvars.bound_contextvars(**present):
        yield
