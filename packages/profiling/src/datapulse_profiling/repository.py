"""Persist and read table and column metric history in the metadata store."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import Dataset, PipelineRun, Profile
from datapulse_profiling.profiler import TableProfile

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

    def add(self, run: PipelineRun, profile: TableProfile) -> None:
        """Stage one profile for a completed run locked by the caller."""
        if run.finished_at is None:
            raise ValueError("a profile requires a finished run")
        values: list[tuple[str | None, str, float | None]] = [
            (None, "row_count", profile.row_count),
            (None, "freshness_lag_seconds", profile.freshness_lag_seconds),
        ]
        values.extend((item.column, item.metric, item.value) for item in profile.column_metrics)
        self._session.add_all(
            Profile(
                pipeline_run_id=run.id,
                dataset_id=run.dataset_id,
                measured_at=run.finished_at,
                column_name=column,
                metric=metric,
                value=value,
            )
            for column, metric, value in values
        )

    def series(
        self, dataset: str, column: str | None, metric: str, window: SeriesWindow
    ) -> list[ProfilePoint]:
        """Return unsegmented points in `[start, end)`, using None for open bounds."""
        start, end = window
        statement = (
            select(Profile.measured_at, PipelineRun.tick, Profile.value, Profile.pipeline_run_id)
            .join(Dataset, Dataset.id == Profile.dataset_id)
            .join(PipelineRun, PipelineRun.id == Profile.pipeline_run_id)
            .where(
                Dataset.node_id == dataset,
                Profile.column_name == column,
                Profile.metric == metric,
                Profile.segment.is_(None),
            )
            .order_by(Profile.measured_at, Profile.pipeline_run_id)
        )
        if start is not None:
            statement = statement.where(Profile.measured_at >= start)
        if end is not None:
            statement = statement.where(Profile.measured_at < end)
        return [ProfilePoint(*row) for row in self._session.execute(statement)]
