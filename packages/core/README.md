# datapulse-core

Shared foundations for every DataPulse AI package: configuration, structured logging, the domain error hierarchy and time-ordered identifiers.

## Public API

| Module | What it provides |
|---|---|
| `datapulse_core.settings` | `Settings`, `load_settings()` and the cached `get_settings()`, validated with pydantic-settings |
| `datapulse_core.logging` | `configure_logging()`, `get_logger()` and `bind_context()` for JSON logs |
| `datapulse_core.errors` | `DataPulseError` and its subclasses, each with a stable `code` and HTTP `status` |
| `datapulse_core.ids` | `new_id()` (UUID v7) and `id_timestamp()` |
| `datapulse_core.models` | Shared literal types (`Severity`, `IncidentStatus`, `RuleType`, …) and `DomainEvent` |
| `datapulse_core.interfaces` | Protocols for `Warehouse`, `Source`, `LLMProvider`, `EmbeddingProvider`, `Notifier` and `TaskQueue`, plus their value types |
| `datapulse_core.warehouse.duckdb` | `DuckDBWarehouse`, the local `Warehouse` adapter |
| `datapulse_core.testing` | `InMemoryNotifier` and `InlineTaskQueue` test doubles |
| `datapulse_core.db.tables` | SQLAlchemy models of the metadata store |
| `datapulse_core.db.session` | `create_db_engine()`, `create_session_factory()` and `session_scope()` |
| `datapulse_core.incidents.service` | `IncidentService` for signal grouping, state changes and the incident timeline |
| `datapulse_core.events` | Domain event constructors, the event bus, and the durable notification relay |
| `datapulse_core.metrics` | `render_metrics(session)` aggregates metadata and returns the Prometheus scrape body |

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
| `InvalidTransitionError` | `invalid_transition` | 409 |
| `PermissionDeniedError` | `permission_denied` | 403 |
| `DependencyUnavailableError` | `dependency_unavailable` | 503 |
| `WarehouseError` | `warehouse_error` | 502 |
| `QueryTimeoutError` | `query_timeout` | 504 |

Codes are a public contract: add new subclasses for new cases instead of changing existing codes.

## Identifiers

`new_id()` returns a UUID v7. IDs sort by creation time, and within a process they are strictly increasing even when created in the same millisecond, which keeps primary-key indexes compact.

## Metadata store

The metadata store is Postgres 16 with pgvector. Alembic owns the schema and a test checks it against `datapulse_core.db.tables`. [Migrations](../../migrations)

- Every table has a UUID v7 `id` and UTC `created_at` / `updated_at` columns.
- Enumerated columns are `text` with CHECK constraints generated from `datapulse_core.models`, so adding a value is a constraint change rather than an `ALTER TYPE`.
- Constraint and index names are deterministic (`pk_`, `uq_`, `ck_`, `fk_`, `ix_` prefixes).
- `doc_chunks` stores a 384-dimension `embedding` with an HNSW cosine index and a generated `search_vector` for full-text search.

Each component connects with its own role and only gets the privileges it needs:

| Role | Access |
|---|---|
| `datapulse_api` | Read and write application metadata, append and read audit entries, and read the lineage graph version |
| `datapulse_agent` | Read-only access to the catalog, lineage, runs, profiles, quality, anomalies, incidents and knowledge base; no access to users, the audit log, approvals or plans. Sessions are read-only. |
| `datapulse_executor` | Update remediation plans, read approvals, rules and datasets, append to the audit log |
| `datapulse_pipeline` | Write runs, profiles, check results, anomalies and lineage. Register datasets and rules. Open incidents, update their severity, link check results and append timeline entries. Stage and acknowledge domain events. Read the catalog and ShopFlow source schema `shopflow_src`. |
| `datapulse_simulator` | Owns `shopflow_src`, the ShopFlow source tables, and `shopflow_api`, the store behind the payments API (no other role can see it); no access to the metadata |

The agent and pipeline can also read the lineage graph version. PostgreSQL advances
it when a transaction changes a lineage node or edge. [Lineage repository and cache](../lineage/README.md)

```python
from datapulse_core.db.session import create_db_engine, create_session_factory, session_scope
from datapulse_core.db.tables import Incident
from datapulse_core.settings import get_settings

factory = create_session_factory(create_db_engine(get_settings().db_url))
with session_scope(factory) as session:
    open_incidents = session.query(Incident).filter_by(status="open").all()
```

