"""Application factory.

Run locally with:

    uv run uvicorn datapulse_api.main:create_app --factory --reload
"""

import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_agents.llm import build_llm_provider
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_agents.sql import SqlAgent
from datapulse_agents.tools import AgentTools
from datapulse_api.errors import install_error_handlers, internal_error_response
from datapulse_api.health import HealthCheck, PostgresCheck, RedisCheck
from datapulse_api.routers import (
    anomalies,
    audit,
    auth,
    checks,
    datasets,
    health,
    incidents,
    investigations,
    lineage,
    lineage_events,
    metrics,
    plans,
    rules,
    simulator,
    sql_assistant,
    stream,
)
from datapulse_core.db.session import create_db_engine, create_session_factory
from datapulse_core.ids import new_id
from datapulse_core.interfaces import TaskQueue
from datapulse_core.logging import bind_context, configure_logging, get_logger
from datapulse_core.metrics import observe_http_request
from datapulse_core.queue.arq import ArqTaskQueue
from datapulse_core.settings import Settings, get_settings
from datapulse_core.tracing import configure_tracing, start_span
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_lineage.repository import LineageGraphCache
from datapulse_simulator.entities import Customer, pii_columns
from datapulse_simulator.runner import Simulator, SimulatorSettings

__all__ = ["API_PREFIX", "create_app"]

API_PREFIX = "/api/v1"
REQUEST_ID_HEADER = "X-Request-ID"
_CONNECT_TIMEOUT_S = 2
_SERVER_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")

log = get_logger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    health_checks: Sequence[HealthCheck] | None = None,
    simulator_instance: Simulator | None = None,
    task_queue: TaskQueue | None = None,
    sql_agent: sql_assistant.SqlAssistantRunner | None = None,
) -> FastAPI:
    """Build the API application.

    Args:
        settings: Configuration to use; loaded from the environment when omitted.
        health_checks: Readiness checks to use instead of the real Postgres and
            Redis checks (mainly for tests).
        simulator_instance: Simulator behind the `/simulator` endpoints; built from
            the `DATAPULSE_SIM_*` settings when omitted.
    """
    settings = settings or get_settings()
    configure_logging()
    configure_tracing(
        endpoint=str(settings.otel_endpoint) if settings.otel_endpoint else None,
        service_name="datapulse-api",
    )
    # Uvicorn installs its own plain-text handlers; send its records through the
    # JSON root handler instead so every log line has the same shape.
    for name in _SERVER_LOGGERS:
        server_logger = logging.getLogger(name)
        server_logger.handlers.clear()
        server_logger.propagate = True

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        engine = create_db_engine(
            settings.db_url, connect_args={"connect_timeout": _CONNECT_TIMEOUT_S}
        )
        agent_engine = create_db_engine(
            settings.db_agent_url, connect_args={"connect_timeout": _CONNECT_TIMEOUT_S}
        )
        redis: Redis = Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
            str(settings.redis_url),
            socket_connect_timeout=_CONNECT_TIMEOUT_S,
            socket_timeout=_CONNECT_TIMEOUT_S,
        )
        app.state.settings = settings
        app.state.engine = engine
        session_factory = create_session_factory(engine)
        app.state.session_factory = session_factory
        app.state.lineage_cache = LineageGraphCache(session_factory)
        app.state.redis = redis
        app.state.task_queue = task_queue or ArqTaskQueue(str(settings.redis_url))
        app.state.simulator = simulator_instance or Simulator(SimulatorSettings())
        if sql_agent is not None:
            app.state.sql_agent = sql_agent
        else:
            customer_pii = frozenset(pii_columns(Customer))
            sql_reader = AgentSqlReader(lambda: DuckDBWarehouse.for_agent(settings.warehouse_path))
            tools = AgentTools(
                create_session_factory(agent_engine),
                sql_reader,
                pii_defaults={
                    "raw.customers": customer_pii,
                    "staging.stg_customers": customer_pii,
                },
            )
            app.state.sql_agent = SqlAgent(
                session_factory,
                build_llm_provider(settings),
                tools,
                settings.llm_model_reasoning,
                BudgetLimits.from_settings(settings),
            )
        app.state.health_checks = (
            list(health_checks)
            if health_checks is not None
            else [PostgresCheck(engine), RedisCheck(redis)]
        )
        log.info("api_started", env=settings.env)
        try:
            yield
        finally:
            await redis.aclose()
            agent_engine.dispose()
            engine.dispose()
            log.info("api_stopped")

    app = FastAPI(
        title="DataPulse AI API",
        version="0.1.0",
        summary="Detect, investigate and fix data incidents with a human in the loop.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3001",
            "http://127.0.0.1:3001",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    install_error_handlers(app)

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get(REQUEST_ID_HEADER) or str(new_id())
        started = time.perf_counter()
        with (
            start_span(
                f"http {request.method} {request.url.path}",
                trace_id=request_id,
                attributes={"http.method": request.method, "http.route": request.url.path},
            ),
            bind_context(trace_id=request_id),
        ):
            try:
                response = await call_next(request)
            except Exception:
                log.exception("unhandled_error", method=request.method, path=request.url.path)
                response = internal_error_response(request)
        observe_http_request(
            request.url.path,
            request.method,
            response.status_code,
            time.perf_counter() - started,
        )
        response.headers[REQUEST_ID_HEADER] = request_id
        return response

    v1 = APIRouter(prefix=API_PREFIX)
    v1.include_router(auth.router)
    v1.include_router(datasets.router)
    v1.include_router(checks.router)
    v1.include_router(anomalies.router)
    v1.include_router(incidents.router)
    v1.include_router(investigations.router)
    v1.include_router(plans.router)
    v1.include_router(rules.router)
    v1.include_router(stream.router)
    v1.include_router(lineage.router)
    v1.include_router(lineage_events.router)
    v1.include_router(simulator.router)
    v1.include_router(sql_assistant.router)
    v1.include_router(audit.router)
    app.include_router(health.router)
    app.include_router(metrics.router)
    app.include_router(v1)
    return app
