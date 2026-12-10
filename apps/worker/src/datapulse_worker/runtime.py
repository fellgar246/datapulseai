"""Wire agent run recording with the worker's application database connection."""

from collections.abc import Generator
from contextlib import contextmanager

from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_agents.runtime.recorder import AgentRecorder
from datapulse_core.db.session import create_db_engine, create_session_factory
from datapulse_core.settings import Settings


@contextmanager
def agent_recorder(settings: Settings) -> Generator[AgentRecorder]:
    """Supply a recorder bound to an application role connection pool."""
    engine = create_db_engine(settings.db_url, connect_args={"connect_timeout": 2})
    try:
        yield AgentRecorder(create_session_factory(engine), BudgetLimits.from_settings(settings))
    finally:
        engine.dispose()
