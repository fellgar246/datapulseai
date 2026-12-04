# DataPulse Profiling

Dagster profiles each successful ShopFlow materialization as it completes. It reads
the table schema and computes every metric in one aggregate query through `Warehouse`.
The profiler uses DuckDB SQL and does not write to the warehouse. Dagster records the
profile alongside the run in PostgreSQL before publishing `pipeline_run.completed`
to Redis. A repeated completion for the same run ID keeps the original profile.

| Scope | Metrics |
| --- | --- |
| Table | `row_count`, `freshness_lag_seconds` |
| Every column | `null_pct` (0–100), `distinct_count` (non-null values) |
| Numeric columns | `min`, `max`, `mean`, `p50`, `p95` |

Freshness is the age of the newest value in the first available date or timestamp
column. The profiler checks `updated_at`, `created_at`, `date`, and `_ingested_at`
in that order. The reference time is the end of the tick for sensor-triggered runs
and the completion time for other runs. Dates and timestamps without a zone are
interpreted in UTC.
An empty table has zero rows and zero distinct values. Undefined metrics are stored
as `NULL`. Numeric statistics use finite values and continuous percentiles.

To read a metric, create a `ProfileRepository` with a metadata-store SQLAlchemy
session and call `series(dataset, column, metric, (start, end))`. Use `None` as the
column for table-level metrics. Either time bound may be `None`. The start is
inclusive and the end is exclusive. Points are ordered by measurement time and
carry the value, pipeline run ID, and simulator tick when available.
