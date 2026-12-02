# datapulse-simulator

Synthetic data for ShopFlow, the fictional e-commerce company that DataPulse AI monitors. The simulator produces the source datasets (`customers`, `products`, and later `orders` and `payments`) and, in later iterations, injects faults with a known root cause so the platform can be measured objectively.

## Determinism

Every generator is a pure function of its arguments: the same `seed` always yields the same rows, regardless of process, platform or hash randomisation. Each generator draws from its own random stream derived from the seed, so adding or resizing one dataset never changes another. Growing a catalog keeps existing rows stable, because row *n* depends only on rows *1..n−1*.

`fingerprint()` returns a SHA-256 digest of a list of records, which makes determinism checks a one-line assertion.

## Public API

| Module | What it provides |
|---|---|
| `datapulse_simulator.entities` | `Customer` and `Product` source entities, the `Country` and `ProductCategory` literals, and the helpers `column_names()`, `pii_columns()` and `fingerprint()` |
| `datapulse_simulator.generators` | `generate_customers()` and `generate_products()` |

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
- Timestamps are timezone-aware UTC with whole seconds. They fall within the year before the simulation `start`.

## PII

Columns that hold personal data carry the `PII` field metadata, and `pii_columns()` reads it. Downstream components use those tags to mark catalog columns as PII and to mask their values in agent tool output.
