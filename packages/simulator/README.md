# datapulse-simulator

Synthetic data for ShopFlow, the fictional e-commerce company that DataPulse AI monitors. The simulator produces the source datasets (`customers`, `products`, `orders` and `payments`) hour by hour and injects faults with a known root cause so the platform can be measured objectively.

## Ticks and the clock

Simulated time advances in **ticks** of one hour. Ticks are numbered from 0, and tick *n* covers the hour that starts at `start + n hours`. `SimulationClock` keeps the seed, the start and the tick to simulate next, and persists them through a `ClockStore`: `DuckDBClockStore` writes the `sim.clock` table of the simulator's private DuckDB file, and `InMemoryClockStore` is for tests. A runner reads `current_tick`, generates and publishes that tick, and only then calls `advance()`, so a failed run simply repeats the tick.

```python
from datapulse_simulator.clock import DuckDBClockStore, SimulationClock

clock = SimulationClock.open(DuckDBClockStore("data/sim.duckdb"), seed=42, start=start)
tick = clock.current_tick
hour = clock.tick_start(tick)
...  # generate and publish the tick
clock.advance()
```

Reopening a saved clock with a different seed or start raises `ConflictError`; `SimulationClock.reset()` starts over at tick 0.

## Determinism

Every generator is a pure function of its arguments: the same `seed` always yields the same rows, regardless of process, platform or hash randomisation. Each generator draws from its own random stream derived from the seed, so adding or resizing one dataset never changes another. Growing a catalog keeps existing rows stable, because row *n* depends only on rows *1..n−1*. Orders and payments use one stream per tick, so any tick can be regenerated on its own, for a retry or a backfill, with identical rows.

`fingerprint()` returns a SHA-256 digest of a list of records, which makes determinism checks a one-line assertion.

## Public API

| Module | What it provides |
|---|---|
| `datapulse_simulator.entities` | `Customer`, `Product`, `Order` and `Payment` source entities, their literal types, and the helpers `column_names()`, `pii_columns()` and `fingerprint()` |
| `datapulse_simulator.clock` | `SimulationClock`, `ClockState`, the `ClockStore` protocol and its DuckDB and in-memory implementations |
| `datapulse_simulator.sinks` | `PostgresSink` (customers and orders in `shopflow_src`), `write_products_csv()` (product snapshots in the landing directory), and the payments API: `create_app()`, `ChaosConfig`, the `PaymentStore` protocol and its Postgres and in-memory implementations |
| `datapulse_simulator.runner` | `Simulator` (the tick loop behind the CLI and the API), `SimulatorSettings`, `TickGenerator`, and the `Publisher` protocol with `SourcePublisher` and `InMemoryPublisher` |
| `datapulse_simulator.cli` | The `datapulse sim` command |
| `datapulse_simulator.faults` | `load_scenario()` and `load_scenarios()` for scenario files, `FaultEngine`, `TickBatch`, the `Mutation` protocol and `DEFAULT_MUTATIONS`, and the fault log (`FaultRecord`, `DuckDBFaultLog`, `InMemoryFaultLog`) |
| `datapulse_simulator.generators` | `generate_customers()`, `generate_products()`, `generate_orders()`, `generate_payments()`, `OrderProfile` and `expected_orders()` |

```python
from datetime import UTC, datetime

from datapulse_simulator.entities import Customer, pii_columns
from datapulse_simulator.generators import generate_customers, generate_products

start = datetime(2026, 1, 1, tzinfo=UTC)
customers = generate_customers(seed=42, count=1_000, start=start)
products = generate_products(seed=42, count=250, start=start)

pii_columns(Customer)  # ("full_name", "email", "phone")
```

## Data shape

