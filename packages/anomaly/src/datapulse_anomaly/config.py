"""Read the dataset's anomaly settings."""

from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
from typing import Self

from datapulse_core.errors import ConfigurationError


@dataclass(frozen=True, slots=True)
class AnomalyConfig:
    warmup_runs: int = 24
    sensitivity: float = 1.0

    @classmethod
    def from_settings(cls, settings: Mapping[str, object], dataset: str) -> Self:
        warmup = settings.get("warmup_runs", 24)
        if not isinstance(warmup, int) or isinstance(warmup, bool) or warmup < 0:
            raise ConfigurationError(f"{dataset} warmup_runs must be a nonnegative integer")
        sensitivity = settings.get("anomaly_sensitivity", 1.0)
        if (
            not isinstance(sensitivity, (int, float))
            or isinstance(sensitivity, bool)
            or not isfinite(sensitivity)
            or sensitivity <= 0
            or not isfinite(4.5 / sensitivity)
        ):
            raise ConfigurationError(f"{dataset} anomaly_sensitivity must be finite and positive")
        return cls(warmup_runs=warmup, sensitivity=sensitivity)
