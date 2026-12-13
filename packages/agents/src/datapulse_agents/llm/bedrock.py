"""Amazon Bedrock Converse API implementation of `LLMProvider`."""

import importlib
from collections.abc import Iterable
from typing import Any, Protocol

from datapulse_core.errors import (
    ConfigurationError,
    DependencyUnavailableError,
    PermissionDeniedError,
)
from datapulse_core.interfaces import (
    LLMRequest,
    LLMResponse,
    LLMUsage,
    ToolCall,
)

__all__ = ["ALLOWED_BEDROCK_MODELS", "BedrockClient", "BedrockProvider"]

ALLOWED_BEDROCK_MODELS: frozenset[str] = frozenset(
    {
        "anthropic.claude-sonnet-4-6-20250514-v1:0",
        "anthropic.claude-haiku-4-5-20251001-v1:0",
        "us.anthropic.claude-sonnet-4-6-v1:0",
        "us.anthropic.claude-haiku-4-5-v1:0",
    }
)

# Per-1M token USD estimates for Bedrock Claude models.
_BEDROCK_RATES_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "anthropic.claude-sonnet-4-6-20250514-v1:0": (3.0, 15.0),
    "us.anthropic.claude-sonnet-4-6-v1:0": (3.0, 15.0),
    "anthropic.claude-haiku-4-5-20251001-v1:0": (0.8, 4.0),
    "us.anthropic.claude-haiku-4-5-v1:0": (0.8, 4.0),
}


class BedrockClient(Protocol):
    """Minimal boto3 `bedrock-runtime` client surface."""

    def converse(self, **kwargs: Any) -> dict[str, Any]: ...


class BedrockProvider:
    """`LLMProvider` invoking allowlisted Claude models via Amazon Bedrock Converse API."""

    def __init__(
        self,
        *,
        region: str = "us-east-1",
        allowed_models: Iterable[str] = ALLOWED_BEDROCK_MODELS,
        client: BedrockClient | None = None,
    ) -> None:
        self._region = region
        self._allowed_models = frozenset(allowed_models)
        self._client = client

    def _get_client(self) -> BedrockClient:
        if self._client is not None:
            return self._client
        try:
            boto3 = importlib.import_module("boto3")
        except ImportError as exc:
            raise ConfigurationError(
                "boto3 is required for BedrockProvider; install boto3 in AWS environments"
            ) from exc
        self._client = boto3.client("bedrock-runtime", region_name=self._region)
        assert self._client is not None
        return self._client

    def complete(self, request: LLMRequest) -> LLMResponse:
        if request.model not in self._allowed_models:
            raise PermissionDeniedError(
                f"model {request.model!r} is not in the Bedrock allowlist",
                context={"model": request.model},
            )

        messages: list[dict[str, Any]] = []
        for msg in request.messages:
            if isinstance(msg.content, str):
                content_blocks: list[dict[str, Any]] = [{"text": msg.content}]
            else:
                content_blocks = [_translate_block(b) for b in msg.content]
            messages.append({"role": msg.role, "content": content_blocks})

        kwargs: dict[str, Any] = {
            "modelId": request.model,
            "system": [{"text": request.system}],
            "messages": messages,
            "inferenceConfig": {"maxTokens": request.max_tokens},
        }
        if request.tools:
            kwargs["toolConfig"] = {
                "tools": [
                    {
                        "toolSpec": {
                            "name": t.name,
                            "description": t.description,
                            "inputSchema": {"json": t.input_schema},
                        }
                    }
                    for t in request.tools
                ]
            }

        try:
            raw = self._get_client().converse(**kwargs)
        except Exception as exc:
            raise DependencyUnavailableError(
                f"Bedrock converse call failed: {type(exc).__name__}"
            ) from exc

        output_msg = raw.get("output", {}).get("message", {})
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in output_msg.get("content", []):
            if "text" in block:
                text_parts.append(str(block["text"]))
            elif "toolUse" in block:
                tu = block["toolUse"]
                tool_calls.append(
                    ToolCall(
                        id=str(tu["toolUseId"]),
                        name=str(tu["name"]),
                        arguments=dict(tu.get("input", {})),
                    )
                )

        usage_raw = raw.get("usage", {})
        in_tok = int(usage_raw.get("inputTokens", 0))
        out_tok = int(usage_raw.get("outputTokens", 0))
        in_rate, out_rate = _BEDROCK_RATES_USD_PER_MTOK.get(request.model, (3.0, 15.0))
        cost_usd = round((in_tok * in_rate + out_tok * out_rate) / 1_000_000, 6)

        return LLMResponse(
            model=request.model,
            content="\n".join(text_parts),
            tool_calls=tool_calls,
            usage=LLMUsage(input_tokens=in_tok, output_tokens=out_tok),
            cost_usd=cost_usd,
        )


def _translate_block(block: dict[str, Any]) -> dict[str, Any]:
    btype = block.get("type")
    if btype == "tool_use":
        return {
            "toolUse": {
                "toolUseId": block["id"],
                "name": block["name"],
                "input": block.get("input", {}),
            }
        }
    if btype == "tool_result":
        return {
            "toolResult": {
                "toolUseId": block["tool_use_id"],
                "content": [{"text": str(block.get("content", ""))}],
            }
        }
    return {"text": str(block.get("text", ""))}
