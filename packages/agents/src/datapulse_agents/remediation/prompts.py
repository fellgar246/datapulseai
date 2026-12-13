"""Prompt loader and structured tool schema for the remediation agent."""

import json
from functools import lru_cache
from importlib.resources import files
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from datapulse_core.errors import ConfigurationError, DependencyUnavailableError
from datapulse_core.interfaces import LLMMessage, LLMRequest, ToolCall, ToolSpec
from datapulse_core.models import RemediationAction, RootCauseHypothesis

__all__ = [
    "PROMPT_VERSION",
    "PROPOSE_PLAN_TOOL",
    "PlanDraftInput",
    "build_remediation_request",
    "load_prompt",
    "parse_plan_draft",
]

PROMPT_VERSION = "v1"
PROPOSE_PLAN_TOOL = "propose_remediation_plan"
_PROMPT_PACKAGE = "datapulse_agents.remediation.prompt_templates"


class PlanDraftInput(BaseModel):
    """Fields proposed by the LLM; `risk` and `requires_approvers` are set by policy."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    action: RemediationAction
    target_nodes: Annotated[list[str], Field(min_length=1)]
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


def parse_plan_draft(call: ToolCall) -> PlanDraftInput:
    """Validate the LLM's `propose_remediation_plan` tool call."""
    if call.name != PROPOSE_PLAN_TOOL:
        raise DependencyUnavailableError(f"expected tool {PROPOSE_PLAN_TOOL!r}, got {call.name!r}")
    try:
        draft = PlanDraftInput.model_validate(call.arguments)
    except ValidationError as exc:
        raise DependencyUnavailableError(
            "the model submitted an invalid remediation plan draft",
            context={"errors": str(exc)},
        ) from None
    if any(not s.strip() for s in draft.statements) or any(not r.strip() for r in draft.rollback):
        raise DependencyUnavailableError("remediation statements and rollback must be non-empty")
    return draft
