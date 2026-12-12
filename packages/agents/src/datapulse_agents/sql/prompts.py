"""Versioned prompt loader and structured tool parsing for the SQL assistant."""

from collections.abc import Sequence
from functools import lru_cache
from importlib.resources import files

from pydantic import BaseModel, ConfigDict, ValidationError

from datapulse_agents.sql.models import CatalogTable, SqlAnswerProposal
from datapulse_agents.tools import untrusted_json
from datapulse_core.errors import ConfigurationError, DependencyUnavailableError
from datapulse_core.interfaces import LLMMessage, LLMRequest, LLMResponse, ToolSpec

__all__ = [
    "PROMPT_VERSION",
    "SUBMIT_SQL_TOOL",
    "build_initial_messages",
    "build_retry_message",
    "build_sql_request",
    "load_prompt",
    "parse_sql_proposal",
]

PROMPT_VERSION = "v1"
SUBMIT_SQL_TOOL = "submit_sql_answer"
_PROMPT_PACKAGE = "datapulse_agents.sql.prompt_templates"
_DELIMITER_ESCAPES = str.maketrans({"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"})


class _CatalogEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True)

    tables: tuple[CatalogTable, ...]


@lru_cache(maxsize=16)
def load_prompt(name: str, version: str = PROMPT_VERSION) -> str:
    """Load a versioned prompt template from `datapulse_agents.sql.prompt_templates`."""
    filename = f"{name}_{version}.md"
    try:
        text = files(_PROMPT_PACKAGE).joinpath(filename).read_text(encoding="utf-8").strip()
    except (FileNotFoundError, OSError) as exc:
        raise ConfigurationError(
            f"SQL prompt file {filename!r} not found",
            context={"prompt": name, "version": version},
        ) from exc
    if not text:
        raise ConfigurationError(
            f"SQL prompt file {filename!r} is empty",
            context={"prompt": name, "version": version},
        )
    return text


def build_initial_messages(
    question: str,
    tables: Sequence[CatalogTable],
    *,
    version: str = PROMPT_VERSION,
) -> list[LLMMessage]:
    """Build the initial user turn containing the escaped question and selected tables."""
    template = load_prompt("ask", version)
    content = template.format(
        question=question.translate(_DELIMITER_ESCAPES),
        catalog_json=untrusted_json(_CatalogEnvelope(tables=tuple(tables))),
    )
    return [LLMMessage(role="user", content=content)]


def build_retry_message(
    tool_use_id: str, feedback: str, *, version: str = PROMPT_VERSION
) -> LLMMessage:
    """Reply to the proposal tool with the validation error before asking for a retry."""
    template = load_prompt("retry", version)
    content = template.format(feedback=feedback.translate(_DELIMITER_ESCAPES))
    return LLMMessage(
        role="user",
        content=[
            {
                "type": "tool_result",
                "tool_use_id": tool_use_id,
                "is_error": True,
                "content": content,
            }
        ],
    )


def build_sql_request(
    model: str,
    messages: Sequence[LLMMessage],
    *,
    version: str = PROMPT_VERSION,
) -> LLMRequest:
    """Build a provider-neutral completion request for one SQL assistant turn."""
    return LLMRequest(
        model=model,
        system=load_prompt("system", version),
        messages=list(messages),
        tools=[
            ToolSpec(
                name=SUBMIT_SQL_TOOL,
                description=(
                    "Submit the read-only DuckDB SQL query and its plain-language explanation."
                ),
                input_schema=SqlAnswerProposal.model_json_schema(),
            )
        ],
        max_tokens=1024,
    )


def parse_sql_proposal(response: LLMResponse) -> SqlAnswerProposal:
    """Extract and validate the single `submit_sql_answer` tool call."""
    calls = response.tool_calls
    if len(calls) != 1 or calls[0].name != SUBMIT_SQL_TOOL:
        raise DependencyUnavailableError("the model did not submit a single SQL answer")
    try:
        return SqlAnswerProposal.model_validate(calls[0].arguments)
    except ValidationError:
        raise DependencyUnavailableError("the model submitted an invalid SQL answer") from None
