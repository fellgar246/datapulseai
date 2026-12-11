"""Text-to-SQL assistant agent with catalog selection and read-only guardrails."""

from datapulse_agents.sql.agent import SqlAgent
from datapulse_agents.sql.catalog import (
    DEFAULT_MAX_TABLES,
    load_catalog,
    select_relevant_tables,
)
from datapulse_agents.sql.models import (
    CatalogColumn,
    CatalogTable,
    SqlAnswerProposal,
    SqlAssistantAnswer,
    SqlAssistantQuestion,
    SqlOutcome,
)
from datapulse_agents.sql.prompts import (
    PROMPT_VERSION,
    SUBMIT_SQL_TOOL,
    load_prompt,
)

__all__ = [
    "DEFAULT_MAX_TABLES",
    "PROMPT_VERSION",
    "SUBMIT_SQL_TOOL",
    "CatalogColumn",
    "CatalogTable",
    "SqlAgent",
    "SqlAnswerProposal",
    "SqlAssistantAnswer",
    "SqlAssistantQuestion",
    "SqlOutcome",
    "load_catalog",
    "load_prompt",
    "select_relevant_tables",
]
