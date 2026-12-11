"""Text-to-SQL agent with relevant catalog selection, read-only guardrails, and 1x retry."""

from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.runtime.budget import BudgetExceededError, BudgetLimits
from datapulse_agents.runtime.recorder import AgentRecorder
from datapulse_agents.sql.catalog import (
    DEFAULT_MAX_TABLES,
    load_catalog,
    select_relevant_tables,
)
from datapulse_agents.sql.models import SqlAssistantAnswer, SqlAssistantQuestion
from datapulse_agents.sql.prompts import (
    PROMPT_VERSION,
    build_initial_messages,
    build_retry_message,
    build_sql_request,
    parse_sql_proposal,
)
from datapulse_agents.tools import AgentTools
from datapulse_agents.tools.models import RunSqlInput, RunSqlOutput
from datapulse_core.db.session import session_scope
from datapulse_core.errors import (
    DataPulseError,
    InvalidInputError,
    NotFoundError,
    QueryTimeoutError,
    WarehouseError,
)
from datapulse_core.interfaces import LLMMessage, LLMProvider, LLMResponse

__all__ = ["SqlAgent"]

_RETRIABLE_SQL_ERRORS = (InvalidInputError, NotFoundError, QueryTimeoutError, WarehouseError)


class SqlAgent:
    """Convert natural-language questions into guarded read-only SQL with one retry."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        provider: LLMProvider,
        tools: AgentTools,
        model: str,
        limits: BudgetLimits,
        *,
        max_tables: int = DEFAULT_MAX_TABLES,
        prompt_version: str = PROMPT_VERSION,
    ) -> None:
        self._sessions = sessions
        self._provider = provider
        self._tools = tools
        self._model = model
        self._recorder = AgentRecorder(sessions, limits)
        self._max_tables = max_tables
        self._prompt_version = prompt_version

    def ask(self, question: str) -> SqlAssistantAnswer:
        """Answer a natural-language question with SQL, masked rows, and explanation."""
        normalized = SqlAssistantQuestion(question=question.strip()).question
        with session_scope(self._sessions) as session:
            catalog = load_catalog(session)
        selected = select_relevant_tables(normalized, catalog, max_tables=self._max_tables)
        selected_ids = tuple(table.node_id for table in selected)

        run_id = self._recorder.start("sql", self._model)
        messages = build_initial_messages(normalized, selected, version=self._prompt_version)

        try:
            for attempt in (1, 2):
                response = self._recorder.complete(
                    run_id,
                    self._provider,
                    build_sql_request(self._model, messages, version=self._prompt_version),
                    partial_summary=f"SQL assistant attempt {attempt} for question.",
                )
                proposal = parse_sql_proposal(response)

                try:
                    result = self._execute_sql(run_id, proposal.sql)
                except _RETRIABLE_SQL_ERRORS as exc:
                    if attempt == 1:
                        messages = [
                            *messages,
                            _assistant_turn(response),
                            build_retry_message(
                                response.tool_calls[0].id,
                                exc.message,
                                version=self._prompt_version,
                            ),
                        ]
                        continue
                    rejected = SqlAssistantAnswer(
                        status="rejected",
                        question=normalized,
                        sql=proposal.sql,
                        result=None,
                        explanation=proposal.explanation,
                        rejection_reason=exc.message,
                        selected_tables=selected_ids,
                        attempts=attempt,
                        run_id=run_id,
                    )
                    self._recorder.finish(
                        run_id,
                        "failed",
                        result=rejected.model_dump(mode="json"),
                        error=exc.code,
                    )
                    return rejected

                succeeded = SqlAssistantAnswer(
                    status="succeeded",
                    question=normalized,
                    sql=proposal.sql,
                    result=result,
                    explanation=proposal.explanation,
                    selected_tables=selected_ids,
                    attempts=attempt,
                    run_id=run_id,
                )
                self._recorder.finish(run_id, "succeeded", result=succeeded.model_dump(mode="json"))
                return succeeded
        except BudgetExceededError:
            raise
        except Exception as exc:
            code = exc.code if isinstance(exc, DataPulseError) else "sql_assistant_failed"
            self._recorder.finish(run_id, "failed", error=code)
            raise

        raise AssertionError("unreachable")  # pragma: no cover

    def _execute_sql(self, run_id: Any, sql: str) -> RunSqlOutput:
        with self._recorder.step(
            run_id,
            "tool",
            {"query": sql},
            name="run_sql_readonly",
            partial_summary="Executing read-only SQL query.",
        ) as recorded:
            output = self._tools.run_sql_readonly(RunSqlInput(query=sql))
            recorded.output = {"result": output.model_dump(mode="json")}
            return output


def _assistant_turn(response: LLMResponse) -> LLMMessage:
    if response.assistant_message is not None:
        return response.assistant_message
    blocks: list[dict[str, Any]] = []
    if response.content:
        blocks.append({"type": "text", "text": response.content})
    for call in response.tool_calls:
        blocks.append(
            {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
        )
    return LLMMessage(role="assistant", content=blocks if blocks else response.content)
