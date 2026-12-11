"""Natural-language SQL assistant endpoint (REQ-AGT-005)."""

from typing import Annotated, Protocol, cast

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool

from datapulse_agents.sql import SqlAssistantAnswer, SqlAssistantQuestion
from datapulse_api.auth import require_role

__all__ = ["SqlAssistantRunner", "get_sql_agent", "router"]


class SqlAssistantRunner(Protocol):
    """Port implemented by `SqlAgent` (and test doubles)."""

    def ask(self, question: str) -> SqlAssistantAnswer: ...


router = APIRouter(
    prefix="/sql-assistant",
    tags=["sql-assistant"],
    dependencies=[Depends(require_role("engineer"))],
)


def get_sql_agent(request: Request) -> SqlAssistantRunner:
    """Return the configured SQL assistant agent for the application."""
    return cast(SqlAssistantRunner, request.app.state.sql_agent)


SqlAgentDep = Annotated[SqlAssistantRunner, Depends(get_sql_agent)]


@router.post(
    "/ask",
    summary="Convert a natural-language question into guarded read-only SQL",
)
async def ask_sql_assistant(
    body: SqlAssistantQuestion,
    agent: SqlAgentDep,
) -> SqlAssistantAnswer:
    """Translate `question` into a read-only query, run it, and explain the result."""
    return await run_in_threadpool(agent.ask, body.question)
