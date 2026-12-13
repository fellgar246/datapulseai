# Late Data Runbook

Category: `late_data`

## Symptoms

- `freshness` quality checks fail on `raw.*` landing tables (for example, `raw.payments` or `raw.orders`).
- `MAX(created_at)` or `MAX(updated_at)` lags behind the current pipeline tick while other sources continue advancing normally.
- Downstream joins (such as orders joined to captured payments in `marts.daily_revenue`) temporarily under-report counts or revenue without schema breakage or value corruption.

## Diagnosis

1. Inspect `get_check_results` on the alerting `raw.*` dataset to confirm a `freshness` failure and check the observed lag duration.
2. Call `get_lineage(node_id, direction="both", depth=3)` to verify downstream impact.
3. Run `run_sql_readonly` to check `SELECT max(created_at), max(updated_at), count(*) FROM raw.<entity>` and compare against healthy sibling tables.
4. Confirm there are no `schema_diffs`, no duplicate batch retries, and no NULL spikes; attribute the root cause to the upstream feed `source.<entity>`.

## Remediation

- Verify upstream API, database replication, or landing drop health and resolve the producer or transport delay.
- Once delayed records arrive, trigger an incremental catch-up ingestion and rebuild affected dbt models.

## Prevention

- Monitor source-to-landing latency SLAs with early-warning freshness thresholds.
- Configure idempotent watermark lookback windows so late-arriving records are picked up automatically on subsequent runs.
