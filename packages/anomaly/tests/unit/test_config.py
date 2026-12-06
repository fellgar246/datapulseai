from math import inf, nan

import pytest

from datapulse_anomaly.config import AnomalyConfig
from datapulse_core.errors import ConfigurationError

pytestmark = pytest.mark.unit


def test_anomaly_settings_defaults_and_overrides() -> None:
    assert AnomalyConfig.from_settings({}, "raw.orders") == AnomalyConfig()
    assert AnomalyConfig.from_settings(
        {"warmup_runs": 3, "anomaly_sensitivity": 2, "segment_dimensions": []}, "raw.orders"
    ) == AnomalyConfig(warmup_runs=3, sensitivity=2.0)


@pytest.mark.parametrize("value", [True, -1, "24", 24.0])
def test_rejects_invalid_warmup_counts(value: object) -> None:
    with pytest.raises(ConfigurationError, match=r"raw\.orders warmup_runs"):
        AnomalyConfig.from_settings({"warmup_runs": value}, "raw.orders")


@pytest.mark.parametrize("value", [True, "2", None, 0, -1.0, inf, nan, 5e-324])
def test_rejects_invalid_sensitivity(value: object) -> None:
    with pytest.raises(ConfigurationError, match=r"raw\.orders anomaly_sensitivity"):
        AnomalyConfig.from_settings({"anomaly_sensitivity": value}, "raw.orders")
