"""Run the triage agent with the worker's configured fast model."""

from uuid import UUID

from datapulse_agents.llm import build_llm_provider
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_agents.triage import TriageAgent, TriageDecision
from datapulse_core.db.session import create_db_engine, create_session_factory
from datapulse_core.notifiers.sse import SseNotifier
from datapulse_core.settings import Settings


def triage_incident(settings: Settings, incident_id: UUID) -> TriageDecision:
    engine = create_db_engine(settings.db_url, connect_args={"connect_timeout": 2})
    notifier = SseNotifier(str(settings.redis_url))
    try:
        agent = TriageAgent(
            create_session_factory(engine),
            build_llm_provider(settings),
            settings.llm_model_fast,
            BudgetLimits.from_settings(settings),
            on_commit=lambda inc_id, event_name: notifier.publish_wakeup(
                inc_id, event_name=event_name
            ),
        )
        return agent.run(incident_id)
    finally:
        engine.dispose()
