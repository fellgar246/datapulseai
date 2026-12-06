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

The detectors return a `Detection` or `None`. Callers control persistence,
dataset warm-up, and grouping across runs.
