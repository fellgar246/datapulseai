"""Persist schema observations and read metric history in the metadata store."""

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session, aliased

from datapulse_core.db.tables import Dataset, PipelineRun, Profile
from datapulse_core.interfaces import ColumnSchema
from datapulse_core.schema import schema_hash
from datapulse_profiling.profiler import TableProfile
from datapulse_profiling.schema_diff import SchemaChange, diff_schema

type SeriesWindow = tuple[datetime | None, datetime | None]


@dataclass(frozen=True, slots=True)
class ProfilePoint:
    measured_at: datetime
    tick: int | None
    value: float | None
    pipeline_run_id: UUID


class ProfileRepository:
    """Read and stage profile rows within the caller's metadata transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def has_profile(self, pipeline_run_id: UUID) -> bool:
        statement = select(Profile.id).where(
            Profile.pipeline_run_id == pipeline_run_id,
            Profile.column_name.is_(None),
            Profile.metric == "row_count",
            Profile.segment.is_(None),
        )
        return self._session.scalar(statement.limit(1)) is not None

    def record_schema(self, run: PipelineRun, columns: Sequence[ColumnSchema]) -> None:
        """Record the schema while the caller holds the dataset's completion lock."""
        digest = schema_hash((column.name, column.data_type) for column in columns)
        snapshot = PipelineRun.details["schema_snapshot"]
        baseline = self._session.execute(
            select(PipelineRun.id, PipelineRun.schema_hash, snapshot)
            .where(
                PipelineRun.dataset_id == run.dataset_id,
                PipelineRun.status == "succeeded",
                tuple_(PipelineRun.finished_at, PipelineRun.id) < (run.finished_at, run.id),
                snapshot.is_not(None),
            )
            .order_by(PipelineRun.finished_at.desc(), PipelineRun.id.desc())
            .limit(1)
        ).one_or_none()

        details = dict(run.details)
        changes: list[SchemaChange] = []
        if baseline is not None:
            baseline_id, baseline_hash, baseline_columns = baseline
            details["schema_baseline_run_id"] = str(baseline_id)
            if baseline_hash != digest:
                changes = diff_schema(
                    [ColumnSchema(**column) for column in baseline_columns], columns
                )

        run.schema_hash = digest
        details["schema_snapshot"] = [asdict(column) for column in columns]
        details["schema_diff"] = [asdict(change) for change in changes]
        run.details = details

    def add(self, run: PipelineRun, profile: TableProfile) -> None:
        """Stage one profile for a completed run locked by the caller."""
        if run.finished_at is None:
            raise ValueError("a profile requires a finished run")
        values: list[tuple[str | None, str, float | None, str | None]] = [
            (None, "row_count", profile.row_count, None),
            (None, "freshness_lag_seconds", profile.freshness_lag_seconds, None),
        ]
        values.extend(
            (item.column, item.metric, item.value, None) for item in profile.column_metrics
        )
        values.extend(
            (None, "row_count", item.row_count, item.segment) for item in profile.segment_volumes
        )
        self._session.add_all(
            Profile(
                pipeline_run_id=run.id,
                dataset_id=run.dataset_id,
                measured_at=run.finished_at,
                column_name=column,
                metric=metric,
                value=value,
                segment=segment,
            )
            for column, metric, value, segment in values
        )

    def series(
        self,
        dataset: str,
        column: str | None,
        metric: str,
        window: SeriesWindow,
        *,
        segment: str | None = None,
    ) -> list[ProfilePoint]:
        """Return points in `[start, end)` for a segment or, by default, the full table."""
        start, end = window
        statement = (
            select(Profile.measured_at, PipelineRun.tick, Profile.value, Profile.pipeline_run_id)
            .join(Dataset, Dataset.id == Profile.dataset_id)
            .join(PipelineRun, PipelineRun.id == Profile.pipeline_run_id)
            .where(
                Dataset.node_id == dataset,
                Profile.column_name == column,
                Profile.metric == metric,
                Profile.segment == segment,
            )
            .order_by(Profile.measured_at, Profile.pipeline_run_id)
        )
        if start is not None:
            statement = statement.where(Profile.measured_at >= start)
        if end is not None:
            statement = statement.where(Profile.measured_at < end)
        return [ProfilePoint(*row) for row in self._session.execute(statement)]

    def series_by_ticks(
        self, dataset_id: UUID, column: str | None, metric: str, window_ticks: int
    ) -> list[tuple[int, float | None]]:
        """Read the latest whole-table observation per tick within the dataset's window."""
        anchor = aliased(PipelineRun)
        latest = (
            select(func.max(anchor.tick))
            .where(anchor.dataset_id == dataset_id, anchor.status == "succeeded")
            .scalar_subquery()
        )
        points = self._session.execute(
            select(PipelineRun.tick, Profile.value)
            .join(Profile, Profile.pipeline_run_id == PipelineRun.id)
            .where(
                Profile.dataset_id == dataset_id,
                Profile.column_name == column,
                Profile.metric == metric,
                Profile.segment.is_(None),
                PipelineRun.status == "succeeded",
                PipelineRun.tick > latest - window_ticks,
                PipelineRun.tick <= latest,
            )
            .ext(distinct_on(PipelineRun.tick))
            .order_by(PipelineRun.tick, Profile.measured_at.desc(), Profile.id.desc())
        )
        return [(tick, value) for tick, value in points if tick is not None]