- **Customers** are spread across six countries (US, MX, BR, GB, DE, ES) by configurable weights. Names, cities and phone numbers use a matching Faker locale. Emails are built from the name and the customer ID on the reserved `example.com`, `example.net` and `example.org` domains, so they are unique and never deliverable.
- **Products** belong to one of six categories. Each has a category-prefixed SKU (for example `ELE-00042`), and a USD price that is drawn log-uniformly from the category's range and ends in `.99`. About 95 % are active.
- **Orders** arrive at a Poisson-distributed rate of `base_orders_per_hour × hourly[UTC hour] × weekly[weekday]`. The default `OrderProfile` has quiet nights, lunch and evening peaks and busier weekends, about 9,500 orders a week. Each order has one active product, the customer's country, and a channel (`web`, `mobile_app` or `marketplace`, weighted). Its amount is in USD. About 3 % are `cancelled` because their payment failed. Order IDs are `tick × 1,000,000 + n`.
- **Payments** are one per order, for the full amount, with IDs like `pay_3f9c…`. They are processed up to five minutes after the order but always within the same tick. A payment is `failed` exactly when its order is cancelled.
- Catalog timestamps fall within the year before the simulation `start`; order and payment timestamps fall within their tick. All are timezone-aware UTC with whole seconds.

## Publishing

ShopFlow exposes its data through three sources, and the simulator writes each one:

- **Postgres:** `customers` and `orders` live in the `shopflow_src` schema. The `datapulse_simulator` role owns that schema; ingestion pipelines can only read it, and no other role can see it. `PostgresSink.create_tables()` creates the tables on first use (it fails with a `ConfigurationError` if the database was not bootstrapped with `init.sql`). `publish_customers()` and `publish_orders()` upsert by primary key and return how many rows were inserted or changed. Republishing a tick is therefore a no-op, and unchanged rows keep their `updated_at`. Both tables index `updated_at` for incremental extraction and declare no foreign keys, so integrity problems upstream reach the pipelines.
- **Faulty rows:** when a fault reshapes rows, `PostgresSink.publish_rows()` evolves the live table like a careless upstream team would. A column the table lacks is added, with its type inferred from the values, and a column that rows omit or leave empty becomes nullable. A renamed column therefore appears as a new column while the old one turns null for new rows. `write_products_rows()` writes whatever columns the rows carry. The payments API only serves the payment schema.
- **CSV:** `write_products_csv()` writes a full product snapshot to `<landing_dir>/products/<YYYY-MM-DD>.csv`, replacing that day's file atomically. `DATAPULSE_LANDING_DIR` defaults to `./data/landing`.
- **REST:** payments are served by a paginated HTTP API, described below.

```python
from datapulse_core.db.session import create_db_engine
from datapulse_core.settings import get_settings
from datapulse_simulator.sinks import PostgresSink, write_products_csv

settings = get_settings()
sink = PostgresSink(create_db_engine(settings.db_simulator_url))
sink.create_tables()
sink.publish_customers(customers)
write_products_csv(products, settings.landing_dir, start.date())
```

### Payments API

The simulator publishes each tick's payments to a `PaymentStore`, and `create_app()` serves that store over HTTP. `PostgresPaymentStore` keeps payments in the `shopflow_api` schema. Only the simulator role can see that schema, so pipelines have to go through the API, as they would with a real payment provider. `publish()` upserts by `payment_id` and returns how many payments were inserted or changed. The `sim-payments-api` Compose service runs `create_app_from_env()` with uvicorn on http://127.0.0.1:8100 (`DATAPULSE_SIM_API_PORT`) and creates the table on startup.

```http
GET /payments?since=2026-01-05T10:00:00Z&cursor=<next_cursor>&limit=500
```

| Parameter | Meaning |
|---|---|
| `since` | Only payments updated strictly after this time. ISO 8601 with a UTC offset; a naive time is a `400`. |
| `cursor` | The `next_cursor` of the previous page. An invalid cursor is a `400`. |
| `limit` | Page size, from 1 to 1,000 (default 100). Out of range is a `422`. |

```json
{
  "data": [
    {"payment_id": "pay_3f9c…", "order_id": 18000001, "amount": "129.98", "currency": "USD",
     "method": "card", "status": "captured",
     "created_at": "2026-01-05T18:00:41Z", "updated_at": "2026-01-05T18:00:41Z"}
  ],
  "next_cursor": "eyJ1cGRhdGVkX2F0Ijoi…",
  "has_more": true
}
```

