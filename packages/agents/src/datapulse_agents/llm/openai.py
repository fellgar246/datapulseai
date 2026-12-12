"""OpenAI Responses API adapter for synchronous LLM completions."""

import contextlib
import json
import time
from typing import Annotated, Any, cast

import httpx
from pydantic import BaseModel, Field, SecretStr, ValidationError

from datapulse_agents.llm.pricing import ModelPricing, Pricing
from datapulse_core.errors import ConfigurationError, DependencyUnavailableError, InvalidInputError
from datapulse_core.interfaces import (
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMUsage,
    ToolCall,
    ToolSpec,
)

__all__ = ["OpenAIProvider"]

_RESPONSES_URL = "https://api.openai.com/v1/responses"
_TIMEOUT = httpx.Timeout(120.0, connect=10.0)
_TRANSIENT_STATUSES = frozenset({429, 500, 502, 503, 504})
_Count = Annotated[int, Field(ge=0)]


class _InputTokensDetails(BaseModel):
    cached_tokens: _Count = 0


class _Usage(BaseModel):
    input_tokens: _Count
    output_tokens: _Count
    input_tokens_details: _InputTokensDetails | None = None


class _ResponsePayload(BaseModel):
    model: str
    output: list[dict[str, Any]]
    usage: _Usage
    status: str | None = None

    def completion(self, pricing: ModelPricing) -> LLMResponse:
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        # Failed and truncated responses still consume tokens, but their partial
        # output cannot be used as a tool invocation or carried into a later turn.
        completed_items = (
            [item for item in self.output if item.get("status") in (None, "completed")]
            if self.status in (None, "completed")
            else []
        )

        for item in completed_items:
            match item.get("type"):
                case "message":
                    content = item.get("content")
                    if not isinstance(content, list):
                        raise DependencyUnavailableError("the OpenAI API returned an invalid item")
                    for raw_part in cast(list[object], content):
                        if not isinstance(raw_part, dict):
                            continue
                        part = cast(dict[str, Any], raw_part)
                        text_value = part.get("text")
                        if part.get("type") in ("output_text", "text") and isinstance(
                            text_value, str
                        ):
                            text_parts.append(text_value)
                case "function_call":
                    call_id = item.get("call_id")
                    name = item.get("name")
                    raw_args = item.get("arguments")
                    if (
                        not isinstance(call_id, str)
                        or not call_id
                        or not isinstance(name, str)
                        or not name
                    ):
                        raise DependencyUnavailableError(
                            "the OpenAI API returned an invalid tool call"
                        )
                    parsed_args = _parse_arguments(raw_args)
                    calls.append(ToolCall(id=call_id, name=name, arguments=parsed_args))
                case "reasoning":
                    # Preserved verbatim in `assistant_message.content` for store=false.
                    pass
                case _:
                    pass

        usage = self.usage
        cached = usage.input_tokens_details.cached_tokens if usage.input_tokens_details else 0
        if cached > usage.input_tokens:
            raise DependencyUnavailableError("the OpenAI API returned invalid token usage")
        uncached_input = usage.input_tokens - cached

        # OpenAI `input_tokens` already includes `cached_tokens`; count them once and
        # apply the cache_read rate only to the cached slice.
        return LLMResponse(
            model=self.model,
            content="".join(text_parts),
            tool_calls=calls,
            usage=LLMUsage(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            ),
            cost_usd=pricing.cost_usd(
                input_tokens=uncached_input,
                output_tokens=usage.output_tokens,
                cache_read_tokens=cached,
            ),
            stop_reason=self.status,
            assistant_message=(
                LLMMessage(role="assistant", content=completed_items) if completed_items else None
            ),
        )


def _parse_arguments(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return cast(dict[str, Any], raw)
    if not isinstance(raw, str):
        raise DependencyUnavailableError("the OpenAI API returned invalid tool arguments")
    try:
        parsed: object = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        raise DependencyUnavailableError("the OpenAI API returned malformed tool JSON") from None
    if not isinstance(parsed, dict):
        raise DependencyUnavailableError("the OpenAI API returned non-object tool arguments")
    return cast(dict[str, Any], parsed)


def _translate_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.input_schema,
        }
        for tool in tools
    ]


