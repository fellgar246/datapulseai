"""Configure segment dimensions and identify their observed values."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast
from urllib.parse import quote

from datapulse_core.errors import ConfigurationError

DEFAULT_SEGMENT_DIMENSIONS = ("country", "channel")


@dataclass(frozen=True, slots=True)
class SegmentVolume:
    segment: str
    row_count: int


def configured_dimensions(settings: Mapping[str, object], dataset: str) -> tuple[str, ...]:
    """Read the optional list of dimensions from a dataset's settings."""
    configured = settings.get("segment_dimensions", list(DEFAULT_SEGMENT_DIMENSIONS))
    if not isinstance(configured, list) or not all(
        isinstance(name, str) and name for name in cast(list[object], configured)
    ):
        raise ConfigurationError(f"{dataset} segment_dimensions must be a list of column names")
    return tuple(cast(list[str], configured))


def segment_key(dimension: str, value: str | None) -> str:
    """Encode a key for one dimension value, with a separate key for SQL NULL."""
    label = "<null>" if value is None else quote(value, safe="")
    return f"{quote(dimension, safe='')}={label}"


def segment_volumes(
    dimensions: Sequence[str], histograms: Sequence[Mapping[str, int] | None]
) -> tuple[SegmentVolume, ...]:
    """Decode histograms whose keys are `n` for NULL and `v` followed by a value."""
    return tuple(
        SegmentVolume(segment_key(dimension, None if key == "n" else key[1:]), count)
        for dimension, histogram in zip(dimensions, histograms, strict=True)
        for key, count in sorted((histogram or {}).items())
    )
