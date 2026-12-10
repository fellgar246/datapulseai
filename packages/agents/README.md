# datapulse-agents

## LLM providers

Build the configured `LLMProvider` from runtime settings. Agent call sites choose `llm_model_fast` or `llm_model_reasoning` when they construct a request.

```python
from datapulse_agents.llm import build_llm_provider
from datapulse_core.interfaces import LLMMessage, LLMRequest
from datapulse_core.settings import get_settings

settings = get_settings()
provider = build_llm_provider(settings)
completion = provider.complete(
    LLMRequest(
        model=settings.llm_model_fast,
        messages=[LLMMessage(role="user", content="Reply with the word ready.")],
        max_tokens=128,
    )
)
```

| `DATAPULSE_LLM_MODE` | Behavior |
|---|---|
| `replay` (default) | Reads the cassette for the exact request. A missing record raises `NotFoundError`. Replay runs offline without API credentials. |
| `record` | Calls Claude and atomically saves the request and response as `<sha256>.json`. A new successful recording of the same request replaces the record. |
| `live` | Calls Claude and returns the result directly. |

Set `ANTHROPIC_API_KEY` for the `live` and `record` modes. `DATAPULSE_LLM_CASSETTE_DIR` defaults to `tests/cassettes`, relative to the process working directory. A cassette contains the full prompt, tool inputs and results, and model response. Use synthetic data for versioned fixtures and a separate directory for private recordings. The hash uses canonical JSON of the request, including the model, messages, system prompt, tool schemas and generation settings.

The Claude adapter uses the Messages API and standard service tier. It exposes text and client tool calls and keeps the full assistant turn in `LLMResponse.assistant_message`. Append that turn unchanged before the user message containing the `tool_result` blocks. The configured Claude 5.5 models use adaptive thinking defaults and omit `temperature`. [Messages API](https://platform.claude.com/docs/en/api/http/messages/create) · [Tool continuations](https://platform.claude.com/docs/en/build-with-claude/thinking-tool-workflows)

## Cost configuration

`LLMUsage.input_tokens` includes uncached tokens, cache reads and cache writes. `cost_usd` uses the separate rates for uncached input, output, cache reads and the two cache write lifetimes. Models with long-context pricing select the rate band using the full input token count. Replay returns the usage and cost captured when the cassette was recorded. [Claude API pricing](https://platform.claude.com/docs/en/about-claude/pricing)

The bundled [`prices.toml`](src/datapulse_agents/llm/prices.toml) supplies standard rates in USD per million tokens for the default models. Set `DATAPULSE_LLM_PRICING_PATH` to a TOML price book to override rates or configure another model. Add a `[models.<model-id>.rates]` table for each model used in live or record mode. Use `supports_temperature = false` in its model table when the API requires omitting that parameter.
