"""Detections produced from profiled data."""

from dataclasses import dataclass

from datapulse_core.models import AnomalyKind


@dataclass(frozen=True, slots=True)
class Detection:
    kind: AnomalyKind
    detector: str
    column_name: str | None
    score: float
    threshold: float
    reference_window: dict[str, object]
    explanation: str
