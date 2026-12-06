"""Detect structural changes from the profiler's recorded schema diff."""

from collections.abc import Mapping
from typing import cast

from datapulse_anomaly.detectors import Detection


def detect_schema_change(details: Mapping[str, object]) -> Detection | None:
    """Return one dataset-level detection for a nonempty pipeline run schema diff."""
    raw_diff = details.get("schema_diff")
    if not isinstance(raw_diff, list) or not raw_diff:
        return None

    changes = cast(list[object], raw_diff)
    count = len(changes)
    return Detection(
        kind="schema_change",
        detector="schema_diff",
        column_name=None,
        score=float(count),
        threshold=1.0,
        reference_window={
            "baseline_run_id": details.get("schema_baseline_run_id"),
            "changes": changes.copy(),
        },
        explanation=f"The schema changed since the previous snapshot ({count} changes total).",
    )
