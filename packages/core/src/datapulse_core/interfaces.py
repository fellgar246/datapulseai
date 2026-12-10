"""Ports between the domain and the outside world.

Domain code depends only on these protocols; concrete adapters (DuckDB, Anthropic,
Redis, webhooks, ...) implement them and are wired in by the applications. Swapping
a provider therefore means adding an adapter, not changing domain code.

The module also defines the value types that cross these boundaries.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from datapulse_core.models import DomainEvent

__all__ = [
    "ColumnSchema",
    "EmbeddingProvider",
    "LLMMessage",
    "LLMProvider",
    "LLMRequest",
    "LLMResponse",
    "LLMUsage",
    "Notifier",
    "PartitionSpec",
    "QueryResult",
    "RecordBatch",
    "Source",
    "TableRef",
    "TaskQueue",
    "ToolCall",
    "ToolSpec",
    "TransactionalWarehouse",
    "Warehouse",
    "validate_identifier",
]

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def validate_identifier(value: str, kind: str = "identifier") -> str:
    """Return `value` if it is a plain SQL identifier, otherwise raise `ValueError`.

    Identifiers cannot be bound as query parameters, so every schema, table and
    column name that is interpolated into SQL must pass this check first.
    """
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"invalid {kind} {value!r}: expected a plain SQL identifier")
    return value


# --- Warehouse ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TableRef:
    """A warehouse table, for example `staging.stg_orders`."""

    schema: str
    name: str

    def __post_init__(self) -> None:
        validate_identifier(self.schema, "schema identifier")
        validate_identifier(self.name, "table identifier")

    @classmethod
    def parse(cls, value: str) -> "TableRef":
        """Parse a `schema.table` string."""
        parts = value.split(".")
        if len(parts) != 2 or not all(parts) or not all(_IDENTIFIER.fullmatch(p) for p in parts):
            raise ValueError(f"invalid table reference {value!r}: expected schema.table")
        return cls(schema=parts[0], name=parts[1])

    @property
    def qualified(self) -> str:
        return f"{self.schema}.{self.name}"

    def __str__(self) -> str:
        return self.qualified


@dataclass(frozen=True, slots=True)
class ColumnSchema:
    """A column as reported by the warehouse catalog."""

    name: str
    data_type: str
    nullable: bool
    ordinal: int
    """1-based position of the column in the table."""


@dataclass(frozen=True, slots=True)
class PartitionSpec:
    """Rows selected by equality on one or more columns; empty means the whole table."""

    values: Mapping[str, Any] = field(default_factory=dict[str, Any])

    def __post_init__(self) -> None:
        for column in self.values:
            validate_identifier(column, "column identifier")


@dataclass(frozen=True, slots=True)
class QueryResult:
    """Rows returned by `Warehouse.query`."""

    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    truncated: bool
    """True when the query produced more rows than the requested limit."""
    elapsed_ms: float = 0.0

    @property
    def row_count(self) -> int:
        return len(self.rows)

    def as_dicts(self) -> list[dict[str, Any]]:
        """Return the rows as dictionaries keyed by column name."""
        return [dict(zip(self.columns, row, strict=True)) for row in self.rows]


@runtime_checkable
class Warehouse(Protocol):
    """Analytical warehouse holding the `raw`, `staging`, `marts` and `sandbox` schemas."""

    dialect: str
    """sqlglot dialect name, for example `duckdb` or `athena`."""

    def execute(self, sql: str, params: Mapping[str, Any] | None = None) -> None:
        """Run a statement that returns no rows."""
        ...

    def query(
        self,
        sql: str,
        params: Mapping[str, Any] | None = None,
        *,
        limit: int | None = None,
        timeout_s: float | None = None,
    ) -> QueryResult:
        """Run a query, returning at most `limit` rows within `timeout_s` seconds."""
        ...

    def list_tables(self, schema: str | None = None) -> list[TableRef]:
        """List user tables, optionally restricted to one schema."""
        ...

    def get_schema(self, table: TableRef) -> list[ColumnSchema]:
        """Return the columns of `table` in order."""
        ...

    def clone_partition(
        self, table: TableRef, partition: PartitionSpec, target_schema: str
    ) -> TableRef:
        """Copy the rows of `partition` into `target_schema` and return the copy."""
        ...


class TransactionalWarehouse(Warehouse, Protocol):
    """A warehouse that can group operations on one transaction."""

    def transaction(self) -> AbstractContextManager[Warehouse]:
        """Commit operations on the yielded session together or roll them back."""
        ...


# --- Sources -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RecordBatch:
    """Records extracted from a source in one batch."""

    source: str
    batch_id: str
    records: Sequence[Mapping[str, Any]]
    extracted_at: datetime


@runtime_checkable
class Source(Protocol):
    """A system that data is ingested from."""

    name: str

    def extract(self, since: datetime | None, batch_id: str) -> Iterator[RecordBatch]:
        """Yield records changed since `since` (everything when `None`)."""
        ...

    def contract(self) -> type[BaseModel]:
        """Return the model every extracted record must satisfy."""
        ...


# --- LLM ---------------------------------------------------------------------------


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class ToolSpec(_Frozen):
    """A tool the model may call, described with a JSON Schema for its input."""

    name: str
    description: str
    input_schema: dict[str, Any]


class ToolCall(_Frozen):
    """A tool invocation requested by the model."""

    id: str
    name: str
    arguments: dict[str, Any]


class LLMMessage(_Frozen):
    """One conversation turn; `content` is text or provider-neutral content blocks."""

    role: Literal["user", "assistant"]
    content: str | list[dict[str, Any]]


class LLMRequest(_Frozen):
    """A completion request."""

    model: str
    messages: list[LLMMessage]
    system: str | None = None
    tools: list[ToolSpec] = Field(default_factory=list[ToolSpec])
    max_tokens: int = Field(gt=0)
    temperature: float = Field(default=0.0, ge=0.0, le=1.0)


class LLMUsage(_Frozen):
    """Tokens consumed by a completion."""

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class LLMResponse(_Frozen):
    """A completion with its tool calls, token usage and cost."""

    model: str
    content: str
    tool_calls: list[ToolCall] = Field(default_factory=list[ToolCall])
    usage: LLMUsage
    cost_usd: float = Field(ge=0.0, allow_inf_nan=False)
    stop_reason: str | None = None
    assistant_message: LLMMessage | None = None
    """The assistant turn to append unchanged when continuing with tool results."""


@runtime_checkable
class LLMProvider(Protocol):
    """A large language model behind a provider-neutral request/response shape."""

    def complete(self, request: LLMRequest) -> LLMResponse:
        """Return the model's completion for `request`."""
        ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Turns text into fixed-size vectors for semantic search."""

    dim: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one vector of length `dim` per input text, in order."""
        ...


# --- Notifications and background work ---------------------------------------------


@runtime_checkable
class Notifier(Protocol):
    """Delivers domain events to people or systems (logs, webhooks, the console)."""

    def notify(self, event: DomainEvent) -> None:
        """Deliver `event`; implementations must not raise for delivery failures."""
        ...


@runtime_checkable
class TaskQueue(Protocol):
    """Runs long tasks (investigations, executions) outside the request path."""

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        """Schedule `task_name` with `payload` and return the task ID."""
        ...
