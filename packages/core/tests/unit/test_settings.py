"""Tests for environment-based configuration."""

from pathlib import Path

import pytest

from datapulse_core.errors import ConfigurationError
from datapulse_core.settings import (
    Settings,
    load_event_settings,
    load_incident_settings,
    load_settings,
)

REQUIRED_ENV = {
    "DATAPULSE_DB_URL": "postgresql+psycopg://api:secret@localhost:5432/datapulse",
    "DATAPULSE_DB_AGENT_URL": "postgresql+psycopg://agent:secret@localhost:5432/datapulse",
    "DATAPULSE_DB_EXECUTOR_URL": "postgresql+psycopg://executor:secret@localhost:5432/datapulse",
    "DATAPULSE_DB_PIPELINE_URL": "postgresql+psycopg://pipeline:secret@localhost:5432/datapulse",
    "DATAPULSE_REDIS_URL": "redis://localhost:6379/0",
    "DATAPULSE_JWT_SECRET": "test-jwt-secret",
}


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Remove every DataPulse variable so tests do not depend on the host environment."""
    import os

    for name in list(os.environ):
        if name.startswith("DATAPULSE_") or name == "ANTHROPIC_API_KEY":
            monkeypatch.delenv(name)
    return monkeypatch


@pytest.fixture
def required_env(clean_env: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name, value in REQUIRED_ENV.items():
        clean_env.setenv(name, value)
    return clean_env


@pytest.mark.unit
def test_loads_required_values_and_defaults(required_env: pytest.MonkeyPatch) -> None:
    settings = load_settings(env_file=None)

    assert settings.db_url.get_secret_value() == REQUIRED_ENV["DATAPULSE_DB_URL"]
    assert settings.db_pipeline_url.get_secret_value() == REQUIRED_ENV["DATAPULSE_DB_PIPELINE_URL"]
    assert str(settings.redis_url) == "redis://localhost:6379/0"
    assert settings.env == "local"
    assert settings.warehouse_kind == "duckdb"
    assert settings.warehouse_path == Path("./data/warehouse.duckdb")
    assert settings.db_simulator_url is None
    assert settings.landing_dir == Path("./data/landing")
    assert settings.llm_provider == "anthropic"
    assert settings.llm_mode == "replay"
    assert settings.llm_model_reasoning == "claude-sonnet-5-5"
    assert settings.llm_model_fast == "claude-haiku-5-5"
    assert settings.llm_cassette_dir == Path("tests/cassettes")
    assert settings.llm_pricing_path is None
    assert settings.anthropic_api_key is None
    assert settings.agent_max_steps == 20
    assert settings.agent_max_tokens == 200_000
    assert settings.agent_max_cost_usd == pytest.approx(0.50)
    assert settings.agent_min_confidence == pytest.approx(0.5)
    assert settings.embeddings_provider == "local"
    assert settings.incident_min_severity == "medium"
    assert settings.incident_group_window_ticks == 3
    assert settings.otel_endpoint is None
    assert settings.langfuse_host is None


@pytest.mark.unit
def test_parses_typed_overrides(required_env: pytest.MonkeyPatch) -> None:
    required_env.setenv("DATAPULSE_ENV", "ci")
    required_env.setenv("DATAPULSE_AGENT_MAX_STEPS", "7")
    required_env.setenv("DATAPULSE_AGENT_MAX_COST_USD", "1.25")
    required_env.setenv("DATAPULSE_LLM_CASSETTE_DIR", "/tmp/cassettes")
    required_env.setenv("DATAPULSE_LLM_PRICING_PATH", "/tmp/model-prices.toml")
    required_env.setenv("DATAPULSE_WAREHOUSE_PATH", "/tmp/wh.duckdb")
    required_env.setenv("DATAPULSE_OTEL_ENDPOINT", "http://localhost:4317")
    required_env.setenv("DATAPULSE_DB_SIMULATOR_URL", "postgresql+psycopg://sim:pw@db/datapulse")
    required_env.setenv("DATAPULSE_LANDING_DIR", "/tmp/landing")

    settings = load_settings(env_file=None)

    assert settings.env == "ci"
    assert settings.agent_max_steps == 7
    assert settings.agent_max_cost_usd == pytest.approx(1.25)
    assert settings.llm_cassette_dir == Path("/tmp/cassettes")
    assert settings.llm_pricing_path == Path("/tmp/model-prices.toml")
    assert settings.warehouse_path == Path("/tmp/wh.duckdb")
    assert str(settings.otel_endpoint) == "http://localhost:4317/"
    assert settings.db_simulator_url is not None
    assert "pw" not in repr(settings.db_simulator_url)
    assert settings.landing_dir == Path("/tmp/landing")


@pytest.mark.unit
def test_loads_the_incident_threshold_without_connection_settings(
    clean_env: pytest.MonkeyPatch,
) -> None:
    assert load_incident_settings(env_file=None).incident_min_severity == "medium"
    clean_env.setenv("DATAPULSE_INCIDENT_MIN_SEVERITY", "high")
    clean_env.setenv("DATAPULSE_INCIDENT_GROUP_WINDOW_TICKS", "2")
    settings = load_incident_settings(env_file=None)
    assert settings.incident_min_severity == "high"
    assert settings.incident_group_window_ticks == 2


@pytest.mark.unit
def test_loads_an_optional_webhook_and_masks_the_url(clean_env: pytest.MonkeyPatch) -> None:
    assert load_event_settings(env_file=None).event_webhook_url is None
    clean_env.setenv("DATAPULSE_EVENT_WEBHOOK_URL", "https://events.test/private-path")
    settings = load_event_settings(env_file=None)
    assert settings.event_webhook_url is not None
    assert settings.event_webhook_url.get_secret_value() == "https://events.test/private-path"
    assert "private-path" not in repr(settings)
    clean_env.setenv("DATAPULSE_EVENT_WEBHOOK_URL", "file:///private-path")
    with pytest.raises(ConfigurationError, match="DATAPULSE_EVENT_WEBHOOK_URL") as raised:
        load_event_settings(env_file=None)
    assert "private-path" not in str(raised.value)


@pytest.mark.unit
def test_missing_db_url_names_the_variable(required_env: pytest.MonkeyPatch) -> None:
    required_env.delenv("DATAPULSE_DB_URL")

    with pytest.raises(ConfigurationError) as exc_info:
        load_settings(env_file=None)

    assert "DATAPULSE_DB_URL" in str(exc_info.value)
    assert exc_info.value.code == "configuration_invalid"
    assert exc_info.value.context["missing"] == ["DATAPULSE_DB_URL"]


@pytest.mark.unit
def test_lists_every_missing_variable(clean_env: pytest.MonkeyPatch) -> None:
    with pytest.raises(ConfigurationError) as exc_info:
        load_settings(env_file=None)

    message = str(exc_info.value)
    for name in REQUIRED_ENV:
        assert name in message


@pytest.mark.unit
def test_invalid_value_names_the_variable(required_env: pytest.MonkeyPatch) -> None:
    required_env.setenv("DATAPULSE_AGENT_MAX_STEPS", "zero")

    with pytest.raises(ConfigurationError) as exc_info:
        load_settings(env_file=None)

    assert "DATAPULSE_AGENT_MAX_STEPS" in str(exc_info.value)
    assert exc_info.value.context["invalid"] == ["DATAPULSE_AGENT_MAX_STEPS"]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DATAPULSE_ENV", "production"),
        ("DATAPULSE_AGENT_MAX_STEPS", "0"),
        ("DATAPULSE_AGENT_MAX_COST_USD", "inf"),
        ("DATAPULSE_AGENT_MIN_CONFIDENCE", "1.5"),
        ("DATAPULSE_INCIDENT_MIN_SEVERITY", "urgent"),
        ("DATAPULSE_INCIDENT_GROUP_WINDOW_TICKS", "0"),
        ("DATAPULSE_DB_URL", "mysql://localhost/datapulse"),
    ],
)
def test_rejects_out_of_range_values(
    required_env: pytest.MonkeyPatch, name: str, value: str
) -> None:
    required_env.setenv(name, value)

    with pytest.raises(ConfigurationError, match=name):
        load_settings(env_file=None)


@pytest.mark.unit
@pytest.mark.parametrize("mode", ["live", "record"])
def test_live_llm_modes_require_an_api_key(required_env: pytest.MonkeyPatch, mode: str) -> None:
    required_env.setenv("DATAPULSE_LLM_MODE", mode)

    with pytest.raises(ConfigurationError, match="ANTHROPIC_API_KEY"):
        load_settings(env_file=None)

    required_env.setenv("ANTHROPIC_API_KEY", "sk-test")
    settings = load_settings(env_file=None)
    assert settings.anthropic_api_key is not None
    assert settings.anthropic_api_key.get_secret_value() == "sk-test"


@pytest.mark.unit
def test_empty_values_count_as_unset(required_env: pytest.MonkeyPatch) -> None:
    required_env.setenv("ANTHROPIC_API_KEY", "")
    required_env.setenv("DATAPULSE_OTEL_ENDPOINT", "")

    settings = load_settings(env_file=None)

    assert settings.anthropic_api_key is None
    assert settings.otel_endpoint is None


@pytest.mark.unit
def test_reads_values_from_an_env_file(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("\n".join(f"{name}={value}" for name, value in REQUIRED_ENV.items()))

    settings = load_settings(env_file=env_file)

    assert settings.jwt_secret.get_secret_value() == "test-jwt-secret"


@pytest.mark.unit
def test_secrets_are_not_exposed_in_repr(required_env: pytest.MonkeyPatch) -> None:
    settings = load_settings(env_file=None)

    rendered = repr(settings)

    assert "secret@localhost" not in rendered
    assert "test-jwt-secret" not in rendered


@pytest.mark.unit
def test_env_var_name_maps_fields_to_variables() -> None:
    assert Settings.env_var_name("db_url") == "DATAPULSE_DB_URL"
    assert Settings.env_var_name("anthropic_api_key") == "ANTHROPIC_API_KEY"


@pytest.mark.unit
def test_get_settings_returns_a_cached_instance(required_env: pytest.MonkeyPatch) -> None:
    from datapulse_core.settings import get_settings

    get_settings.cache_clear()
    try:
        assert get_settings() is get_settings()
    finally:
        get_settings.cache_clear()
