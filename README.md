# DataPulse AI

DataPulse AI closes the full loop of a data incident: **detect → investigate → propose → approve → execute → verify → learn**.

- **Detects** freshness, volume, schema, distribution and business-rule failures on every pipeline run.
- **Groups** alerts into incidents using lineage, so twelve downstream alerts become one incident with one cause.
- **Investigates** with a root cause analysis (RCA) agent that queries the warehouse read-only, walks the lineage graph, reviews recent changes and searches runbooks and postmortems.
- **Proposes** a typed fix (SQL patch, backfill, config change, new rule) with a dry-run and a rollback plan. **It never executes anything without human approval.**
- **Learns**: every resolved incident produces a postmortem that is indexed and improves future investigations.

A built-in **pipeline simulator** injects failures with a known ground truth, which makes the agents measurable: root cause accuracy, time to detection and cost per investigation are reported by an evaluation harness instead of judged by eye.

> **Status:** full end-to-end platform implemented (Phases 0–8): ShopFlow simulator & Dagster/dbt pipelines, profiling/quality/anomaly detection, OpenLineage + dbt lineage, LangGraph RCA & SQL agents, hybrid pgvector+FTS RAG with runbooks & postmortems, JWT RBAC + human-in-the-loop approvals + sandboxed executor with exact rollback + append-only audit log, Next.js 15 console (`apps/web`), and OpenTelemetry / Prometheus / Grafana / Langfuse observability.

## Architecture

The platform is split into five planes. The **data plane** produces and transforms data; the **control plane** measures and validates it; the **intelligence plane** investigates and proposes fixes; the **human plane** approves and executes them; **observability** spans all of them.

```mermaid
flowchart LR
  subgraph DP["Data plane"]
    SIM["Pipeline simulator<br/>+ fault injector"] --> SRC["Sources<br/>Postgres · CSV · REST"]
    SRC --> ING["Ingestion<br/>Dagster assets"]
    ING --> WH[("DuckDB warehouse<br/>raw → staging → marts")]
    DBT["dbt models"] --> WH
  end

  subgraph CP["Control plane"]
    PROF["Profiler"]
    QE["Quality rules engine"]
    AD["Anomaly detector"]
    LIN["Lineage service"]
    META[("Metadata store<br/>Postgres + pgvector")]
  end

  subgraph IP["Intelligence plane"]
    INC["Incident manager"]
    ORCH["Agent orchestrator<br/>LangGraph"]
    RCA["RCA agent"]
    SQLA["SQL agent"]
    REM["Remediation agent"]
    RAG["Knowledge service"]
    LLM["Claude API"]
  end

  subgraph HP["Human plane"]
    API["FastAPI"]
    WEB["Next.js console"]
    EXE["Executor<br/>sandbox + rollback"]
  end

  WH --> PROF
  WH --> QE
  PROF --> AD
  QE --> INC
  AD --> INC
  ING -.->|OpenLineage| LIN
  DBT -.->|manifest.json| LIN
  LIN --> META
  PROF --> META
  INC --> ORCH
  ORCH --> RCA
  ORCH --> SQLA
  ORCH --> REM
  ORCH --- LLM
  RCA --> RAG
  RCA -->|read-only SQL| WH
  RCA --> LIN
  REM --> API
  API --- WEB
  API -->|approved plan| EXE
  EXE --> WH

  OBS["Observability<br/>OTel · Prometheus · Grafana · Langfuse"]
  API -.-> OBS
  ORCH -.-> OBS
  ING -.-> OBS
```

**Key principle:** agents never hold write credentials. Only the executor, a separate service, writes to data, and only plans a human has approved.

## Tech stack

| Layer | Choice |
|---|---|
| Language and tooling | Python 3.12, uv workspace, ruff, pyright |
| API | FastAPI, Pydantic v2, SQLAlchemy 2, Alembic |
| Demo warehouse | DuckDB, behind a `Warehouse` interface |
| Metadata and vectors | Postgres 16 + pgvector |
| Orchestration and transformation | Dagster, dbt-core + dbt-duckdb |
| Lineage | OpenLineage, dbt manifest, sqlglot |
| Agents | LangGraph + Anthropic SDK (Claude) |
| Workers | Redis Streams consumer groups |
| Observability | OpenTelemetry, Prometheus, Grafana, Langfuse |
| Console | Next.js, TypeScript, shadcn/ui, React Flow |
| Infrastructure | Docker Compose, GitHub Actions |

The reasoning behind each major choice is recorded in the [architecture decision records](docs/adr/README.md).