## Incidents

Dagster calls `IncidentService.record_run_signals(session, run)` before the
transaction that saves the run and its signals commits. Open anomalies and
failed checks qualify at or above `DATAPULSE_INCIDENT_MIN_SEVERITY`, which
defaults to `medium`. The service looks for a related active incident, then an
active incident for the same dataset. It opens an incident when neither match
exists. Attachments record any increase in severity. Retries keep existing links.

Cross-dataset grouping follows relation lineage. A recent signal on an upstream
dataset can link a downstream signal to its incident. A newly signaled ancestor
can also join an active downstream incident and promote its candidate root
before an investigation records a hypothesis. The attachment records the old and
new roots in the timeline. `DATAPULSE_INCIDENT_GROUP_WINDOW_TICKS` sets the maximum
distance between the two signals and defaults to `3`. Untagged materializations
use their shared orchestration run ID as the window. A resolved incident stays
in the timeline, and a subsequent qualifying signal can open another incident.

`IncidentService.transition()` validates the requested state and actor type
against the current state under a row lock. Pass the caller's actor identifier
and any transition details, such as a dismissal reason, in the payload.
Openings, attachments and transitions append timestamped `incident_events`
in the same transaction as their changes.

## Domain event delivery

Use the constructors in `datapulse_core.events` to build pipeline, check,
anomaly, incident and remediation plan events with their required payloads.
`stage_event(session, event)` writes the event to `domain_events` within the
producer's transaction. Reusing the event ID or supplying a stable `dedupe_key`
preserves the original envelope on retry. Dagster stages completion, check and
anomaly events as it records a run. The incident service stages openings and
status changes alongside the timeline entries.

Dagster's dedicated domain event sensor dispatches committed events through an
`EventBus`. `LogNotifier` writes a structured record. Set
`DATAPULSE_EVENT_WEBHOOK_URL` to also send a JSON POST containing `name`,
`payload`, `event_id` and `occurred_at`. The webhook uses `event_id` as its
`Idempotency-Key` and retries a failed request three times with delays of
0.25, 0.5 and 1 second. The relay records exhausted deliveries in the log and
continues with the other notifiers and pending events. Consumers can deduplicate
events after a relay restart by their event ID.

## Interfaces and adapters

Domain code talks to the outside world only through the protocols in `datapulse_core.interfaces`. Adapters implement them and are wired in by the applications, so changing a provider means adding an adapter.

| Interface | Local adapter | Test double |
|---|---|---|
| `Warehouse` | `DuckDBWarehouse` | `DuckDBWarehouse()` in memory |
| `Notifier` | `LogNotifier`, `WebhookNotifier`, `SseNotifier` | `InMemoryNotifier` |
| `TaskQueue` | — | `InlineTaskQueue` |

`DuckDBWarehouse` adds the safety rails the rest of the platform relies on:

- `query(..., limit=n)` pushes the limit into the query and reports `truncated` when more rows existed.
- `query(..., timeout_s=s)` interrupts the query after `s` seconds and raises `QueryTimeoutError`; the connection stays usable.
- `clone_partition(table, PartitionSpec({...}), "sandbox")` copies matching rows into an independent table and refuses to write into `raw`, `staging`, `marts` or `sim`.
- `read_only=True` opens the database file without write access. Agent readers use `DuckDBWarehouse.for_agent(path)`, which also disables external access and automatic extension loading and locks the connection configuration.
- Schema, table and column names are validated as plain identifiers before they reach SQL; values are always bound as parameters.

```python
from datapulse_core.interfaces import PartitionSpec, TableRef
from datapulse_core.warehouse.duckdb import DuckDBWarehouse

with DuckDBWarehouse("data/warehouse.duckdb", read_only=True) as warehouse:
    result = warehouse.query("select * from marts.daily_revenue", limit=100, timeout_s=10)
```

The import rules are enforced by [import-linter](https://import-linter.readthedocs.io/) (`make lint`): domain packages cannot import `datapulse_core.warehouse` or `datapulse_core.testing`, analysis and agent packages cannot import `duckdb`, and no library imports the applications.
