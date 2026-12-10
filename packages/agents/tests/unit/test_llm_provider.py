"""Exercise the Claude adapter and cassette modes without outside services."""

import json
from pathlib import Path
from typing import Any, NoReturn

import httpx
import pytest
from pydantic import SecretStr

from datapulse_agents.llm import build_llm_provider
from datapulse_agents.llm.anthropic import AnthropicProvider
from datapulse_agents.llm.cassette import CassetteProvider, prompt_hash
from datapulse_agents.llm.pricing import Pricing
from datapulse_core.errors import (
    ConfigurationError,
    DependencyUnavailableError,
    InvalidInputError,
    NotFoundError,
)
from datapulse_core.interfaces import LLMMessage, LLMRequest, LLMResponse, ToolCall, ToolSpec
from datapulse_core.settings import Settings

pytestmark = pytest.mark.unit
CASSETTES = Path(__file__).resolve().parents[4] / "tests" / "cassettes"
FAST_MODEL = "claude-haiku-5-5"
REASONING_MODEL = "claude-sonnet-5-5"
FIXTURE_KEY = "fixture-key"


def _settings(**overrides: object) -> Settings:
    return Settings.model_validate(
        {
            "db_url": "postgresql://api@localhost/datapulse",
            "db_pipeline_url": "postgresql://pipeline@localhost/datapulse",
            "db_agent_url": "postgresql://agent@localhost/datapulse",
            "db_executor_url": "postgresql://executor@localhost/datapulse",
            "redis_url": "redis://localhost:6379/0",
            "jwt_secret": "fixture-value",
            "llm_provider": "anthropic",
            "llm_mode": "replay",
            "llm_model_fast": FAST_MODEL,
            "llm_model_reasoning": REASONING_MODEL,
            "llm_cassette_dir": CASSETTES,
            "llm_pricing_path": None,
            "ANTHROPIC_API_KEY": None,
            **overrides,
        }
    )


def _request(model: str = FAST_MODEL) -> LLMRequest:
    return LLMRequest(
        model=model,
        messages=[LLMMessage(role="user", content="Reply with the word ready.")],
        max_tokens=128,
    )


def _wire_result(**changes: object) -> dict[str, object]:
    return {
        "model": FAST_MODEL,
        "content": [{"type": "text", "text": "ready"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 15, "output_tokens": 4},
        **changes,
    }


def test_replay_uses_a_committed_cassette_without_a_key_or_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def deny_network(*args: object, **kwargs: object) -> NoReturn:
        pytest.fail("replay tried to send an HTTP request")

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(httpx.Client, "send", deny_network)
    settings = _settings(llm_pricing_path=CASSETTES / "missing.toml")
    provider = build_llm_provider(settings)

    assert settings.anthropic_api_key is None
    response = provider.complete(_request(settings.llm_model_fast))
    assert response.content == "ready"
    assert response.usage.total_tokens == 19
    assert response.cost_usd == pytest.approx(0.0000035)


def test_live_completes_a_tool_exchange_and_prices_prompt_caching(tmp_path: Path) -> None:
    blocks = [
        {"type": "thinking", "thinking": "", "signature": "fixture-signature"},
        {"type": "text", "text": "Checking "},
        {"type": "text", "text": "lineage."},
        {
            "type": "tool_use",
            "id": "toolu_fixture",
            "name": "lookup_dataset",
            "input": {"dataset": "raw.orders"},
        },
    ]
    requests: list[dict[str, Any]] = []

    def send(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.anthropic.com/v1/messages"
        assert request.headers["authorization"] == f"Bearer {FIXTURE_KEY}"
        assert request.headers["anthropic-version"] == "2026-10-21"
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_wire_result(
                    model=REASONING_MODEL,
                    content=blocks,
                    stop_reason="tool_use",
                    usage={
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "cache_read_input_tokens": 30,
                        "cache_creation_input_tokens": 60,
                        "cache_creation": {
                            "ephemeral_5m_input_tokens": 20,
                            "ephemeral_1h_input_tokens": 40,
                        },
                    },
                ),
            )
        return httpx.Response(200, json=_wire_result(model=REASONING_MODEL, content=[]))

    tool = ToolSpec(
        name="lookup_dataset",
        description="Read one dataset's catalog entry.",
        input_schema={"type": "object", "properties": {"dataset": {"type": "string"}}},
    )
    settings = _settings(llm_mode="live", llm_cassette_dir=tmp_path, ANTHROPIC_API_KEY=FIXTURE_KEY)
    request = LLMRequest(
        model=settings.llm_model_reasoning,
        system="Answer from the catalog.",
        messages=[LLMMessage(role="user", content="Which dataset receives orders?")],
        tools=[tool],
        max_tokens=128,
    )
    with httpx.Client(transport=httpx.MockTransport(send)) as http:
        provider = build_llm_provider(settings, client=http)
        response = provider.complete(request)
        assert response.content == "Checking lineage."
        assert response.stop_reason == "tool_use"
        assert response.tool_calls == [
            ToolCall(id="toolu_fixture", name="lookup_dataset", arguments={"dataset": "raw.orders"})
        ]
        assert response.assistant_message is not None
        assert response.usage.input_tokens == 100
        assert response.usage.output_tokens == 5
        assert response.cost_usd == pytest.approx(0.000283)
        result = LLMMessage(
            role="user",
            content=[{"type": "tool_result", "tool_use_id": "toolu_fixture", "content": "Found"}],
        )
        provider.complete(
            request.model_copy(
                update={"messages": [*request.messages, response.assistant_message, result]}
            )
        )

    assert requests[0] == {
        "model": REASONING_MODEL,
        "system": "Answer from the catalog.",
        "messages": [{"role": "user", "content": "Which dataset receives orders?"}],
        "tools": [tool.model_dump(mode="json")],
        "max_tokens": 128,
        "service_tier": "standard_only",
    }
    assert requests[1]["messages"][1] == {"role": "assistant", "content": blocks}
    assert requests[1]["messages"][2] == result.model_dump(mode="json")
    assert not list(tmp_path.iterdir())


def test_record_stores_request_and_response_under_the_prompt_hash(tmp_path: Path) -> None:
    settings = _settings(
        llm_mode="record", llm_cassette_dir=tmp_path, ANTHROPIC_API_KEY=FIXTURE_KEY
    )
    request = _request(settings.llm_model_fast)
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_wire_result()))
    ) as client:
        response = build_llm_provider(settings, client=client).complete(request)

    [path] = list(tmp_path.iterdir())
    assert path.name == f"{prompt_hash(request)}.json"
    actual = path.read_text(encoding="utf-8")
    assert FIXTURE_KEY not in actual
    assert json.loads(actual) == {
        "version": 1,
        "request": request.model_dump(mode="json"),
        "response": response.model_dump(mode="json"),
    }
    assert CassetteProvider(tmp_path).complete(request) == response


