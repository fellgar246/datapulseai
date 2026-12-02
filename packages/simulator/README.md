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
| `datapulse_simulator.sinks` | `PostgresSink` (customers and orders in `shopflow_src`) and `write_products_csv()` (product snapshots in the landing directory) |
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
- **REST:** payments are served by a paginated API (coming next).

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

## PII

Columns that hold personal data carry the `PII` field metadata, and `pii_columns()` reads it. Downstream components use those tags to mark catalog columns as PII and to mask their values in agent tool output.
