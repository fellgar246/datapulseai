"""REST sink: the ShopFlow payments API.

ShopFlow's payment provider exposes payments only through a paginated HTTP API, so
ingestion has to page through it like any third-party source. The simulator
publishes each tick's payments to a `PaymentStore`, and `create_app()` serves the
store over HTTP:

    GET /payments?since=<timestamp>&cursor=<cursor>&limit=<n>

Payments are listed in `(updated_at, payment_id)` order. `since` keeps only the
payments updated strictly after it, which is how an incremental extractor asks for
what changed since its last watermark. `cursor` is the opaque `next_cursor` of the
previous page. It points just after the last payment returned (keyset
pagination), so pages stay consistent while new payments are published:
nothing is skipped or repeated, and new payments show up on later pages.

Real providers are slow and flaky now and then. `ChaosConfig` adds latency and
returns a configurable share of 5xx responses, so ingestion retries are exercised.
`/health` is never affected.

`PostgresPaymentStore` keeps the payments in the `shopflow_api` schema, which only
the simulator role can read: pipelines must go through the API.
`InMemoryPaymentStore` is for tests. `create_app_from_env()` is the factory the
`sim-payments-api` service runs with uvicorn.
"""

import asyncio
import base64
import binascii
import json
import math
import random
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from http import HTTPStatus
from typing import Annotated, Any, Protocol, runtime_checkable

from fastapi import FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AliasChoices, BaseModel, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Engine,
    Index,
    MetaData,
    Numeric,
    Table,
    Text,
    select,
    tuple_,
)

from datapulse_core.db.session import create_db_engine
from datapulse_core.errors import ConfigurationError
from datapulse_simulator.entities import Payment
from datapulse_simulator.sinks.postgres import create_schema_tables, upsert

__all__ = [
    "API_SCHEMA",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "ChaosConfig",
    "InMemoryPaymentStore",
    "PageKey",
    "PaymentOut",
    "PaymentPage",
    "PaymentStore",
    "PaymentsApiSettings",
    "PostgresPaymentStore",
    "create_app",
    "create_app_from_env",
    "decode_cursor",
    "encode_cursor",
    "payments_table",
]

API_SCHEMA = "shopflow_api"
DEFAULT_LIMIT = 100
MAX_LIMIT = 1_000
PROBLEM_JSON = "application/problem+json"

metadata = MetaData(schema=API_SCHEMA)