def test_hash_normalizes_object_keys_and_includes_generation_settings() -> None:
    original = _request().model_copy(
        update={
            "messages": [
                LLMMessage(role="user", content=[{"type": "text", "text": "café"}]),
            ]
        }
    )
    reordered = original.model_copy(
        update={
            "messages": [
                LLMMessage(role="user", content=[{"text": "café", "type": "text"}]),
            ]
        }
    )
    assert prompt_hash(original) == prompt_hash(reordered)
    for changes in (
        {"model": REASONING_MODEL},
        {"max_tokens": 99},
        {"temperature": 0.5},
        {"system": "new"},
    ):
        assert prompt_hash(original.model_copy(update=changes)) != prompt_hash(original)


def test_replay_rejects_a_missing_corrupt_or_mismatched_cassette(tmp_path: Path) -> None:
    provider = CassetteProvider(tmp_path)
    request = _request(REASONING_MODEL)
    wrong_path = tmp_path / f"{prompt_hash(request)}.json"

    with pytest.raises(NotFoundError, match="no LLM cassette"):
        provider.complete(request)

    wrong_path.write_text("{", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="cannot read LLM cassette"):
        provider.complete(request)

    fixture = CASSETTES / f"{prompt_hash(_request())}.json"
    wrong_path.write_bytes(fixture.read_bytes())
    with pytest.raises(ConfigurationError, match="does not match"):
        provider.complete(request)


def test_cassette_keeps_existing_record_if_replacement_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request()
    destination = tmp_path / f"{prompt_hash(request)}.json"
    previous = (CASSETTES / destination.name).read_bytes()
    destination.write_bytes(previous)

    class Recorder:
        def complete(self, request: LLMRequest) -> LLMResponse:
            return (
                CassetteProvider(CASSETTES).complete(request).model_copy(update={"content": "new"})
            )

    def fail_replace(*args: object) -> NoReturn:
        raise PermissionError("fixture write failure")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(ConfigurationError, match="cannot save LLM cassette"):
        CassetteProvider(tmp_path, recorder=Recorder()).complete(request)
    assert destination.read_bytes() == previous
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize(
    ("status", "error"),
    [(400, InvalidInputError), (401, ConfigurationError), (429, DependencyUnavailableError)],
)
def test_translates_http_errors_without_exposing_response_bodies(
    status: int, error: type[Exception]
) -> None:
    def send(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "private provider error detail"})

    with httpx.Client(transport=httpx.MockTransport(send)) as client:
        provider = AnthropicProvider(SecretStr(FIXTURE_KEY), Pricing.load(), client=client)
        with pytest.raises(error, match="Claude API") as caught:
            provider.complete(_request())

    assert "private provider error detail" not in str(caught.value)


