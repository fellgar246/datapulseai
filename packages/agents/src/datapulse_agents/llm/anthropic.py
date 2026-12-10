"""Claude Messages API adapter for synchronous LLM completions."""

from typing import Annotated, Any

import httpx
from pydantic import BaseModel, Field, SecretStr, ValidationError

from datapulse_agents.llm.pricing import ModelPricing, Pricing
from datapulse_core.errors import ConfigurationError, DependencyUnavailableError, InvalidInputError
from datapulse_core.interfaces import LLMMessage, LLMRequest, LLMResponse, LLMUsage, ToolCall

_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
_API_VERSION = "2026-10-21"
_TIMEOUT = httpx.Timeout(120.0, connect=10.0)
_Count = Annotated[int, Field(ge=0)]


class _CacheCreation(BaseModel):
    ephemeral_5m_input_tokens: _Count = 0
    ephemeral_1h_input_tokens: _Count = 0


class _Usage(BaseModel):
    input_tokens: _Count
    output_tokens: _Count
    cache_read_input_tokens: _Count | None = None
    cache_creation_input_tokens: _Count | None = None
    cache_creation: _CacheCreation | None = None


class _Message(BaseModel):
    model: str
    content: list[dict[str, Any]]
    usage: _Usage
    stop_reason: str | None = None

    def completion(self, pricing: ModelPricing) -> LLMResponse:
        text: list[str] = []
        calls: list[ToolCall] = []
        for block in self.content:
            match block.get("type"):
                case "text":
                    text.append(_TextBlock.model_validate(block, strict=True).text)
                case "tool_use":
                    calls.append(
                        ToolCall.model_validate(
                            {**block, "arguments": block.get("input")}, strict=True
                        )
                    )
                case _:
                    # Preserve signed thinking and other blocks in the assistant turn.
                    pass

        usage = self.usage
        read = usage.cache_read_input_tokens or 0
        if usage.cache_creation is None:
            write_5m, write_1h = usage.cache_creation_input_tokens or 0, 0
        else:
            write_5m = usage.cache_creation.ephemeral_5m_input_tokens
            write_1h = usage.cache_creation.ephemeral_1h_input_tokens
        return LLMResponse(
            model=self.model,
            content="".join(text),
            tool_calls=calls,
            usage=LLMUsage(
                input_tokens=usage.input_tokens + read + write_5m + write_1h,
                output_tokens=usage.output_tokens,
            ),
            cost_usd=pricing.cost_usd(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=read,
                cache_write_5m_tokens=write_5m,
                cache_write_1h_tokens=write_1h,
            ),
            stop_reason=self.stop_reason,
            assistant_message=LLMMessage(role="assistant", content=self.content),
        )


class _TextBlock(BaseModel):
    text: str


class AnthropicProvider:
    """Complete requests with a locally configured model price book."""

    def __init__(
        self, api_key: SecretStr, pricing: Pricing, *, client: httpx.Client | None = None
    ) -> None:
        if not api_key.get_secret_value().strip():
            raise ConfigurationError("ANTHROPIC_API_KEY is required for Claude API requests")
        self._api_key = api_key
        self._pricing = pricing
        self._client = client

    def complete(self, request: LLMRequest) -> LLMResponse:
        pricing = self._pricing.for_model(request.model)
        if not pricing.supports_temperature and request.temperature != 0:
            raise InvalidInputError(
                "this Claude model does not support custom temperature",
                context={"model": request.model},
            )
        try:
            payload = request.model_dump(exclude_defaults=True, exclude_none=True)
        except ValueError:
            raise InvalidInputError("the LLM request must contain valid JSON") from None
        payload["service_tier"] = "standard_only"
        if pricing.supports_temperature:
            payload["temperature"] = request.temperature

        # Use a caller-owned client when the caller can reuse the connection pool.
        post = self._client.post if self._client is not None else httpx.post
        try:
            response = post(
                _MESSAGES_URL,
                json=payload,
                timeout=_TIMEOUT,
                follow_redirects=False,
                headers={
                    "Authorization": f"Bearer {self._api_key.get_secret_value()}",
                    "anthropic-version": _API_VERSION,
                },
            )
        except httpx.RequestError:
            raise DependencyUnavailableError("could not reach the Claude API") from None
        except (TypeError, ValueError):
            raise InvalidInputError("the LLM request must contain valid JSON") from None

        if not response.is_success:
            context = {"provider_status": response.status_code}
            if response.status_code in {401, 403}:
                raise ConfigurationError("the Claude API rejected its credentials", context=context)
            if response.status_code in {400, 413, 422}:
                raise InvalidInputError("the Claude API rejected the request", context=context)
            raise DependencyUnavailableError("the Claude API is unavailable", context=context)

        try:
            return _Message.model_validate_json(response.content, strict=True).completion(pricing)
        except ValidationError:
            raise DependencyUnavailableError("the Claude API returned an invalid message") from None