payments_table = Table(
    "payments",
    metadata,
    # Byte order ("C" collation) so keyset comparisons match the sort order exactly.
    Column("payment_id", Text(collation="C"), primary_key=True),
    Column("order_id", BigInteger, nullable=False),
    Column("amount", Numeric(12, 2), nullable=False),
    Column("currency", Text, nullable=False),
    Column("method", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("ix_payments_updated_at_payment_id", "updated_at", "payment_id"),
)


@dataclass(frozen=True, slots=True, order=True)
class PageKey:
    """Position in the listing order: a page starts just after this key."""

    updated_at: datetime
    payment_id: str


@runtime_checkable
class PaymentStore(Protocol):
    """Where the simulator publishes payments and the API reads them."""

    def publish(self, payments: Sequence[Payment]) -> int:
        """Upsert `payments` by ID and return how many were inserted or changed."""
        ...

    def reset(self) -> None:
        """Remove every payment."""
        ...

    def page(self, *, since: datetime | None, after: PageKey | None, limit: int) -> list[Payment]:
        """Return up to `limit` payments in `(updated_at, payment_id)` order.

        Only payments updated after `since` and positioned after `after` are listed.
        """
        ...


def _sort_key(payment: Payment) -> PageKey:
    return PageKey(payment.updated_at, payment.payment_id)


class InMemoryPaymentStore:
    """A thread-safe `PaymentStore` that keeps payments in memory, for tests."""

    def __init__(self, payments: Sequence[Payment] = ()) -> None:
        self._lock = threading.Lock()
        self._payments: dict[str, Payment] = {}
        self.publish(payments)

    def publish(self, payments: Sequence[Payment]) -> int:
        written = 0
        with self._lock:
            for payment in payments:
                if self._payments.get(payment.payment_id) != payment:
                    self._payments[payment.payment_id] = payment
                    written += 1
        return written

    def reset(self) -> None:
        with self._lock:
            self._payments.clear()

    def page(self, *, since: datetime | None, after: PageKey | None, limit: int) -> list[Payment]:
        with self._lock:
            payments = sorted(self._payments.values(), key=_sort_key)
        selected = (
            p
            for p in payments
            if (since is None or p.updated_at > since) and (after is None or _sort_key(p) > after)
        )
        return [p for _, p in zip(range(limit), selected, strict=False)]


class PostgresPaymentStore:
    """A `PaymentStore` backed by `shopflow_api.payments`.

    The engine must connect as the role that owns `shopflow_api` (`datapulse_simulator`).
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create_tables(self) -> None:
        """Create the payments table and its index if they do not exist yet.

        Raises:
            ConfigurationError: If the `shopflow_api` schema does not exist, which
                means the database was not bootstrapped with `init.sql`.
        """
        create_schema_tables(self._engine, metadata)

    def publish(self, payments: Sequence[Payment]) -> int:
        return upsert(self._engine, payments_table, [asdict(p) for p in payments])

    def reset(self) -> None:
        with self._engine.begin() as connection:
            connection.execute(payments_table.delete())

    def page(self, *, since: datetime | None, after: PageKey | None, limit: int) -> list[Payment]:
        columns = payments_table.c
        statement = select(payments_table)
        if since is not None:
            statement = statement.where(columns.updated_at > since)
        if after is not None:
            position = tuple_(columns.updated_at, columns.payment_id)
            statement = statement.where(position > tuple_(after.updated_at, after.payment_id))
        statement = statement.order_by(columns.updated_at, columns.payment_id).limit(limit)
        with self._engine.connect() as connection:
            rows = connection.execute(statement).mappings().all()
        return [
            Payment(
                **{
                    **row,
                    "created_at": row["created_at"].astimezone(UTC),
                    "updated_at": row["updated_at"].astimezone(UTC),
                }
            )
            for row in rows
        ]


def encode_cursor(key: PageKey) -> str:
    """Return an opaque cursor that starts the next page just after `key`."""
    raw = json.dumps(
        {"updated_at": key.updated_at.isoformat(), "payment_id": key.payment_id},
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> PageKey:
    """Return the key encoded in `cursor`.

    Raises:
        ValueError: If the cursor was not produced by `encode_cursor`.
    """
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        updated_at = datetime.fromisoformat(data["updated_at"])
        payment_id = data["payment_id"]
    except (binascii.Error, ValueError, KeyError, TypeError) as exc:
        raise ValueError("invalid pagination cursor") from exc
    if updated_at.tzinfo is None or not isinstance(payment_id, str):
        raise ValueError("invalid pagination cursor")
    return PageKey(updated_at, payment_id)


@dataclass(frozen=True, slots=True)
class ChaosConfig:
    """Latency and failures added to `GET /payments`.

    Attributes:
        latency: Seconds every request waits before it is handled.
        jitter: Up to this many extra seconds, drawn uniformly per request.
        error_rate: Share of requests, from 0 to 1, that fail with `error_status`.
        error_status: 5xx status of the simulated failures.
        seed: Seed of the random draws; `None` draws differently on every run.
    """

    latency: float = 0.0
    jitter: float = 0.0
    error_rate: float = 0.0
    error_status: int = 503
    seed: int | None = None

    def __post_init__(self) -> None:
        problems: list[str] = []
        for name in ("latency", "jitter"):
            value = getattr(self, name)
            if not (math.isfinite(value) and value >= 0):
                problems.append(f"{name} must be a non-negative number of seconds")
        if not 0 <= self.error_rate <= 1:
            problems.append("error_rate must be between 0 and 1")
        if not 500 <= self.error_status <= 599:
            problems.append("error_status must be a 5xx status code")
        if problems:
            raise ConfigurationError(
                "invalid chaos configuration: " + "; ".join(problems),
                context={"problems": problems},
            )


class PaymentOut(BaseModel):
    """A payment as the API returns it; amounts are decimal strings."""

    payment_id: str
    order_id: int
    amount: Decimal
    currency: str
    method: str
    status: str
    created_at: datetime
    updated_at: datetime


class PaymentPage(BaseModel):
    """One page of payments; pass `next_cursor` back as `cursor` for the next one."""

    data: list[PaymentOut]
    next_cursor: str | None
    has_more: bool


class _ProblemError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _problem(request: Request, status: int, detail: str, **extra: Any) -> JSONResponse:
    body = {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
        **extra,
    }
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON)


async def _problem_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, _ProblemError)
    return _problem(request, exc.status, exc.detail)


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
    return _problem(request, 422, "The request is not valid.", errors=errors)


type Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]


def create_app(
    store: PaymentStore,
    *,
    chaos: ChaosConfig | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    lifespan: Lifespan | None = None,
) -> FastAPI:
    """Return the payments API serving `store`.

    Args:
        store: Where the payments are read from.
        chaos: Latency and failures to simulate; none by default.
        sleep: Awaitable used to wait out the simulated latency (tests replace it).
        lifespan: Startup and shutdown hook passed to FastAPI.
    """
    chaos = chaos or ChaosConfig()
    rng = random.Random(chaos.seed)
    app = FastAPI(
        title="ShopFlow payments API (simulated)",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.add_exception_handler(_ProblemError, _problem_error)
    app.add_exception_handler(RequestValidationError, _validation_error)

    @app.get("/health", tags=["health"])
    async def health() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    @app.get("/payments", tags=["payments"])
    async def list_payments(  # pyright: ignore[reportUnusedFunction]
        since: Annotated[
            datetime | None,
            Query(description="Only payments updated after this time (ISO 8601 with offset)."),
        ] = None,
        cursor: Annotated[
            str | None, Query(description="`next_cursor` of the previous page.")
        ] = None,
        limit: Annotated[
            int, Query(ge=1, le=MAX_LIMIT, description=f"Page size, at most {MAX_LIMIT}.")
        ] = DEFAULT_LIMIT,
    ) -> PaymentPage:
        delay = chaos.latency + (rng.uniform(0, chaos.jitter) if chaos.jitter else 0.0)
        if delay > 0:
            await sleep(delay)
        if chaos.error_rate > 0 and rng.random() < chaos.error_rate:
            raise _ProblemError(chaos.error_status, "Simulated upstream failure; retry later.")

        if since is not None and since.tzinfo is None:
            raise _ProblemError(400, "since must include a UTC offset, for example 'Z'.")
        try:
            after = decode_cursor(cursor) if cursor is not None else None
        except ValueError:
            raise _ProblemError(400, "cursor is not valid.") from None

        payments = await run_in_threadpool(store.page, since=since, after=after, limit=limit + 1)
        has_more = len(payments) > limit
        payments = payments[:limit]
        return PaymentPage(
            data=[PaymentOut.model_validate(asdict(p)) for p in payments],
            next_cursor=encode_cursor(_sort_key(payments[-1])) if has_more else None,
            has_more=has_more,
        )

    return app


class PaymentsApiSettings(BaseSettings):
    """Configuration of the `sim-payments-api` service.

    The database URL comes from `DATAPULSE_DB_SIMULATOR_URL`; the chaos settings
    from `DATAPULSE_SIM_API_<NAME>` variables.
    """

    model_config = SettingsConfigDict(
        env_prefix="DATAPULSE_SIM_API_",
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
    )

    db_url: SecretStr = Field(validation_alias=AliasChoices("DATAPULSE_DB_SIMULATOR_URL"))
    latency_ms: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    jitter_ms: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    error_rate: float = Field(default=0.0, ge=0, le=1)
    error_status: int = Field(default=503, ge=500, le=599)
    seed: int | None = None

    def chaos(self) -> ChaosConfig:
        """Return the chaos configuration these settings describe."""
        return ChaosConfig(
            latency=self.latency_ms / 1000,
            jitter=self.jitter_ms / 1000,
            error_rate=self.error_rate,
            error_status=self.error_status,
            seed=self.seed,
        )


def create_app_from_env() -> FastAPI:
    """Build the API from the environment, backed by Postgres.

    The payments table is created on startup, and the engine is disposed of on
    shutdown.

    Raises:
        ConfigurationError: If a variable is missing or invalid. The message names
            the variables and never includes their values.
    """
    try:
        settings = PaymentsApiSettings()  # pyright: ignore[reportCallIssue]
    except ValidationError as exc:
        names = sorted({_env_name(str(e["loc"][0])) for e in exc.errors() if e["loc"]})
        raise ConfigurationError(
            "invalid payments API configuration: " + ", ".join(names),
            context={"invalid": names},
        ) from None

    engine = create_db_engine(settings.db_url)
    store = PostgresPaymentStore(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        await run_in_threadpool(store.create_tables)
        try:
            yield
        finally:
            engine.dispose()

    return create_app(store, chaos=settings.chaos(), lifespan=lifespan)


def _env_name(field: str) -> str:
    if field in ("db_url", "DATAPULSE_DB_SIMULATOR_URL"):
        return "DATAPULSE_DB_SIMULATOR_URL"
    return f"DATAPULSE_SIM_API_{field.upper()}"
