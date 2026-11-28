# datapulse-core

Shared foundations for every DataPulse AI package: configuration, structured logging, the domain error hierarchy and time-ordered identifiers.

## Public API

| Module | What it provides |
|---|---|
| `datapulse_core.settings` | `Settings`, `load_settings()` and the cached `get_settings()`, validated with pydantic-settings |
| `datapulse_core.logging` | `configure_logging()`, `get_logger()` and `bind_context()` for JSON logs |
| `datapulse_core.errors` | `DataPulseError` and its subclasses, each with a stable `code` and HTTP `status` |
| `datapulse_core.ids` | `new_id()` (UUID v7) and `id_timestamp()` |
| `datapulse_core.models` | Shared literal types (`Severity`, `IncidentStatus`, `RuleType`, …) |
| `datapulse_core.db.tables` | SQLAlchemy models of the metadata store |
| `datapulse_core.db.session` | `create_db_engine()`, `create_session_factory()` and `session_scope()` |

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

## Metadata store

The metadata store is Postgres 16 with pgvector. `datapulse_core.db.tables` defines its 20 tables; the schema itself is owned by the Alembic migrations in [`migrations/`](../../migrations), and a test checks that both stay in sync.

- Every table has a UUID v7 `id` and UTC `created_at` / `updated_at` columns.
- Enumerated columns are `text` with CHECK constraints generated from `datapulse_core.models`, so adding a value is a constraint change rather than an `ALTER TYPE`.
- Constraint and index names are deterministic (`pk_`, `uq_`, `ck_`, `fk_`, `ix_` prefixes).
- `doc_chunks` stores a 384-dimension `embedding` with an HNSW cosine index and a generated `search_vector` for full-text search.

Each component connects with its own role and only gets the privileges it needs:

| Role | Access |
|---|---|
| `datapulse_api` | Read and write all metadata; `audit_log` is insert-only |
| `datapulse_agent` | Read-only access to the catalog, lineage, runs, profiles, quality, anomalies, incidents and knowledge base; no access to users, the audit log, approvals or plans. Sessions are read-only. |
| `datapulse_executor` | Update remediation plans, read approvals, rules and datasets, append to the audit log |
| `datapulse_pipeline` | Write pipeline runs, profiles, check results and lineage; read datasets, columns and rules |

```python
from datapulse_core.db.session import create_db_engine, create_session_factory, session_scope
from datapulse_core.db.tables import Incident
from datapulse_core.settings import get_settings

factory = create_session_factory(create_db_engine(get_settings().db_url))
with session_scope(factory) as session:
    open_incidents = session.query(Incident).filter_by(status="open").all()
```
