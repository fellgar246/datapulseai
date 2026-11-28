# datapulse-core

Shared foundations for every DataPulse AI package: configuration, structured logging, the domain error hierarchy and time-ordered identifiers.

## Public API

| Module | What it provides |
|---|---|
| `datapulse_core.settings` | `Settings`, `load_settings()` and the cached `get_settings()`, validated with pydantic-settings |
| `datapulse_core.logging` | `configure_logging()`, `get_logger()` and `bind_context()` for JSON logs |
| `datapulse_core.errors` | `DataPulseError` and its subclasses, each with a stable `code` and HTTP `status` |
| `datapulse_core.ids` | `new_id()` (UUID v7) and `id_timestamp()` |

## Configuration

Settings are read from `DATAPULSE_*` environment variables and from `.env`; see [`.env.example`](../../.env.example) for the full list. A missing or invalid value fails fast with a `ConfigurationError` that names every offending variable and never echoes the rejected value. Connection URLs and keys are `SecretStr`, so they stay masked in logs and reprs.

```python
from datapulse_core.settings import get_settings

settings = get_settings()
engine_url = settings.db_url.get_secret_value()
```

## Logging

```python
from datapulse_core.logging import bind_context, configure_logging, get_logger

configure_logging(level="INFO")
log = get_logger(__name__)

with bind_context(trace_id=trace_id, incident_id=incident_id):
    log.info("investigation_started", agent="rca")
```

Each record is one JSON line with `timestamp` (UTC), `level`, `logger`, `event` and the bound fields. Standard-library loggers are rendered the same way. Use the correlation fields `trace_id`, `incident_id`, `pipeline_run_id` and `agent_run_id` whenever they apply.

## Errors

Raise a subclass of `DataPulseError` for every expected failure. The API turns it into an `application/problem+json` response using the class's `code` and `status`.

| Class | `code` | `status` |
|---|---|---|
| `DataPulseError` | `internal_error` | 500 |
| `ConfigurationError` | `configuration_invalid` | 500 |
| `InvalidInputError` | `invalid_input` | 422 |
| `NotFoundError` | `not_found` | 404 |
| `ConflictError` | `conflict` | 409 |
| `PermissionDeniedError` | `permission_denied` | 403 |
| `DependencyUnavailableError` | `dependency_unavailable` | 503 |

Codes are a public contract: add new subclasses for new cases instead of changing existing codes.

## Identifiers

`new_id()` returns a UUID v7. IDs sort by creation time, and within a process they are strictly increasing even when created in the same millisecond, which keeps primary-key indexes compact.