Payments are listed in `(updated_at, payment_id)` order, and the cursor points just after the last payment returned (keyset pagination). Pages therefore stay consistent while new ticks are published: nothing is skipped or repeated, and new or updated payments appear on later pages. Amounts are decimal strings, and errors are `application/problem+json`. `GET /health` reports liveness.

Latency and failures are off by default. These variables make `GET /payments` slow or flaky; `/health` is never affected:

| Variable | Effect |
|---|---|
| `DATAPULSE_SIM_API_LATENCY_MS` | Delay added to every request |
| `DATAPULSE_SIM_API_JITTER_MS` | Up to this much extra delay, random per request |
| `DATAPULSE_SIM_API_ERROR_RATE` | Share of requests (0 to 1) that fail |
| `DATAPULSE_SIM_API_ERROR_STATUS` | Status of those failures, 500 to 599 (default 503) |
| `DATAPULSE_SIM_API_SEED` | Seed of the random draws, for reproducible runs |

In tests, build the app in-process with `create_app(InMemoryPaymentStore(payments), chaos=ChaosConfig(error_rate=0.2, seed=1))`.

## Running the simulator

The `datapulse sim` command drives one simulation whose state (clock, activations and fault log) lives in `sim.duckdb`, so successive commands continue where the last one stopped:

```bash
uv run datapulse sim run --scenario late_payments --seed 42 --ticks 48   # start over
uv run datapulse sim tick --count 6                                      # next 6 ticks
uv run datapulse sim activate null_customer_fk --start 50 --end 56
uv run datapulse sim deactivate null_customer_fk                         # from the next tick
uv run datapulse sim list                                                # scenarios and state
```

`run` starts over. It resets the clock with the seed, clears the activations, the fault log of that seed and everything published (the source tables are dropped and recreated, which also undoes schema drift), activates the given scenarios with their file windows, and simulates the ticks. `tick` continues the current simulation, or starts one with `DATAPULSE_SIM_SEED` if there is none. `activate` uses the scenario file's window unless `--start`/`--end` are given, and `deactivate` stops the fault from the next tick (or `--at`). Each tick prints what it published and which scenarios it applied. Expected errors print `error: <message>` and exit with status 1.

Each tick generates that hour's orders and payments, plus the customer and product catalogs at tick 0 and at each simulated midnight. The fault engine mutates the batch and the result is published to the three sources; only then does the clock advance. `Simulator` in `datapulse_simulator.runner` does the same from Python, and the API exposes it under `/api/v1/simulator`.

| Variable | Default | Meaning |
|---|---|---|
| `DATAPULSE_SIM_STATE_PATH` | `./data/sim.duckdb` | Simulator state: clock, activations and fault log |
| `DATAPULSE_SIM_SCENARIOS_DIR` | `./evals/scenarios` | Scenario catalog |
| `DATAPULSE_SIM_SEED` | `42` | Seed of a simulation started by `tick` |
| `DATAPULSE_SIM_START` | `2026-01-05T00:00:00Z` | Start of tick 0 of a new simulation |
| `DATAPULSE_SIM_CUSTOMERS`, `DATAPULSE_SIM_PRODUCTS` | `2000`, `300` | Catalog sizes |

Publishing needs `DATAPULSE_DB_SIMULATOR_URL` and writes products under `DATAPULSE_LANDING_DIR`.

## Faults

Faults are described by scenario files in `evals/scenarios/<id>.yaml` (see the [catalog](../../evals/README.md)). Each one names the source it breaks, when, how, and the root cause the platform should find:

```yaml
id: null_customer_fk
title: Extractor drops customer_id on part of the orders
target: source.orders
start_tick: 24
end_tick: 30              # null keeps it active until deactivated
mutation:
  type: null_out
  column: customer_id
  fraction: 0.3
ground_truth:
  root_node: source.orders
  category: upstream_bug
  affected: [raw.orders, staging.stg_orders, marts.customer_ltv]
expected:
  detection_kinds: [null_rate]
  max_ticks_to_detect: 2
  acceptable_actions: [quarantine, add_rule]
```

