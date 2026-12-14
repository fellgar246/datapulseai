"""Prompt loader and structured tool schema for the remediation agent."""

import json
from collections.abc import Sequence
from functools import lru_cache
from importlib.resources import files
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from datapulse_core.errors import ConfigurationError, DependencyUnavailableError
from datapulse_core.interfaces import LLMMessage, LLMRequest, ToolCall, ToolSpec
from datapulse_core.models import LINEAGE_NODE_ID_PATTERN, RemediationAction, RootCauseHypothesis

__all__ = [
    "PROMPT_VERSION",
    "PROPOSE_PLAN_TOOL",
    "SQL_ACTIONS",
    "InvalidPlanDraftError",
    "InvalidPlanSqlError",
    "PlanDraftInput",
    "build_plan_retry_message",
    "build_remediation_request",
    "find_invalid_sql_statements",
    "load_prompt",
    "parse_plan_draft",
]

PROMPT_VERSION = "v2"
PROPOSE_PLAN_TOOL = "propose_remediation_plan"
SQL_ACTIONS: frozenset[RemediationAction] = frozenset({"sql_patch", "backfill", "quarantine"})
"""Actions whose `statements` the dry-run and executor run as SQL against the warehouse."""
_PROMPT_PACKAGE = "datapulse_agents.remediation.prompt_templates"
# Statement kinds the sandbox dry-run and the executor refuse; `Command` is also what
# sqlglot falls back to when it cannot parse a statement properly.
_REJECTED_SQL_NODES = (exp.Command, exp.Copy, exp.Pragma, exp.Transaction)


class InvalidPlanDraftError(DependencyUnavailableError):
    """The model's plan draft broke the tool schema; `problems` says how, for a re-ask."""

    def __init__(self, message: str, problems: Sequence[str]) -> None:
        super().__init__(message, context={"problems": list(problems)})
        self.problems = tuple(problems)


class InvalidPlanSqlError(InvalidPlanDraftError):
    """The model proposed a SQL action whose statements are not executable SQL."""

    def __init__(self, action: str, problems: Sequence[str]) -> None:
        super().__init__(
            f"the model proposed {action!r} statements that are not executable SQL", problems
        )
        self.context["action"] = action