def _translate_messages(messages: list[LLMMessage]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message.content, str):
            items.append({"type": "message", "role": message.role, "content": message.content})
            continue

        for block in message.content:
            block_type = block.get("type")
            if message.role == "user":
                if block_type == "tool_result":
                    call_id = block.get("tool_use_id")
                    if not isinstance(call_id, str) or not call_id:
                        raise InvalidInputError("tool_result block requires tool_use_id")
                    raw_out = block.get("content", "")
                    output_text = (
                        raw_out
                        if isinstance(raw_out, str)
                        else json.dumps(raw_out, separators=(",", ":"), ensure_ascii=False)
                    )
                    items.append(
                        {
                            "type": "function_call_output",
                            "call_id": call_id,
                            "output": output_text,
                        }
                    )
                elif block_type == "function_call_output":
                    items.append(dict(block))
                elif block_type == "text" and isinstance(block.get("text"), str):
                    items.append({"type": "message", "role": "user", "content": block["text"]})
                else:
                    raise InvalidInputError("unsupported user content block for OpenAI")
            else:
                if block_type in ("reasoning", "function_call", "message"):
                    items.append(dict(block))
                elif block_type == "text" and isinstance(block.get("text"), str):
                    items.append({"type": "message", "role": "assistant", "content": block["text"]})
                elif block_type == "tool_use":
                    call_id = block.get("id")
                    name = block.get("name")
                    if not isinstance(call_id, str) or not isinstance(name, str):
                        raise InvalidInputError("tool_use block requires id and name")
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": call_id,
                            "name": name,
                            "arguments": json.dumps(
                                block.get("input", {}),
                                separators=(",", ":"),
                                ensure_ascii=False,
                            ),
                        }
                    )
                else:
                    raise InvalidInputError("unsupported assistant content block for OpenAI")
    return items


class OpenAIProvider:
    """Complete requests via the OpenAI Responses API with local model pricing."""

    def __init__(
        self,
        api_key: SecretStr,
        pricing: Pricing,
        *,
        client: httpx.Client | None = None,
        max_retries: int | None = None,
    ) -> None:
        if not api_key.get_secret_value().strip():
            raise ConfigurationError("OPENAI_API_KEY is required for OpenAI API requests")
        self._api_key = api_key
        self._pricing = pricing
        self._client = client
        self._max_retries = (
            max_retries if max_retries is not None else (1 if client is not None else 3)
        )

    def complete(self, request: LLMRequest) -> LLMResponse:
        pricing = self._pricing.for_model(request.model)
        if not pricing.supports_temperature and request.temperature != 0:
            raise InvalidInputError(
                "this OpenAI model does not support custom temperature",
                context={"model": request.model},
            )

        payload: dict[str, Any] = {
            "model": request.model,
            "input": _translate_messages(request.messages),
            "max_output_tokens": request.max_tokens,
            "store": False,
        }
        if request.system is not None:
            payload["instructions"] = request.system
        if request.tools:
            payload["tools"] = _translate_tools(request.tools)
        if pricing.supports_temperature:
            payload["temperature"] = request.temperature
        else:
            # Request encrypted reasoning items so multi-turn calls preserve reasoning
            # continuity when `store=false`.
            payload["include"] = ["reasoning.encrypted_content"]

        post = self._client.post if self._client is not None else httpx.post
        response: httpx.Response | None = None
        for attempt in range(max(1, self._max_retries)):
            try:
                response = post(
                    _RESPONSES_URL,
                    json=payload,
                    timeout=_TIMEOUT,
                    follow_redirects=False,
                    headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
                )
            except httpx.RequestError:
                if attempt + 1 < self._max_retries:
                    time.sleep(min(2.0**attempt, 8.0))
                    continue
                raise DependencyUnavailableError("could not reach the OpenAI API") from None
            except (TypeError, ValueError):
                raise InvalidInputError("the LLM request must contain valid JSON") from None

            if response.status_code in _TRANSIENT_STATUSES and attempt + 1 < self._max_retries:
                retry_after = response.headers.get("retry-after")
                delay = min(2.0**attempt, 8.0)
                if retry_after is not None:
                    with contextlib.suppress(ValueError):
                        delay = min(max(float(retry_after), 0.5), 15.0)
                time.sleep(delay)
                continue
            break

        assert response is not None
        if not response.is_success:
            context = {"provider_status": response.status_code}
            if response.status_code in {401, 403}:
                raise ConfigurationError("the OpenAI API rejected its credentials", context=context)
            if response.status_code in {400, 413, 422}:
                raise InvalidInputError("the OpenAI API rejected the request", context=context)
            raise DependencyUnavailableError("the OpenAI API is unavailable", context=context)

        try:
            return _ResponsePayload.model_validate_json(response.content, strict=True).completion(
                pricing
            )
        except ValidationError:
            raise DependencyUnavailableError(
                "the OpenAI API returned an invalid response"
            ) from None