## Repository layout

```
data-pulse-ai/
├── apps/
│   ├── api/          # FastAPI backend
│   ├── worker/       # Background workers: investigations, executions
│   └── web/          # Next.js console
├── packages/         # uv workspace libraries
│   ├── core/         # Domain models, configuration, database, interfaces
│   ├── simulator/    # ShopFlow data generator and fault injector
│   ├── ingestion/    # Connectors, data contracts, idempotent loading
│   ├── profiling/    # Table and column metric profiler
│   ├── quality/      # Rules engine compiled to SQL
│   ├── anomaly/      # Detectors and incident grouping
│   ├── lineage/      # Lineage graph construction and queries
│   ├── agents/       # LangGraph agents and their read-only tools
│   ├── rag/          # Knowledge indexing, hybrid search, citations
│   └── executor/     # Sandbox, verification, rollback
├── evals/scenarios/ # Fault scenarios with their ground truth
├── infra/docker/    # Container configuration (Postgres bootstrap, Python image)
├── migrations/      # Alembic migrations of the metadata store
├── .github/workflows/ # Continuous integration
├── docs/
│   ├── adr/          # Architecture decision records
│   └── ui-guidelines.md
├── tests/            # Cross-package, integration and end-to-end tests
├── docker-compose.yml # Local services
├── Makefile          # Developer commands (`make help`)
├── pyproject.toml    # uv workspace root
└── README.md
```

## Getting started

### Run the demo

With Docker running, execute:

```bash
make demo
```

`make demo` runs `scripts/demo.sh`, which:

1. creates `.env` from `.env.example` if it does not exist;
2. builds and starts the `full` profile (set `PROFILE=core` to skip OpenTelemetry, Prometheus, Grafana and Langfuse);
3. applies the migrations with the one-shot `migrate` service;
4. waits for the API's `/readyz`, then seeds the five demo users inside the API container;
5. signs in as `engineer@datapulse.local`, activates the `schema_drift_amount` scenario (set `DEMO_SCENARIO` to pick another) and advances the simulator six ticks, so the first incident shows up;
6. prints the API, Dagster, Grafana and Langfuse URLs.

The stack runs in the `datapulse` Compose project; set `COMPOSE_PROJECT_NAME` to use another one, and the `DATAPULSE_*_PORT` variables if a port is taken. The web console is not part of Compose: start it with `pnpm install && pnpm dev` in `apps/web` and open http://127.0.0.1:3001. To stop the demo, run `docker compose --profile full down`.

### Install the development workspace