`load_scenario()` validates a file against a strict schema: unknown keys are errors, and the scenario `id` must match the file name. Every problem is reported with its field path (for example `mutation.new_name: Field required`), and YAML syntax errors include the line. A data mutation targets one of `source.customers`, `source.products`, `source.orders` or `source.payments`, while `alter_model` targets a `staging` or `marts` model. Node IDs follow the lineage convention `<layer>.<name>[.<column>]`. Ground-truth categories, detection kinds and remediation actions use the platform's own enumerations.

| Mutation | Parameters | Effect on the target dataset |
|---|---|---|
| `rename_column` | `column`, `new_name`, optional `transform` such as `value * 100` | Renames the column on every row and applies the arithmetic to non-null values; whole results become integers |
| `duplicate_batch` | `copies` (default 2) | A retry re-sends the rows of the previous `copies - 1` ticks, with `updated_at` moved forward by the delay so incremental extraction loads them again |
| `delay_source` | `hours` | Rows produced during the window arrive `hours` ticks late with their original `created_at` and a later `updated_at`; every row still arrives exactly once |
| `null_out` | `column`, `fraction` | Sets the column to null on that share of rows, chosen at random |
| `change_unit` | `column`, `factor`, optional `where` filter and `currency` | Multiplies non-null values on matching rows. The currency label stays as received unless `currency` is set. |
| `drop_partition` | `column`, `value` | Drops rows that match the partition value. When orders are dropped, drops their payments from the same batch. |
| `alter_model` | `model`, `patch` file relative to the scenario | Commits a patch to the model on a temporary Git branch in an isolated dbt checkout. |

`FaultEngine` applies the active scenarios to each tick. A runner wraps the generated rows in a `TickBatch`, calls `engine.apply(batch)` and publishes the result. A scenario is active from `start_tick` to `end_tick`, both included. `activate()` uses the file's window unless it is given another one, and `deactivate(id, at_tick=n)` stops it from tick *n* on. When several scenarios are active they are applied in order of start tick, each to the output of the previous one. `DEFAULT_MUTATIONS` contains the data mutations. The simulator adds `alter_model` when it creates the fault engine with a dbt workspace. Each mutation draws from a random stream derived from the run seed, the scenario and the tick, so a re-run tick is mutated identically.

Mutations that re-send or release the rows of earlier ticks (`duplicate_batch` and `delay_source`) regenerate those ticks through the engine's `history`, a function that returns the unmutated batch of any tick. Because the generators are deterministic, this needs no state between ticks. A delay outlasts its window: the engine keeps running the mutation for `hours` ticks after the end, and also after an early `deactivate()`, until everything held back has arrived.

Model faults use `DATAPULSE_SIM_DBT_PROJECT_DIR` as the baseline and keep their Git repositories and SQL snapshots next to the simulator state. The fault log stores the branch, repository path and commit. Deactivating the fault reverts its commit, and subsequent ticks use the baseline model. Dagster uses the snapshot recorded for a run's tick, including queued runs that start after deactivation. A manual run without a tick uses the currently active model revision.

Every application writes one `FaultRecord` to the fault log: the seed, scenario, tick, mutation, target, ground-truth root cause and affected nodes, the number of rows affected, and mutation-specific details. `DuckDBFaultLog` keeps them in the `sim.fault_log` table of `sim.duckdb`, next to the clock, keyed by seed, scenario and tick, so a re-run tick replaces its record. Only the evaluator reads the log; the agents never see it.

```python
from datapulse_simulator.faults import (
    DEFAULT_MUTATIONS,
    DuckDBFaultLog,
    FaultEngine,
    TickBatch,
    load_scenario,
)

engine = FaultEngine(
    seed=42,
    log=DuckDBFaultLog("data/sim.duckdb"),
    mutations=DEFAULT_MUTATIONS,
    history=regenerate_tick,  # returns the unmutated TickBatch of a tick
)
engine.activate(load_scenario("evals/scenarios/null_customer_fk.yaml"))
batch = engine.apply(TickBatch.from_entities(tick, hour, orders=orders, payments=payments))
```

## PII

Columns that hold personal data carry the `PII` field metadata, and `pii_columns()` reads it. Downstream components use those tags to mark catalog columns as PII and to mask their values in agent tool output.
