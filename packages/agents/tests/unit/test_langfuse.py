"""Unit tests for Langfuse LLM call recording and no-op behavior when unconfigured."""

import json

import httpx

from datapulse_agents.llm.langfuse import LangfuseClient, LangfuseProvider, wrap_with_langfuse
from datapulse_core.interfaces import LLMMessage, LLMRequest, LLMResponse, LLMUsage
from datapulse_core.settings import Settings
from datapulse_core.tracing import start_span


class DummyProvider:
    def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(
            model=request.model,
            content="ok",
            tool_calls=[],
            usage=LLMUsage(input_tokens=100, output_tokens=50),
            cost_usd=0.0012,
        )


def _base_settings(**overrides: object) -> Settings:
    data: dict[str, object] = {
        "env": "ci",
        "db_url": "postgresql+psycopg://u:p@127.0.0.1:5432/db",
        "db_agent_url": "postgresql+psycopg://u:p@127.0.0.1:5432/db",
        "db_executor_url": "postgresql+psycopg://u:p@127.0.0.1:5432/db",
        "db_pipeline_url": "postgresql+psycopg://u:p@127.0.0.1:5432/db",
        "redis_url": "redis://127.0.0.1:6379/0",
        "jwt_secret": "test-secret",
    }
    data.update(overrides)
    return Settings.model_validate(data)


def test_wrap_with_langfuse_is_noop_when_unconfigured() -> None:
    inner = DummyProvider()
    wrapped = wrap_with_langfuse(inner, _base_settings())
    assert wrapped is inner


def test_langfuse_provider_records_generation_with_prompt_version_and_scores() -> None:
    batches: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/api/public/ingestion")
        batches.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200)

    client = LangfuseClient(
        host="http://langfuse.test",
        public_key="pk-test",
        secret_key="sk-test",
        transport=httpx.MockTransport(handler),
    )
    provider = LangfuseProvider(DummyProvider(), client, prompt_version="v2")

    req = LLMRequest(
        model="gpt-5.4-mini",
        system="Be concise.",
        messages=[LLMMessage(role="user", content="hello")],
        max_tokens=256,
    )
    with start_span("rca.run", trace_id="0123456789abcdef0123456789abcdef"):
        resp = provider.complete(req)
        assert resp.content == "ok"
        client.record_score(
            trace_id="0123456789abcdef0123456789abcdef",
            name="rca_top1",
            value=1.0,
            comment="matched root_node",
        )

    assert len(batches) == 2
    gen_batch = batches[0]["batch"]
    assert isinstance(gen_batch, list)
    gen_body = gen_batch[0]["body"]
    assert gen_body["model"] == "gpt-5.4-mini"
    assert gen_body["metadata"]["prompt_version"] == "v2"
    assert gen_body["traceId"] == "0123456789abcdef0123456789abcdef"

    score_batch = batches[1]["batch"]
    assert isinstance(score_batch, list)
    assert score_batch[0]["type"] == "score-create"
    assert score_batch[0]["body"]["name"] == "rca_top1"
