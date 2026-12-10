"""Load model-specific token prices and calculate standard request costs."""

import tomllib
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field

from datapulse_core.errors import ConfigurationError

Rate = Annotated[float, Field(ge=0, allow_inf_nan=False)]
_TOKENS_PER_MILLION = 1_000_000


class _PriceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class TokenRates(_PriceConfig):
    """USD per million tokens for each billing category."""

    input: Rate
    output: Rate
    cache_read: Rate
    cache_write_5m: Rate
    cache_write_1h: Rate


class LongContextRates(_PriceConfig):
    above_input_tokens: Annotated[int, Field(gt=0)]
    rates: TokenRates


class ModelPricing(_PriceConfig):
    rates: TokenRates
    long_context: LongContextRates | None = None
    supports_temperature: bool = True

    def cost_usd(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
        cache_write_5m_tokens: int = 0,
        cache_write_1h_tokens: int = 0,
    ) -> float:
        total_input = (
            input_tokens + cache_read_tokens + cache_write_5m_tokens + cache_write_1h_tokens
        )
        rates = self.rates
        if self.long_context and total_input > self.long_context.above_input_tokens:
            rates = self.long_context.rates
        return (
            input_tokens * rates.input
            + output_tokens * rates.output
            + cache_read_tokens * rates.cache_read
            + cache_write_5m_tokens * rates.cache_write_5m
            + cache_write_1h_tokens * rates.cache_write_1h
        ) / _TOKENS_PER_MILLION


class Pricing(_PriceConfig):
    """The price book for configured model IDs and aliases."""

    models: Annotated[dict[str, ModelPricing], Field(min_length=1)]

    @classmethod
    def load(cls, path: Path | None = None) -> Self:
        source = path if path is not None else files("datapulse_agents.llm").joinpath("prices.toml")
        try:
            return cls.model_validate(tomllib.loads(source.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            raise ConfigurationError(
                "cannot load LLM pricing configuration",
                context={"source": str(path) if path is not None else "bundled prices.toml"},
            ) from None

    def for_model(self, model: str) -> ModelPricing:
        try:
            return self.models[model]
        except KeyError:
            raise ConfigurationError(
                "LLM model has no pricing configured", context={"model": model}
            ) from None
