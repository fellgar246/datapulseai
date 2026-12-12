"""Build an LLM provider from the application's runtime settings."""

import httpx

from datapulse_agents.llm.anthropic import AnthropicProvider
from datapulse_agents.llm.cassette import CassetteProvider
from datapulse_agents.llm.openai import OpenAIProvider
from datapulse_agents.llm.pricing import Pricing
from datapulse_core.errors import ConfigurationError
from datapulse_core.interfaces import LLMProvider
from datapulse_core.settings import Settings

__all__ = ["build_llm_provider"]


def build_llm_provider(settings: Settings, *, client: httpx.Client | None = None) -> LLMProvider:
    """Build the configured provider and apply record or replay mode."""
    if settings.llm_mode == "replay":
        return CassetteProvider(settings.llm_cassette_dir)

    pricing = Pricing.load(settings.llm_pricing_path)
    provider: LLMProvider
    if settings.llm_provider == "anthropic":
        if settings.anthropic_api_key is None:
            raise ConfigurationError("ANTHROPIC_API_KEY is required for Claude API requests")
        provider = AnthropicProvider(settings.anthropic_api_key, pricing, client=client)
    elif settings.llm_provider == "openai":
        if settings.openai_api_key is None:
            raise ConfigurationError("OPENAI_API_KEY is required for OpenAI API requests")
        provider = OpenAIProvider(settings.openai_api_key, pricing, client=client)
    else:
        raise ConfigurationError(
            "LLM provider does not support this mode",
            context={"provider": settings.llm_provider, "mode": settings.llm_mode},
        )

    if settings.llm_mode == "record":
        return CassetteProvider(settings.llm_cassette_dir, recorder=provider)
    return provider
