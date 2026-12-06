# DataPulse Anomaly Detection

`detect_schema_change(run.details)` uses the profiler's `schema_diff` and returns
one dataset-level `schema_change` detection when it contains additions, removals,
type changes, or probable renames. Its score is the number of changes. The
reference includes the baseline run ID and the recorded column changes.

`detect_robust_z(current, history, column=..., metric=...)` compares the current
`ProfilePoint` with the previous points in the same dataset, column, and metric
series from `ProfileRepository`. Pass `null_pct` for the percentage on a 0–100
scale or `distinct_count` for the number of distinct non-null values. The
detector returns `null_rate` or `distinct_count` detections, respectively.

The rolling window defaults to 24 preceding points, ordered by measurement time
and pipeline run ID. The detector ignores undefined and non-finite measurements
and requires at least three usable points within the window. The reference
records the time of the first and last usable points, the sample count, the
observed value, the median, and the median absolute deviation (MAD).

The absolute robust z-score is `0.67448975 × |observed − median| / MAD`. Either
direction triggers a detection at or above the default threshold of `3.0`.
When MAD is zero, any departure from the median triggers a detection with a
score equal to the threshold. Both `window_size` and `threshold` are keyword
arguments.

The detectors return a `Detection` or `None`. The anomaly engine applies dataset
settings, records episodes and stages events through the pipeline.

## Seasonal volume

Call `detect_volume(current, history)` with `ProfilePoint` observations of row
count per tick for the same dataset. The default season is 24 hourly ticks and
the rolling reference window spans up to 14 days. The detector requires three
complete contiguous cycles immediately before the current tick. It uses the
latest available profile per tick and ends the reference at a missing or
invalid count.

The detector fits robust STL to the prior counts after the Anscombe square-root
transform for count data. It estimates the next tick from the median trend over
the last cycle and the median seasonal component from the same phase of up to
seven cycles. It compares the current residual against the median and MAD of
the fitted residuals. The score uses a minimum dispersion of one in transformed
units to account for ordinary Poisson count noise. The default score threshold
is 4.5 in either direction.

Set `period`, `window_size`, and `threshold` to customize the detector. A
`volume` detection includes the expected and observed counts, the reference
window, and the residual statistics.

## Numeric distributions

Pass numeric samples from the same column to `detect_distribution(current,
reference, column=...)`. Use comparable samples from the current measurement
and a prior reference window. Supply `reference_window=(start, end)` to record
the time bounds. Each sample needs at least ten finite observations.

The detector computes the population stability index (PSI) using cutoffs from
the reference quantiles. The bins include values below and above the reference
range, and a half-count per bin keeps shares positive. A detection requires PSI
above the default threshold of 0.25 and a two-sided Kolmogorov–Smirnov test with
p-value at or below 0.05. The p-value is nominal for data with ties. The
detection records PSI as its score, both sample sizes, and the KS result.
[SciPy KS test reference](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.ks_2samp.html)

## Segment volume

Call `detect_segment_volume(current_total, history_totals, segment_points,
segment=...)` with the dataset's total and segment `row_count` series. Use a
key from `segment_key(dimension, value)` such as `country=BR` and pass totals
for completed runs where that dimension was profiled. Segment rows join their
totals by pipeline run ID. A segment absent in a profiled run has zero rows.

The reference uses up to 24 prior runs and requires at least three usable
counts. A segment with a positive reference median gets a `segment_volume`
detection when its count falls at least 50% below that median, even if the
total stays stable. The window size and drop threshold are configurable.

## Run the anomaly engine

Dagster observes successful runs in the transaction that records profiles and
quality checks. Set `warmup_runs` in `datasets.settings` to choose how many
prior successful profiled runs are required for statistical detections. The
default is 24. Schema changes are eligible during warm-up. Each statistical
detector also needs enough observations for its own reference window.

Set `anomaly_sensitivity` to a positive number to divide the statistical score
thresholds by that amount. The default is `1.0`. Larger values make the engine
more sensitive. The segment threshold is capped at a 100% drop. Schema changes
are recorded at high severity. Statistical detections use medium severity.

The engine stores at most 128 finite sampled values per numeric column per run
in the run details. Distribution checks compare those values with samples from
up to 24 prior runs. On incremental raw tables with `_ingested_at`, the engine
samples and counts segments within the run's ingestion window. Other tables
use the materialized table. A segment is compared only across runs that profiled
that dimension with the same scope. Seasonal volume uses the recorded run
row count and simulator tick.

An open episode extends when the same dataset, column, kind and segment recur
in the next recorded run. Its `last_run_id`, `last_seen_tick`, `occurrences` and
latest evidence move forward. A new episode stages `anomaly.detected` after
`pipeline_run.completed` and any `check.failed` events. The relay retries pending
events from PostgreSQL. Consumers can deduplicate delivery by `anomaly_id`.
