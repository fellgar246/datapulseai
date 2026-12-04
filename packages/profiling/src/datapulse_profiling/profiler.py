"""Calculate table and column metrics in one warehouse aggregation."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from datapulse_core.interfaces import ColumnSchema, TableRef, Warehouse
from datapulse_profiling.segments import DEFAULT_SEGMENT_DIMENSIONS, SegmentVolume, segment_volumes

_NUMERIC_TYPES = frozenset(
    {
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
        "UHUGEINT",
        "FLOAT",
        "DOUBLE",
        "BIGNUM",
    }
)
_FRESHNESS_COLUMNS = ("updated_at", "created_at", "date", "_ingested_at")
_TEMPORAL_TYPES = frozenset(
    {"DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "TIMESTAMP_S", "TIMESTAMP_MS", "TIMESTAMP_NS"}
)
_DECIMAL_TYPE = re.compile(r"DECIMAL\(\d+,\s*\d+\)")


@dataclass(frozen=True, slots=True)
class ColumnMetric:
    column: str
    metric: str
    value: float | None


@dataclass(frozen=True, slots=True)
class TableProfile:
    row_count: int
    freshness_lag_seconds: float | None
    column_metrics: tuple[ColumnMetric, ...] = ()
    segment_volumes: tuple[SegmentVolume, ...] = ()


def profile_table(
    warehouse: Warehouse,
    table: TableRef,
    columns: Sequence[ColumnSchema],
    *,
    as_of: datetime,
    segment_dimensions: Sequence[str] = DEFAULT_SEGMENT_DIMENSIONS,
) -> TableProfile:
    """Measure a table as of an aware timestamp using its known catalog schema."""
    if as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")

    temporal_columns = {column.name for column in columns if column.data_type in _TEMPORAL_TYPES}
    freshness_column = next((name for name in _FRESHNESS_COLUMNS if name in temporal_columns), None)
    latest = f"max({_quote(freshness_column)})" if freshness_column is not None else "null"
    expressions = ["count(*)", latest]
    column_names = {column.name for column in columns}
    dimensions = [name for name in dict.fromkeys(segment_dimensions) if name in column_names]
    # A discriminator keeps NULL distinct from values such as the empty string.
    expressions.extend(
        f"histogram(coalesce('v' || cast({_quote(name)} as varchar), 'n'))" for name in dimensions
    )
    metrics: list[tuple[str, str]] = []
    for column in columns:
        identifier = _quote(column.name)
        aggregates = {
            "null_pct": f"100.0 * (count(*) - count({identifier})) / nullif(count(*), 0)",
            "distinct_count": f"count(distinct {identifier})",
        }
        if column.data_type in _NUMERIC_TYPES or _DECIMAL_TYPE.fullmatch(column.data_type):
            # Keep non-finite source values in the counts and out of numeric statistics.
            value = f"try_cast({identifier} as double)"
            finite = f"filter (where isfinite({value}))"
            aggregates.update(
                {
                    "min": f"min({value}) {finite}",
                    "max": f"max({value}) {finite}",
                    "mean": f"avg({value}) {finite}",
                    "p50": f"quantile_cont({value}, 0.50) {finite}",
                    "p95": f"quantile_cont({value}, 0.95) {finite}",
                }
            )
        expressions.extend(aggregates.values())
        metrics.extend((column.name, metric) for metric in aggregates)

    relation = f"{_quote(table.schema)}.{_quote(table.name)}"
    # Include the current catalog in case its name also belongs to a schema.
    [row] = warehouse.query(
        f"""select {", ".join(expressions)}
            from query_table('"' || replace(current_database(), '"', '""') || '".' || $relation)
        """,
        {"relation": relation},
    ).rows
    row_count, latest_at, *values = row
    histogram_count = len(dimensions)
    return TableProfile(
        int(row_count),
        _freshness_lag(as_of, latest_at),
        tuple(
            ColumnMetric(column, metric, float(value) if value is not None else None)
            for (column, metric), value in zip(metrics, values[histogram_count:], strict=True)
        ),
        segment_volumes(dimensions, values[:histogram_count]),
    )


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _freshness_lag(as_of: datetime, latest: date | datetime | None) -> float | None:
    if latest is None:
        return None
    if not isinstance(latest, datetime):
        latest = datetime.combine(latest, time.min)
    if latest.utcoffset() is None:
        latest = latest.replace(tzinfo=UTC)
    return (as_of - latest).total_seconds()
