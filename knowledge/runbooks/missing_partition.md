# Missing Partition Runbook

Category: `missing_partition`

## Symptoms

- `segment_volume` or partition-count anomalies fire when an entire date, region, or country partition is absent from a scheduled ingestion window.
- Row counts for one partition key drop to zero while sibling partitions maintain normal volume.
- Downstream daily or country-level rollups show missing slices for recent dates.

## Diagnosis

1. Inspect `get_anomalies` and `get_profile_history` on the affected `raw.*` dataset to identify which partition or segment dropped to zero.
2. Run `run_sql_readonly` grouping by the partition column (for example, `country` or `_partition_date`) with `COUNT(*)` and `MAX(created_at)` to verify when the partition stopped arriving.
3. Check `get_recent_changes` and pipeline run logs to determine whether the partition was omitted by the upstream extractor/source or filtered out during ingestion.

## Remediation

- Re-run the missing partition extraction or backfill the absent landing files/date slice.
- Rebuild downstream `staging.*` and `marts.*` models once the partition is restored.

## Prevention

- Add completeness checks verifying that all expected active markets and date partitions are present on every scheduled run.
- Alert immediately when an upstream export emits zero files or zero rows for a required partition.
