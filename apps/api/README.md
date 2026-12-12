# datapulse-api

FastAPI backend of the DataPulse AI console. Versioned endpoints live under `/api/v1`; health probes and metrics are served at the root.

## Running

```bash
make api   # uvicorn with auto-reload on http://127.0.0.1:8000
```

The app is built by `datapulse_api.main:create_app`, a factory that reads its configuration from the environment (see [`.env.example`](../../.env.example)). It needs Postgres and Redis from `docker compose --profile core up -d`. The interactive documentation is at `/docs` and the OpenAPI document at `/openapi.json`.

## Health

| Endpoint | Meaning |
|---|---|
| `GET /healthz` | 200 while the process can serve HTTP; never touches dependencies |
| `GET /readyz` | 200 when Postgres and Redis answer within 2 s, 503 otherwise, with the status of each check |

Failed checks report only the exception type (`"redis": "error: ConnectionError"`); the full error is logged.

## Prometheus

Scrape `GET /metrics` on the internal API address. The endpoint uses the [Prometheus text format 0.0.4](https://prometheus.io/docs/instrumenting/exposition_formats/).

| Metric | Type | Labels | What it measures |
|---|---|---|---|
| `datapulse_pipeline_runs_total` | Counter | `dataset`, `status` | Completed runs, with status `succeeded` or `failed`. |
| `datapulse_checks_total` | Counter | `dataset`, `rule_type`, `status`, `severity` | Recorded check results. |
| `datapulse_anomalies_total` | Counter | `dataset`, `kind` | Recorded anomaly episodes, including resolved episodes. An episode counts once across repeated occurrences. |
| `datapulse_incidents_open` | Gauge | `severity` | Unresolved incidents, with a zero for any severity that has none. |
| `datapulse_guardrail_violations_total` | Counter | `rule` | Rejected agent SQL queries in the process serving the scrape. |

The `dataset` label is the lineage node ID. Persisted counter series appear when their first matching row is committed, and their counts reflect the history retained in PostgreSQL. The guardrail counter starts at zero for each rule when the process starts. A database failure returns an HTTP error for the scrape.

## Simulator

| Endpoint | Role | Meaning |
|---|---|---|
| `GET /api/v1/simulator/scenarios` | viewer | Clock and scenario catalog with each scenario's state at the next tick |
| `POST /api/v1/simulator/scenarios/{id}/activate` | engineer | Activate; optional body `{"start_tick": n, "end_tick": n}`, otherwise the file's window |
| `POST /api/v1/simulator/scenarios/{id}/deactivate` | engineer | Deactivate from `at_tick`, by default the next tick |
| `POST /api/v1/simulator/tick` | engineer | Simulate `{"ticks": n}` ticks (1 to 168, default 1) and report what each published |

The catalog never includes a scenario's ground truth or pass criteria. The endpoints drive the same simulation as `datapulse sim` (see the [simulator README](../../packages/simulator/README.md#running-the-simulator)). Roles are declared on each route with `require_role()`, but authentication is not enabled yet, so every request is allowed for now.

## SQL assistant

| Endpoint | Role | Meaning |
|---|---|---|
| `POST /api/v1/sql-assistant/ask` | engineer | Convert `{"question": "..."}` into a read-only DuckDB query, execute it with PII masking, and return `sql`, `result`, `explanation`, `selected_tables`, and `attempts`. |

Only relevant catalog tables (selected by name and description) are included in the prompt. If SQL guardrails reject a generated query, the assistant retries once with the rejection feedback; if the second attempt is also rejected, it returns `status: "rejected"` with `rejection_reason`.

## Observability reads

These endpoints declare the `viewer` role.

| Endpoint | Response and filters |
|---|---|
| `GET /api/v1/datasets` | Dataset summaries with health, last completed run, and freshness. Filter by `layer`. |
| `GET /api/v1/datasets/{id}` | Dataset summary with columns and the latest profile snapshot. |
| `GET /api/v1/datasets/{id}/profiles` | Individual measurements. Filter by `column`, `metric`, `segment`, `from`, and `to`. |
| `GET /api/v1/checks` | Check results and their rule identifiers. Filter by `dataset`, `status`, and `since`. |
| `GET /api/v1/anomalies` | Anomaly episodes. Filter by `dataset`, `kind`, and `since`. |
| `GET /api/v1/incidents` | Incident summaries. Filter by `status` and `severity`. |
| `GET /api/v1/incidents/{id}` | Incident summary with linked checks and anomalies, the hypothesis, and plan summaries. |
| `GET /api/v1/incidents/{id}/events` | Incident timeline with actor, event type, transition, and payload. |
| `GET /api/v1/incidents/{id}/stream` | Server-Sent Events (`text/event-stream`) stream of live status changes, agent steps, hypotheses, and plan events. |

## Incident SSE stream

`GET /api/v1/incidents/{id}/stream` (minimum role: `viewer`) streams committed events for a single incident as `text/event-stream` (`Cache-Control: no-cache`, `X-Accel-Buffering: no`).

Emitted event types:

- `incident.status_changed`
- `agent.step` (emitted as each step commits while an investigation is still running; exposes only operational metadata and PII-masked tool outputs, excluding prompts, raw tool arguments, and free-form model text)
- `agent.hypothesis` (root, category, confidence, candidate nodes, and evidence kind and verification status)
- `plan.proposed`
- `plan.executed`

Every event includes an opaque SSE `id` backed by the incident's committed publication order and a JSON `data` envelope with `incident_id`, UTC ISO-8601 `ts`, and `payload`:

```text
id: <opaque-event-id>
event: agent.step
data: {"incident_id":"019b10a1-...","ts":"2026-12-11T16:00:00+00:00","payload":{"step_id":"019b10a3-...","agent":"rca","position":1,"step_type":"tool","name":"run_sql_readonly"}}
```

Consume with `curl` or a browser `EventSource`, and resume after a disconnect by passing the last received `id` verbatim in the `Last-Event-ID` header (treat the value as opaque):

```bash
# Start streaming from the beginning of the incident
curl -N http://127.0.0.1:8000/api/v1/incidents/<incident-id>/stream

# Resume after a disconnect without gaps or duplicates
curl -N -H "Last-Event-ID: <last-received-event-id>" \
  http://127.0.0.1:8000/api/v1/incidents/<incident-id>/stream
```

Unknown incident IDs return `404` (`not_found`), and a malformed `Last-Event-ID` returns `422` (`invalid_input`) as `application/problem+json`. Idle connections receive periodic `: keepalive` comments, and subscriptions are released immediately on client disconnect.

Dataset paths and filters accept a UUID or lineage node ID such as `raw.orders`. Incident paths accept a UUID. Send timestamps with a timezone offset. For profiles, `from` includes its boundary and `to` excludes its boundary. Checks and anomalies use an inclusive `since` on the creation time.

Dataset health is `critical` after a failed run or when a linked unresolved incident has high or critical severity. It is `warning` when the latest run's measured freshness lag exceeds the SLA or a linked unresolved incident has low or medium severity. Otherwise health is `healthy` with a completed run and `unknown` before the first one. Column details combine the last observed schema with the catalog's annotations.

## Lineage queries

These endpoints declare the `viewer` role and return the version of the graph they queried.

| Endpoint | Response and filters |
|---|---|
| `GET /api/v1/lineage/graph` | Full graph or the union of a root's ancestors and descendants. Pass `root`, `depth`, and `level=table` (default) or `level=column`. |
| `GET /api/v1/lineage/{node_id}/upstream` | Root and dependencies. Optionally limit traversal with `depth`. |
| `GET /api/v1/lineage/{node_id}/downstream` | Root and consumers. Optionally limit traversal with `depth`. |
| `GET /api/v1/lineage/path` | Shortest directed path of node IDs from `source` to `target`. Returns an empty `path` between existing nodes with no directed connection. |
| `GET /api/v1/lineage/{node_id}/blast-radius` | Downstream nodes, each node's owner and SLA severity, distinct `owners`, and `max_sla_severity`. |

Depth counts dependency hops from the root, starting at `0` for the root itself. Omitting it gives unbounded traversal. Table views include sources and tables. Column graph views also include parent relations for context. With a relation root, `level=column` includes columns of the relations reached by the table traversal. With a column root, it follows column dependencies and includes the parent relations of the selected columns. Upstream, downstream, path, and blast radius follow edges at the starting node's granularity. Graph responses preserve each edge's `origin`, including parallel evidence from different origins. Unknown nodes return `404`.

Blast radius excludes the root. It uses the current owner and `settings.sla_severity` of each matching catalog dataset, falling back to lineage metadata for missing values. Column impact includes metadata from the parent relation. SLA severity ranks from `low` through `medium`, `high`, and `critical`. `max_sla_severity` is `null` when no downstream node has a configured severity.

## OpenLineage events

`POST /api/v1/lineage/events` accepts OpenLineage `START`, `COMPLETE` and `FAIL` run events. Set `DATAPULSE_OPENLINEAGE_TOKEN` on the API and send it in the `Authorization: Bearer` header. The API returns `204` after applying the declared dependencies and `401` for invalid credentials. It returns `503` when the service token is unset. [OpenLineage run cycle](https://openlineage.io/docs/spec/run-cycle/)

Input names use the final component as the `source` node name. Output names must end in `raw.<table>`. For example, `shopflow.shopflow_src.orders` becomes `source.orders` and `warehouse.raw.orders` becomes `raw.orders`. A retry of the same dependency keeps the existing edge.

Configure Dagster with `DATAPULSE_OPENLINEAGE_URL` set to the full POST URL and the same `DATAPULSE_OPENLINEAGE_TOKEN`. Use `http://api:8000/api/v1/lineage/events` within Docker Compose. With the URL unset, Dagster emits the event to structured logs. Failed HTTP deliveries are logged and the materialization proceeds.

## Errors

Every error is returned as `application/problem+json` (RFC 9457) with a stable `code`:

```json
{
  "type": "urn:datapulse:problem:not_found",
  "title": "Not Found",
  "status": 404,
  "detail": "Incident not found",
  "instance": "/api/v1/incidents/0192...",
  "code": "not_found",
  "context": {"incident_id": "0192..."},
  "trace_id": "4bf92f3577b34da6"
}
```

- Raising any `DataPulseError` subclass produces its `code` and `status`.
- Request validation failures return `invalid_input` (422) with an `errors` list; rejected input is never echoed.
- Unknown routes and methods return `not_found` and `method_not_allowed`.
- Unexpected exceptions are logged and returned as `internal_error` (500) without internal details.

## Request IDs

Each request gets the `X-Request-ID` header (taken from the request or generated as a UUID v7). It is bound as `trace_id` to every log line written while serving the request and is echoed in problem responses.

## Pagination

Datasets use ascending UUID order. Checks, anomalies, and incidents use descending UUID order. Profile history and incident events use ascending measurement or event timestamps, with the UUID as a tie-breaker.

The pagination helper supports ordering by the primary key. Select the key as a named column for the cursor.

```python
from datapulse_api.deps import DbSession
from datapulse_api.pagination import Page, PageParams, page_params, paginate


@router.get("/incidents")
def list_incidents(
    session: DbSession, params: PageParams = Depends(page_params)
) -> Page[IncidentOut]:
    key = Incident.id.label("id")
    page = paginate(session, select(key, Incident), key=key, params=params, descending=True)
    ...
```

`limit` defaults to 50 and is capped at 200. Pass `next_cursor` as `cursor` with the same filters for the next page. The last page returns `null`. A malformed cursor returns `invalid_input`.