def test_rejects_an_unknown_model_and_unsupported_temperature_before_http() -> None:
    def deny_network(*args: object) -> NoReturn:
        pytest.fail("an invalid request reached the Claude API")

    with httpx.Client(transport=httpx.MockTransport(deny_network)) as client:
        provider = AnthropicProvider(SecretStr(FIXTURE_KEY), Pricing.load(), client=client)
        with pytest.raises(ConfigurationError, match="no pricing configured"):
            provider.complete(_request("unpriced-model"))
        with pytest.raises(InvalidInputError, match="custom temperature"):
            provider.complete(_request().model_copy(update={"temperature": 0.7}))


def test_live_loads_a_pricing_override_and_charges_an_unsplit_cache_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = "custom-model"
    price_file = tmp_path / "rates.toml"
    price_file.write_text(
        "[models.custom-model.rates]\n"
        "input = 4\noutput = 15\ncache_read = 0.3\ncache_write_5m = 5\ncache_write_1h = 8\n",
        encoding="utf-8",
    )

    def send(url: str, *, json: dict[str, object], **kwargs: object) -> httpx.Response:
        assert json["model"] == model
        assert json["temperature"] == 0.7
        return httpx.Response(
            200,
            json=_wire_result(
                model=model,
                usage={
                    "input_tokens": 10,
                    "output_tokens": 2,
                    "cache_read_input_tokens": 4,
                    "cache_creation_input_tokens": 3,
                },
            ),
        )

    monkeypatch.setattr(httpx, "post", send)
    settings = _settings(
        llm_mode="live",
        llm_pricing_path=price_file,
        llm_model_fast=model,
        ANTHROPIC_API_KEY=FIXTURE_KEY,
    )
    response = build_llm_provider(settings).complete(
        _request(settings.llm_model_fast).model_copy(update={"temperature": 0.7})
    )
    assert response.usage.input_tokens == 17
    assert response.cost_usd == pytest.approx(0.0000862)


def test_haiku_context_tier_includes_cached_input_and_reprices_the_whole_request() -> None:
    pricing = Pricing.load().for_model(FAST_MODEL)
    assert pricing.cost_usd(
        input_tokens=99_999, cache_read_tokens=1, output_tokens=10
    ) == pytest.approx(0.01000491)
    assert pricing.cost_usd(
        input_tokens=99_999, cache_read_tokens=2, output_tokens=10
    ) == pytest.approx(0.0500246)


def test_rejects_bad_pricing_configuration_and_unavailable_cassette_live_mode(
    tmp_path: Path,
) -> None:
    with pytest.raises(ConfigurationError, match="LLM provider does not support"):
        build_llm_provider(_settings(llm_mode="live", llm_provider="cassette"))
    with pytest.raises(ConfigurationError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider(SecretStr(""), Pricing.load())

    malformed = tmp_path / "rates.toml"
    malformed.write_text("[models.fast.rates]\ninput = -1", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="cannot load LLM pricing configuration"):
        Pricing.load(malformed)


def test_translates_connection_and_message_decoding_failures() -> None:
    def fail(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("private transport detail")

    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        provider = AnthropicProvider(SecretStr(FIXTURE_KEY), Pricing.load(), client=client)
        with pytest.raises(DependencyUnavailableError, match="could not reach"):
            provider.complete(_request())

    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=_wire_result(usage={})))
    with httpx.Client(transport=transport) as client:
        provider = AnthropicProvider(SecretStr(FIXTURE_KEY), Pricing.load(), client=client)
        with pytest.raises(DependencyUnavailableError, match="invalid message"):
            provider.complete(_request())


def test_rejects_a_non_json_cassette_request(tmp_path: Path) -> None:
    request = _request().model_copy(
        update={
            "messages": [
                LLMMessage(role="user", content=[{"type": "text", "text": float("nan")}]),
            ]
        }
    )
    with pytest.raises(InvalidInputError, match="valid JSON"):
        CassetteProvider(tmp_path).complete(request)