Requirements: [uv](https://docs.astral.sh/uv/) and Python 3.12 (uv can install it with `uv python install 3.12`).

```bash
make install
```

This runs `uv sync`, which creates `.venv/` and installs every workspace package in editable mode together with the development tools. Then install the git hooks:

```bash
make hooks
```

### Local services

The Docker Compose `core` profile includes Postgres, Redis, the simulated payments API, the DataPulse API and Dagster. To run the API and Dagster from your development checkout, start just the backing services:

```bash
cp .env.example .env
docker compose --profile core up -d --wait postgres redis sim-payments-api
```

On the first start, `infra/docker/postgres/init.sql` enables pgvector and creates one login role per component, each with the least privileges it needs:

| Role | Used by |
|---|---|
| `datapulse_api` | API backend |
| `datapulse_agent` | AI agents (read-only sessions with a statement timeout) |
| `datapulse_executor` | Executor that applies approved remediation plans |
| `datapulse_pipeline` | Ingestion and transformation pipelines (read-only on the ShopFlow source) |
| `datapulse_simulator` | Pipeline simulator; owns the `shopflow_src` schema that plays the ShopFlow source database and the `shopflow_api` schema behind the payments API |

`init.sql` only runs when the data volume is empty. After pulling a change to it, recreate the local database with `docker compose --profile core down -v` and start the stack again.

Then create the metadata schema:

```bash
make migrate
```

Migrations run as the database owner through `DATAPULSE_DB_MIGRATION_URL` and grant each role its table privileges; the application itself never connects as the owner. After changing the models in `packages/core/src/datapulse_core/db/tables.py`, generate a migration with `make migration m="describe the change"` and review it before committing.

### API

```bash
make api
```

The API runs on http://127.0.0.1:8000 with interactive docs at `/docs`; `GET /readyz` reports whether Postgres and Redis are reachable. See the [API README](apps/api/README.md) for errors, request IDs and pagination.

The simulated payments API (`sim-payments-api`) listens on http://127.0.0.1:8100; see the [simulator README](packages/simulator/README.md#publishing) for its endpoint and how to make it slow or flaky.

Compose publishes services on `127.0.0.1`. If a port is in use, set `DATAPULSE_POSTGRES_PORT`, `DATAPULSE_REDIS_PORT`, `DATAPULSE_SIM_API_PORT`, `DATAPULSE_API_PORT` or `DATAPULSE_DAGSTER_PORT` in `.env` (and, for the `full` profile, `DATAPULSE_PROMETHEUS_PORT`, `DATAPULSE_GRAFANA_PORT`, `DATAPULSE_LANGFUSE_PORT`, `DATAPULSE_OTEL_GRPC_PORT`, `DATAPULSE_OTEL_HTTP_PORT` or `DATAPULSE_OTEL_METRICS_PORT`). Update any host-side connection URLs to match. Roles and passwords are created only when the data volume is empty; after changing them, reset the volume with `docker compose --profile core down -v`.

### ShopFlow ingestion and transformations with Dagster

With the local services running, start the Dagster UI and daemon, then publish a tick from another terminal:

```bash
make dagster
```

```bash
uv run --frozen datapulse sim tick
```

Open [the Dagster UI](http://127.0.0.1:3000) to inspect the `raw`, `staging` and `marts` assets. The sensor reads the simulator clock and queues one `shopflow` run per published tick. Each run ingests the raw tables, then runs `dbt build` against the same DuckDB file. `shopflow_raw` is also available for manual ingestion. Runs share a queue with a one-run limit. Dagster stores the queue, sensor cursor and run history under `data/dagster`.

Run `make migrate` before starting Dagster. ShopFlow registers the assets in the metadata catalog and writes each materialization's tick, outcome, duration, row count and schema hash to `pipeline_runs`. Completion events are sent through `TaskQueue` to the Redis stream `datapulse:tasks` using `DATAPULSE_REDIS_URL`. Postgres retains pending events for retry when Redis becomes available.

The raw assets validate [the ShopFlow source contracts](knowledge/contracts). Set `contract_policy` in a raw dataset's `datasets.settings` JSON to `warn` (the default) or `quarantine`. Both record a failed contract check tied to the run. `warn` passes rows to the raw writer as received. `quarantine` stores rejected rows and their errors in `raw.<dataset>_quarantine` and loads the remaining rows into `raw.<dataset>`.

Set `DATAPULSE_PAYMENTS_API_URL` in `.env` if the payments API uses a different address. Dagster shares `DATAPULSE_SIM_STATE_PATH`, `DATAPULSE_LANDING_DIR` and `DATAPULSE_WAREHOUSE_PATH` with the local platform. Each run reads from the current raw watermarks and consumes the changes available when its assets execute. The run's `tick` tag identifies the event that queued it. Each asset reports `rows_written` and the `schema_hash` of the last batch it wrote. The hash is empty if there are zero new rows.

Tick numbers identify runs within a single simulation. When starting a fresh simulation with `datapulse sim run`, use a fresh Dagster instance, raw warehouse and landing directory to restart ingestion at tick 0.

With the four raw tables populated and the Dagster queue idle, run dbt directly from the repository root:

```bash
uv run --frozen dbt build --project-dir pipelines/dbt_shopflow --profiles-dir pipelines/dbt_shopflow
```

The dbt profile defaults to the repository's `data/warehouse.duckdb`. Set `DATAPULSE_WAREHOUSE_PATH` to an absolute path when using a different warehouse with the standalone CLI. The staging views keep the latest row by source timestamp and use ingestion time to break ties. The marts report amounts in the original currency and leave totals null when a qualifying order amount is missing. `daily_revenue` uses captured payments to qualify placed orders and attributes them to the UTC date of the order.

## Development

| Command | What it does |
|---|---|
| `make lint` | Lint with ruff, check formatting and check the architecture import rules |
| `make fmt` | Format the code and apply safe lint fixes |
| `make typecheck` | Type-check with pyright (`strict` in `packages/` and `apps/`) |
| `make test` | Run the test suite, excluding tests that call a real LLM |
| `make test-critical` | Run the critical tests used by push and pull request CI |
| `make test-llm` | Run only the tests marked `llm` (needs an API key) |
| `make cov` | Run the tests with a coverage report; fails below 80% |
| `make migrate` | Apply database migrations |
| `make migration m="..."` | Generate a migration from model changes |
| `make api` | Run the API with auto-reload |
| `make check` | Run lint, typecheck and tests |
| `make pre-commit` | Run every pre-commit hook on all files |

Tests are tagged with the `unit`, `integration`, `e2e` and `llm` markers, for example `uv run pytest -m unit`. Integration tests start their own disposable Postgres with [testcontainers](https://testcontainers.com/) and are skipped when Docker is not available. The pre-commit hooks run ruff, gitleaks secret scanning and YAML, TOML and JSON validation.

## Continuous integration

[`CI`](.github/workflows/ci.yml) runs on every push and pull request.

| Job | What it checks |
|---|---|
| Lint and type-check | `make lint` (ruff, formatting, import rules), `make typecheck` and the pre-commit hooks |
| Secret scan | gitleaks over the full git history |
| Tests (ubuntu-latest) | `make test-critical` with PostgreSQL and pgvector. Covers migrations, database roles, SQL guardrails, API reads, incidents, agent tools and the ShopFlow pipeline. |

[`Full test suite`](.github/workflows/full-tests.yml) runs on every push to `main`, including merged pull requests, and on demand from GitHub Actions. Choose **Full test suite** and **Run workflow** to start it manually. The Ubuntu job runs `make cov` with the PostgreSQL integration tests, requires 80% coverage and uploads `coverage.xml`. The macOS job runs `make test` without a coverage minimum, because tests that require PostgreSQL skip on that runner. If GitHub has no macOS runner free, [`retry-full-tests.yml`](.github/workflows/retry-full-tests.yml) re-runs that job up to twice; it never retries failed tests. Third-party actions are pinned to commit SHAs.

To run the integration tests against an existing database instead of a throwaway container, bootstrap it with `infra/docker/postgres/init.sql` and set `DATAPULSE_TEST_POSTGRES_URL` to its owner URL.

## Evaluation results

Measured against the ShopFlow fault simulator and golden benchmarks (isolated per-scenario replays, zero ground-truth leakage):

| Benchmark | Model / Mode | Metric | Result | Target |
|---|---|---|---|---|
| SQL Assistant (50 golden questions) | `gpt-5.4-mini` (live) | Execution accuracy | **94.0%** | ≥ 80% |
| RAG Knowledge Retrieval (30 golden questions) | Hybrid RRF (FTS + pgvector) | Recall@5 | **100.0%** | ≥ 85% |
| RCA Agent (21 isolated replays: 7 scenarios × 3 seeds) | `gpt-5.4-mini` (live) | Faithfulness · p95 latency · mean cost | **83.8% · 6.7 s · \$0.014** | p95 < 120 s · ≤ \$0.50 |
| End-to-end security (`tests/security/`) | Real DB roles (`datapulse_agent`, `datapulse_executor`) | Prompt injection, RO creds, quorum gate | **100% pass** | Zero unapproved writes |

## What to look at by role

- **Data / Analytics Engineer:** [pipelines/dbt_shopflow](pipelines/dbt_shopflow), [packages/quality](packages/quality), [packages/profiling](packages/profiling), [packages/lineage](packages/lineage), and the `/lineage` & `/rules` console screens.
- **ML / AI Engineer:** [packages/agents/src/datapulse_agents/rca](packages/agents/src/datapulse_agents/rca) (LangGraph RCA + evidence verification), [packages/agents/src/datapulse_agents/remediation](packages/agents/src/datapulse_agents/remediation) (deterministic risk/quorum policy), [packages/rag](packages/rag) (single-SQL hybrid RRF search), and [evals/](evals/).
- **Platform / SRE / Security Engineer:** [packages/executor](packages/executor) (sandbox dry-run + exact rollback under least-privilege `datapulse_executor`), [migrations/versions/0010_audit_log_append_only_trigger.py](migrations/versions/0010_audit_log_append_only_trigger.py), [tests/security/](tests/security/), [packages/core/src/datapulse_core/tracing.py](packages/core/src/datapulse_core/tracing.py), and [infra/grafana/dashboards/](infra/grafana/dashboards/).
- **Frontend / Product Engineer:** [docs/ui-guidelines.md](docs/ui-guidelines.md), [apps/web/src/components/datapulse](apps/web/src/components/datapulse), [apps/web/scripts/gen-api.mjs](apps/web/scripts/gen-api.mjs), and [apps/web/scripts/lint-tokens.mjs](apps/web/scripts/lint-tokens.mjs) (`UI-IMP-01` token linter + `axe-core` WCAG tests).

## Documentation

- [Architecture decision records](docs/adr/README.md)
- [UI guidelines](docs/ui-guidelines.md)

## License

[MIT](LICENSE)