class PlanDraftInput(BaseModel):
    """Fields proposed by the LLM; `risk` and `requires_approvers` are set by policy."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    action: RemediationAction
    target_nodes: Annotated[
        list[Annotated[str, Field(pattern=LINEAGE_NODE_ID_PATTERN)]], Field(min_length=1)
    ]
    statements: Annotated[list[str], Field(min_length=1)]
    rollback: Annotated[list[str], Field(min_length=1)]
    rationale: Annotated[str, Field(min_length=1)]


@lru_cache(maxsize=8)
def load_prompt(name: str, version: str = PROMPT_VERSION) -> str:
    filename = f"{name}_{version}.md"
    try:
        text = files(_PROMPT_PACKAGE).joinpath(filename).read_text(encoding="utf-8").strip()
    except (FileNotFoundError, OSError) as exc:
        raise ConfigurationError(
            f"Remediation prompt file {filename!r} not found",
            context={"prompt": name, "version": version},
        ) from exc
    return text


def build_remediation_request(
    model: str,
    *,
    incident_title: str,
    incident_severity: str,
    hypothesis: RootCauseHypothesis,
    runbook_snippets: list[str] | None = None,
    version: str = PROMPT_VERSION,
    sql_dialect: str = "duckdb",
) -> LLMRequest:
    """Build an LLMRequest asking the model to propose a typed remediation plan."""
    context_payload = {
        "incident_title": incident_title,
        "incident_severity": incident_severity,
        "hypothesis": hypothesis.model_dump(mode="json"),
    }
    user_parts = [
        "Propose a reversible remediation plan for the accepted root cause below by calling "
        f"`{PROPOSE_PLAN_TOOL}`.",
        f"The warehouse SQL dialect is `{sql_dialect}`.",
        "",
        "<incident_data>",
        json.dumps(context_payload, indent=2),
        "</incident_data>",
    ]
    if runbook_snippets:
        user_parts.extend(
            [
                "",
                "<runbook_context>",
                "\n\n---\n\n".join(runbook_snippets),
                "</runbook_context>",
            ]
        )
    return LLMRequest(
        model=model,
        system=load_prompt("system", version),
        messages=[LLMMessage(role="user", content="\n".join(user_parts))],
        tools=[
            ToolSpec(
                name=PROPOSE_PLAN_TOOL,
                description="Submit a typed, reversible remediation plan proposal.",
                input_schema=PlanDraftInput.model_json_schema(),
            )
        ],
        max_tokens=1536,
    )


def find_invalid_sql_statements(statements: Sequence[str], *, dialect: str) -> list[str]:
    """Describe every statement that does not parse as one or more runnable SQL statements."""
    problems: list[str] = []
    for index, statement in enumerate(statements, start=1):
        try:
            expressions = [e for e in parse(statement, read=dialect) if e is not None]
        except SqlglotError as exc:
            reason = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
            problems.append(f"statement {index} is not valid {dialect} SQL: {reason}")
            continue
        if not expressions:
            problems.append(f"statement {index} contains no SQL")
            continue
        rejected = next((e for e in expressions if isinstance(e, _REJECTED_SQL_NODES)), None)
        if rejected is not None:
            problems.append(
                f"statement {index} is not a supported SQL statement "
                f"({type(rejected).__name__}); write prose in `rationale`, not in `statements`"
            )
    return problems


def build_plan_retry_message(call_id: str, error: InvalidPlanDraftError) -> LLMMessage:
    """Return the tool result that tells the model why its plan was rejected and asks again."""
    lines = ["The plan was rejected:", *(f"- {problem}" for problem in error.problems)]
    if isinstance(error, InvalidPlanSqlError):
        lines.append(
            "For `sql_patch`, `backfill` and `quarantine` every item in `statements` must be "
            "one executable SQL statement. If no SQL change is appropriate, choose a non-SQL "
            "action such as `notify_owner` or `rerun`."
        )
    lines.append(
        "Target nodes are lineage ids such as `raw.products` or `staging.stg_orders`. "
        f"Call `{PROPOSE_PLAN_TOOL}` again with a corrected plan."
    )
    return LLMMessage(
        role="user",
        content=[
            {
                "type": "tool_result",
                "tool_use_id": call_id,
                "is_error": True,
                "content": "\n".join(lines),
            }
        ],
    )


def parse_plan_draft(call: ToolCall, *, dialect: str = "duckdb") -> PlanDraftInput:
    """Validate the LLM's `propose_remediation_plan` tool call.

    Raises:
        InvalidPlanSqlError: If a SQL action's statements do not parse as SQL in `dialect`.
        InvalidPlanDraftError: If the draft otherwise breaks the tool schema.
        DependencyUnavailableError: If the model called another tool.
    """
    if call.name != PROPOSE_PLAN_TOOL:
        raise DependencyUnavailableError(f"expected tool {PROPOSE_PLAN_TOOL!r}, got {call.name!r}")
    try:
        draft = PlanDraftInput.model_validate(call.arguments)
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(part) for part in err['loc']) or 'plan'}: {err['msg']}"
            for err in exc.errors()
        ]
        raise InvalidPlanDraftError(
            "the model submitted an invalid remediation plan draft", problems
        ) from None
    if any(not s.strip() for s in draft.statements) or any(not r.strip() for r in draft.rollback):
        raise InvalidPlanDraftError(
            "remediation statements and rollback must be non-empty",
            ["`statements` and `rollback` must not contain blank items"],
        )
    if draft.action in SQL_ACTIONS:
        problems = find_invalid_sql_statements(draft.statements, dialect=dialect)
        if problems:
            raise InvalidPlanSqlError(draft.action, problems)
    return draft
