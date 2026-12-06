# DataPulse Profiling

Dagster profiles each successful ShopFlow materialization as it completes. It reads
the table schema and computes every metric in one aggregate query through `Warehouse`.
The profiler uses DuckDB SQL and does not write to the warehouse. Dagster records the
profile alongside the run in PostgreSQL before publishing `pipeline_run.completed`
to Redis. A repeated completion for the same run ID keeps the original profile.

| Scope | Metrics |
| --- | --- |
| Table | `row_count`, `freshness_lag_seconds` |
| Segment | `row_count` per observed dimension value |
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

## Segment volume

Set `segment_dimensions` in a dataset's `settings` JSON object to select the
columns used for segment counts. For example, `{"segment_dimensions": ["region"]}`
tracks `region`. The default dimensions are `country` and `channel`. An empty
list disables segment counts. The profiler uses the configured columns that are
present in the table and aggregates each dimension independently in the same
query as the whole-table metrics.

Each observed value gets a `row_count` with a segment key such as `country=MX`.
The profile records SQL nulls under a key such as `country=<null>` and URL-encodes
literal dimension names and values so keys remain distinct. Use
`segment_key(dimension, value)` from `datapulse_profiling.segments` to build a key
and pass it as `segment` to `series(dataset, None, "row_count", window)`.
The returned history includes the runs in which that segment was observed.

## Schema history

Each profiled table's `pipeline_runs.schema_hash` is a SHA-256 of the warehouse
column names and types. Column order and nullability are captured in the schema
snapshot. Raw ingestion still records the source batch's hash in `_schema_hash`.

The run's `details.schema_snapshot` stores the observed columns.
`details.schema_diff` lists additions, removals, type changes and probable renames
since the preceding successful run with a recorded snapshot. Each change includes
the `before` and `after` column definitions where applicable.
`details.schema_baseline_run_id` identifies the run used for comparison.
A probable rename pairs a removed and an added column with the same type and
ordinal position. The first successful run with a materialized table establishes
the baseline.

## Samples for distribution comparisons

`sample_numeric_columns()` reads a bounded sample through `Warehouse` and
returns up to 128 finite values per numeric column. An optional ingestion
window limits the sample to rows whose `_ingested_at` is within the run.
Dagster records these samples with the run for distribution comparisons.
