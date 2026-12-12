"""Runtime configuration loaded from environment variables.

Every setting maps to a `DATAPULSE_<NAME>` environment variable (the Anthropic API
key keeps its standard name, `ANTHROPIC_API_KEY`). Values may also come from a
`.env` file; real environment variables take precedence. Empty values count as
unset, so a blank line in `.env` falls back to the default.

Use `get_settings()` in application code and `load_settings()` when you need a
fresh, uncached instance (for example in tests or CLIs that accept `--env-file`).
"""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AliasChoices,
    Field,
    HttpUrl,
    RedisDsn,
    SecretStr,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from datapulse_core.errors import ConfigurationError
from datapulse_core.models import Severity

__all__ = [
    "EventSettings",
    "IncidentSettings",
    "OpenLineageSettings",
    "Settings",
    "ShopFlowSettings",
    "get_settings",
    "load_event_settings",
    "load_incident_settings",
    "load_openlineage_settings",
    "load_settings",
    "load_shopflow_settings",
]

ENV_PREFIX = "DATAPULSE_"

Environment = Literal["local", "ci", "aws"]
WarehouseKind = Literal["duckdb", "athena"]
LLMProviderName = Literal["anthropic", "openai", "bedrock", "cassette"]
LLMMode = Literal["live", "record", "replay"]
EmbeddingsProviderName = Literal["local", "bedrock", "hash"]

PositiveInt = Annotated[int, Field(gt=0)]
Probability = Annotated[float, Field(ge=0.0, le=1.0)]


def _require_postgres_url(value: SecretStr) -> SecretStr:
    scheme = value.get_secret_value().split("://", 1)[0]
    if scheme != "postgresql" and not scheme.startswith("postgresql+"):
        raise ValueError("must be a postgresql:// or postgresql+<driver>:// URL")
    return value


PostgresUrl = Annotated[SecretStr, AfterValidator(_require_postgres_url)]
_HTTP_URL = TypeAdapter(HttpUrl)


def _require_http_url(value: SecretStr) -> SecretStr:
    _HTTP_URL.validate_python(value.get_secret_value())
    return value


class _DataPulseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
    )

    @classmethod
    def env_var_name(cls, field_name: str) -> str:
        """Return the environment variable that sets `field_name`."""
        alias = cls.model_fields[field_name].validation_alias
        if isinstance(alias, AliasChoices) and isinstance(alias.choices[0], str):
            return alias.choices[0]
        return f"{ENV_PREFIX}{field_name.upper()}"


class IncidentSettings(_DataPulseSettings):
    """Configuration shared by processes that register incident signals."""

    incident_min_severity: Severity = "medium"
    """Lowest severity that opens or attaches to an incident."""

    incident_group_window_ticks: PositiveInt = 3
    """Maximum tick distance between related incident signals."""


class EventSettings(_DataPulseSettings):
    """Configuration for the domain event relay."""

    event_webhook_url: Annotated[SecretStr, AfterValidator(_require_http_url)] | None = None


class OpenLineageSettings(_DataPulseSettings):
    """OpenLineage collector destination and pipeline credentials."""

    openlineage_url: Annotated[SecretStr, AfterValidator(_require_http_url)] | None = None
    openlineage_token: SecretStr | None = None


class ShopFlowSettings(IncidentSettings):
    """Configuration used to ingest data from ShopFlow."""

    db_pipeline_url: PostgresUrl
    """Connection URL of the pipeline role (`datapulse_pipeline`)."""

    landing_dir: Path = Path("./data/landing")
    """Directory where the simulator drops file-based sources, such as the products CSV."""

    payments_api_url: HttpUrl = HttpUrl("http://127.0.0.1:8100")
    """Base URL of the ShopFlow payments API."""

    warehouse_kind: WarehouseKind = "duckdb"
    warehouse_path: Path = Path("./data/warehouse.duckdb")
    """DuckDB database file; used when `warehouse_kind` is `duckdb`."""

    redis_url: RedisDsn = RedisDsn("redis://127.0.0.1:6379/0")
    """Redis instance that backs the task queue."""


