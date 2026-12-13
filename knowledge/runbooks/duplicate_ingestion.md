# Duplicate Ingestion Runbook

Category: `duplicate_ingestion`

## Symptoms

- `unique` quality checks fail on `raw.*` landing tables or primary-key uniqueness anomalies fire.
- Identical records or replayed batches appear multiple times with the same `(primary_key, updated_at)` in `raw.*`.
- Row volume spikes in `raw.*` without a corresponding upstream business event.

## Diagnosis

1. Inspect `get_check_results` on `raw.*` for failing `unique` checks.
2. Note that `raw.*` tables store append-only CDC versions per key with distinct `updated_at` timestamps; verify true duplicate ingestion with `run_sql_readonly` by checking duplicate `(primary_key, updated_at)` pairs or identical replayed batch rows, not just `COUNT(*) > COUNT(DISTINCT pk)`.
3. Verify whether staging deduplication (`ROW_NUMBER() OVER (PARTITION BY pk ORDER BY updated_at DESC)`) absorbed the duplicates or whether downstream metrics were inflated.
4. Because batch retry duplication occurs in the ingestion/loading layer, the root cause node is `raw.<entity>`.

## Remediation

- Deduplicate the affected `raw.*` partition or batch using deterministic `(primary_key, updated_at)` keys.
- Rebuild downstream `staging.*` and `marts.*` models after cleanup and confirm uniqueness checks pass.

## Prevention

- Make raw loaders idempotent by staging batches and merging or deduplicating on `(primary_key, updated_at, _batch_id)`.
- Track ingestion watermarks atomically with batch commits to avoid overlapping retries.
