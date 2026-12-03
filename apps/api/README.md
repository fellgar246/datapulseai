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

## Simulator

| Endpoint | Role | Meaning |
|---|---|---|
| `GET /api/v1/simulator/scenarios` | viewer | Clock and scenario catalog with each scenario's state at the next tick |
| `POST /api/v1/simulator/scenarios/{id}/activate` | engineer | Activate; optional body `{"start_tick": n, "end_tick": n}`, otherwise the file's window |
| `POST /api/v1/simulator/scenarios/{id}/deactivate` | engineer | Deactivate from `at_tick`, by default the next tick |
| `POST /api/v1/simulator/tick` | engineer | Simulate `{"ticks": n}` ticks (1 to 168, default 1) and report what each published |

The catalog never includes a scenario's ground truth or pass criteria. The endpoints drive the same simulation as `datapulse sim` (see the [simulator README](../../packages/simulator/README.md#running-the-simulator)). Roles are declared on each route with `require_role()`, but authentication is not enabled yet, so every request is allowed for now.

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

List endpoints use keyset pagination over the time-ordered primary key:

```python
from datapulse_api.deps import DbSession
from datapulse_api.pagination import Page, PageParams, page_params, paginate


@router.get("/incidents")
def list_incidents(
    session: DbSession, params: PageParams = Depends(page_params)
) -> Page[IncidentOut]:
    page = paginate(session, select(Incident), key=Incident.id, params=params, descending=True)
    ...
```

`limit` defaults to 50 and is capped at 200; `next_cursor` is `null` on the last page. Cursors are opaque and a tampered cursor returns `invalid_input`.
