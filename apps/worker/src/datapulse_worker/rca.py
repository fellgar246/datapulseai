"""Run the LangGraph RCA agent with the worker's configured reasoning model."""

from uuid import UUID

from datapulse_agents.llm import build_llm_provider
from datapulse_agents.rca import RCAAgent, RCAResult
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_core.db.session import create_db_engine, create_session_factory
from datapulse_core.notifiers.sse import SseNotifier
from datapulse_core.settings import Settings
from datapulse_worker.tools import agent_tools

__all__ = ["investigate_incident"]


def investigate_incident(settings: Settings, incident_id: UUID) -> RCAResult:
    """Run the RCA graph for one incident in `investigating` status."""
    engine = create_db_engine(settings.db_url, connect_args={"connect_timeout": 2})
    notifier = SseNotifier(str(settings.redis_url))
    try:
        with agent_tools(settings) as tools:
            agent = RCAAgent(
                create_session_factory(engine),
                build_llm_provider(settings),
                tools,
                settings.llm_model_reasoning,
                BudgetLimits.from_settings(settings),
                min_confidence=settings.agent_min_confidence,
                on_commit=lambda inc_id, event_name: notifier.publish_wakeup(
                    inc_id, event_name=event_name
                ),
            )
            return agent.run(incident_id)
    finally:
        engine.dispose()
