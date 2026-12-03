# datapulse-simulator

Synthetic data for ShopFlow, the fictional e-commerce company that DataPulse AI monitors. The simulator produces the source datasets (`customers`, `products`, `orders` and `payments`) hour by hour and, in later iterations, injects faults with a known root cause so the platform can be measured objectively.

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

## PII

Columns that hold personal data carry the `PII` field metadata, and `pii_columns()` reads it. Downstream components use those tags to mark catalog columns as PII and to mask their values in agent tool output.