class Settings(ShopFlowSettings, EventSettings, OpenLineageSettings):
    """Validated DataPulse configuration. Instances are immutable."""

    env: Environment = "local"
    """Where the platform runs; changes defaults such as log rendering and endpoints."""

    # Metadata store: one connection URL per least-privilege database role.
    db_url: PostgresUrl
    """Connection URL of the API role (`datapulse_api`)."""
    db_agent_url: PostgresUrl
    """Connection URL of the read-only agent role (`datapulse_agent`)."""
    db_executor_url: PostgresUrl
    """Connection URL of the executor role (`datapulse_executor`)."""
    db_simulator_url: SecretStr | None = None
    """Connection URL of the simulator role (`datapulse_simulator`); only the simulator needs it."""

    redis_url: RedisDsn = Field()

    jwt_secret: SecretStr
    """Key used to sign API access tokens."""

    llm_provider: LLMProviderName = "anthropic"
    llm_mode: LLMMode = "replay"
    """`replay` serves recorded responses, `record` calls the API and saves them.

    `live` calls the API without recording.
    """
    llm_model_reasoning: str = "claude-sonnet-5-5"
    """Model for root cause analysis, SQL generation and remediation."""
    llm_model_fast: str = "claude-haiku-5-5"
    """Model for triage and rule suggestions."""
    llm_cassette_dir: Path = Path("tests/cassettes")
    """Directory containing recorded LLM completions."""
    llm_pricing_path: Path | None = None
    """Model pricing TOML. The LLM adapter uses bundled prices when omitted."""
    anthropic_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("ANTHROPIC_API_KEY")
    )
    openai_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("OPENAI_API_KEY")
    )

    # Budgets applied to every agent investigation.
    agent_max_steps: PositiveInt = 20
    agent_max_tokens: PositiveInt = 200_000
    agent_max_cost_usd: Annotated[float, Field(ge=0.0, allow_inf_nan=False)] = 0.50
    agent_min_confidence: Probability = 0.5
    """Hypotheses below this confidence are escalated to a human instead of proposed."""

    embeddings_provider: EmbeddingsProviderName = "local"

    otel_endpoint: HttpUrl | None = None
    """OTLP collector endpoint; tracing export is disabled when unset."""
    langfuse_host: HttpUrl | None = None
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None

    @model_validator(mode="after")
    def _require_api_key_for_live_calls(self) -> Self:
        if self.llm_mode not in ("live", "record"):
            return self
        if self.llm_provider == "anthropic" and self.anthropic_api_key is None:
            raise ValueError(
                f"ANTHROPIC_API_KEY is required when {ENV_PREFIX}LLM_MODE is {self.llm_mode!r}"
            )
        if self.llm_provider == "openai" and self.openai_api_key is None:
            raise ValueError(
                f"OPENAI_API_KEY is required when {ENV_PREFIX}LLM_MODE is {self.llm_mode!r}"
            )
        return self


def load_settings(env_file: str | Path | None = ".env") -> Settings:
    """Load and validate the configuration from the environment and `env_file`.

    Args:
        env_file: Dotenv file to read in addition to the environment, or `None` to
            read only real environment variables. A missing file is ignored.

    Raises:
        ConfigurationError: If a required variable is missing or a value is invalid.
            The message names every offending environment variable and never
            includes the rejected values, which may be secrets.
    """
    return _load_settings(Settings, env_file)


def load_shopflow_settings(env_file: str | Path | None = ".env") -> ShopFlowSettings:
    """Load only the settings needed by the ShopFlow ingestion pipeline."""
    return _load_settings(ShopFlowSettings, env_file)


def load_incident_settings(env_file: str | Path | None = ".env") -> IncidentSettings:
    """Load incident settings independently of application credentials."""
    return _load_settings(IncidentSettings, env_file)


def load_event_settings(env_file: str | Path | None = ".env") -> EventSettings:
    """Load relay settings independently of application credentials."""
    return _load_settings(EventSettings, env_file)


def load_openlineage_settings(env_file: str | Path | None = ".env") -> OpenLineageSettings:
    """Load the emitter configuration without application credentials."""
    return _load_settings(OpenLineageSettings, env_file)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide configuration, loading it on first use."""
    return load_settings()


def _load_settings[T: _DataPulseSettings](settings_type: type[T], env_file: str | Path | None) -> T:
    try:
        return settings_type(_env_file=env_file)  # pyright: ignore[reportCallIssue]
    except ValidationError as exc:
        raise _to_configuration_error(settings_type, exc) from None


def _to_configuration_error(
    settings_type: type[_DataPulseSettings], exc: ValidationError
) -> ConfigurationError:
    missing: list[str] = []
    invalid: list[str] = []
    problems: list[str] = []
    for error in exc.errors(include_input=False, include_url=False):
        loc = error["loc"]
        if not loc:
            problems.append(error["msg"].removeprefix("Value error, "))
            continue
        field = str(loc[0])
        name = settings_type.env_var_name(field) if field in settings_type.model_fields else field
        if error["type"] == "missing":
            missing.append(name)
        else:
            invalid.append(name)
            problems.append(f"{name}: {error['msg'].removeprefix('Value error, ')}")

    parts: list[str] = []
    if missing:
        parts.append("missing required environment variables: " + ", ".join(missing))
    parts.extend(problems)
    return ConfigurationError(
        "Invalid configuration; " + "; ".join(parts),
        context={"missing": missing, "invalid": invalid},
    )
