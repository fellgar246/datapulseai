"""Wire read-only agent tools with the worker's database role."""

from collections.abc import Generator
from contextlib import contextmanager

from datapulse_agents.tools import AgentTools
from datapulse_core.db.session import create_db_engine, create_session_factory
from datapulse_core.settings import Settings
from datapulse_rag.embeddings import build_embedding_provider
from datapulse_simulator.entities import Customer, pii_columns
from datapulse_worker.warehouse import build_agent_sql_reader


@contextmanager
def agent_tools(settings: Settings) -> Generator[AgentTools]:
    """Supply the worker with a tool set and close its connection pool on exit."""
    sql = build_agent_sql_reader(settings)
    engine = create_db_engine(settings.db_agent_url, connect_args={"connect_timeout": 2})
    try:
        customer_pii = frozenset(pii_columns(Customer))
        yield AgentTools(
            create_session_factory(engine),
            sql,
            pii_defaults={"raw.customers": customer_pii, "staging.stg_customers": customer_pii},
            embedder=build_embedding_provider(settings),
        )
    finally:
        engine.dispose()
