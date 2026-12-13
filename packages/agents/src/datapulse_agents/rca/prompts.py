"""Versioned prompt loader and structured tool definitions for the RCA agent."""

from collections.abc import Mapping, Sequence
from functools import lru_cache
from importlib.resources import files

from pydantic import ValidationError

from datapulse_agents.rca.feedback import build_reviewer_feedback_message
from datapulse_agents.rca.state import EscalateInput, RCAContext
from datapulse_agents.rca.verify import normalize_sql
from datapulse_agents.tools import untrusted_json
from datapulse_core.errors import ConfigurationError, DependencyUnavailableError
from datapulse_core.interfaces import LLMMessage, LLMRequest, ToolCall, ToolSpec
from datapulse_core.models import EvidenceItem, RootCauseHypothesis

__all__ = [
    "ESCALATE_INCIDENT_TOOL",
    "PROMPT_VERSION",
    "SUBMIT_HYPOTHESIS_TOOL",
    "build_plan_messages",
    "build_rca_request",
    "load_prompt",
    "normalize_sql",
    "parse_escalation_call",
    "parse_hypothesis_call",
    "rca_tool_specs",
]

PROMPT_VERSION = "v1"
SUBMIT_HYPOTHESIS_TOOL = "submit_hypothesis"
ESCALATE_INCIDENT_TOOL = "escalate_incident"
_PROMPT_PACKAGE = "datapulse_agents.rca.prompt_templates"


@lru_cache(maxsize=16)
def load_prompt(name: str, version: str = PROMPT_VERSION) -> str:
    """Load a versioned prompt template from `datapulse_agents.rca.prompts`."""
    filename = f"{name}_{version}.md"
    try:
        text = files(_PROMPT_PACKAGE).joinpath(filename).read_text(encoding="utf-8").strip()
    except (FileNotFoundError, OSError) as exc:
        raise ConfigurationError(
            f"RCA prompt file {filename!r} not found",
            context={"prompt": name, "version": version},
        ) from exc
    if not text:
        raise ConfigurationError(
            f"RCA prompt file {filename!r} is empty",
            context={"prompt": name, "version": version},
        )
    return text


def rca_tool_specs(read_tools: Sequence[ToolSpec]) -> list[ToolSpec]:
    """Combine the read-only investigation tools with hypothesis and escalation tools."""
    return [
        *read_tools,
        ToolSpec(
            name=SUBMIT_HYPOTHESIS_TOOL,
            description=(
                "Submit the final root cause hypothesis once backed by at least 2 pieces of "
                "concrete evidence."
            ),
            input_schema=RootCauseHypothesis.model_json_schema(),
        ),
        ToolSpec(
            name=ESCALATE_INCIDENT_TOOL,
            description="Escalate the incident to a human when root cause cannot be established.",
            input_schema=EscalateInput.model_json_schema(),
        ),
    ]


def build_plan_messages(context: RCAContext, *, version: str = PROMPT_VERSION) -> list[LLMMessage]:
    """Create the initial user message starting from the incident's candidate root."""
    candidate_root = context.incident.candidate_root_node or "unknown"
    template = load_prompt("plan", version)
    content = template.format(
        candidate_root=candidate_root,
        incident_json=untrusted_json(context),
    )
    messages = [LLMMessage(role="user", content=content)]
    feedback_message = build_reviewer_feedback_message(context.reviewer_feedback)
    if feedback_message is not None:
        messages.append(feedback_message)
    return messages


def build_rca_request(
    model: str,
    messages: Sequence[LLMMessage],
    read_tools: Sequence[ToolSpec],
    *,
    version: str = PROMPT_VERSION,
    allow_decision: bool = True,
) -> LLMRequest:
    """Build a provider-neutral LLMRequest for one RCA reasoning turn."""
    return LLMRequest(
        model=model,
        system=load_prompt("system", version),
        messages=list(messages),
        tools=rca_tool_specs(read_tools) if allow_decision else list(read_tools),
        max_tokens=2048,
    )


def parse_hypothesis_call(call: ToolCall, query_digests: Mapping[str, str]) -> RootCauseHypothesis:
    """Validate a `submit_hypothesis` tool call and attach observed digests when omitted."""
    try:
        hypothesis = RootCauseHypothesis.model_validate(call.arguments)
    except ValidationError as exc:
        raise DependencyUnavailableError(
            "the model submitted an invalid root cause hypothesis",
            context={"errors": str(exc)},
        ) from None

    enriched: list[EvidenceItem] = []
    for item in hypothesis.evidence:
        if item.kind == "query" and item.query is not None:
            digest = query_digests.get(normalize_sql(item.query))
            trusted = digest if item.result_digest in (None, digest) else None
            item = item.model_copy(update={"result_digest": trusted})
        enriched.append(item)
    return hypothesis.model_copy(update={"evidence": enriched})


def parse_escalation_call(call: ToolCall) -> str:
    """Validate an `escalate_incident` tool call and return its reason."""
    try:
        parsed = EscalateInput.model_validate(call.arguments)
    except ValidationError:
        raise DependencyUnavailableError(
            "the model submitted an invalid escalation payload"
        ) from None
    return parsed.reason
