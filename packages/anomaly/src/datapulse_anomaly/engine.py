"""Evaluate and persist anomalies in the materialization's metadata transaction."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TypedDict, cast
from urllib.parse import unquote
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from datapulse_anomaly.config import AnomalyConfig
from datapulse_anomaly.detectors import Detection
from datapulse_anomaly.detectors.distribution import detect_distribution
from datapulse_anomaly.detectors.robust_z import detect_robust_z
from datapulse_anomaly.detectors.schema import detect_schema_change
from datapulse_anomaly.detectors.segments import detect_segment_volume
from datapulse_anomaly.detectors.volume import detect_volume
from datapulse_core.db.tables import Anomaly, PipelineRun, Profile
from datapulse_core.interfaces import ColumnSchema, TableRef, Warehouse
from datapulse_profiling.profiler import TableProfile, profile_table, sample_numeric_columns
from datapulse_profiling.repository import ProfilePoint

_PROFILE_WINDOW = 24
_VOLUME_WINDOW = 14 * 24
_SAMPLES = "distribution_samples"
_SEGMENTS = "anomaly_segments"


class _SegmentSnapshot(TypedDict):
    ingested: bool
    dimensions: list[str]
    total: float
    counts: dict[str, float]


@dataclass(frozen=True, slots=True)
class _Reference:
    point: ProfilePoint
    metrics: dict[tuple[str, str], float | None]
    samples: dict[str, list[float]]
    segments: _SegmentSnapshot


def observe_anomalies(
    session: Session,
    run: PipelineRun,
    table: TableRef,
    warehouse: Warehouse,
    profile: TableProfile,
    columns: Sequence[ColumnSchema],
    *,
    dimensions: Sequence[str],
    config: AnomalyConfig,
) -> list[Anomaly]:
    """Evaluate a successful run while the caller holds its dataset observation lock."""
    if run.finished_at is None:
        raise ValueError("an anomaly observation requires a finished run")
    point = ProfilePoint(run.finished_at, run.tick, run.row_count, run.id)
    segment_columns = [column for column in columns if column.name in dimensions]
    during = (
        (run.started_at, run.finished_at)
        if table.schema == "raw" and any(column.name == "_ingested_at" for column in columns)
        else None
    )
    segment_profile = profile
    if during is not None and segment_columns:
        segment_profile = profile_table(
            warehouse,
            table,
            segment_columns,
            as_of=run.finished_at,
            segment_dimensions=dimensions,
            ingested_during=during,
        )
    segments: _SegmentSnapshot = {
        "ingested": during is not None,
        "dimensions": [column.name for column in segment_columns],
        "total": segment_profile.row_count,
        "counts": {item.segment: item.row_count for item in segment_profile.segment_volumes},
    }
    samples = sample_numeric_columns(warehouse, table, columns, ingested_during=during)
    run.details = {**run.details, _SAMPLES: samples, _SEGMENTS: segments}

    detections: list[Detection] = []
    if schema_change := detect_schema_change(run.details):
        detections.append(schema_change)
    history = _prior_profiles(session, run, point, max(config.warmup_runs, _VOLUME_WINDOW))
    if len(history) >= config.warmup_runs:
        if volume := detect_volume(point, history, threshold=4.5 / config.sensitivity):
            detections.append(volume)
        reference = _reference_profiles(session, history[-_PROFILE_WINDOW:])
        detections.extend(
            _column_detections(
                point, profile, samples, reference, config, ingested=during is not None
            )
        )
        detections.extend(_segment_detections(point, segments, reference, config))

    return _store_detections(session, run, point, detections)


def _prior_profiles(
    session: Session, run: PipelineRun, point: ProfilePoint, limit: int
) -> list[ProfilePoint]:
    rows = session.execute(
        select(
            Profile.measured_at,
            PipelineRun.tick,
            func.coalesce(PipelineRun.row_count, Profile.value),
            PipelineRun.id,
        )
        .join(PipelineRun, PipelineRun.id == Profile.pipeline_run_id)
        .where(
            Profile.dataset_id == run.dataset_id,
            Profile.metric == "row_count",
            Profile.column_name.is_(None),
            Profile.segment.is_(None),
            PipelineRun.status == "succeeded",
            tuple_(Profile.measured_at, PipelineRun.id)
            < (point.measured_at, point.pipeline_run_id),
        )
        .order_by(Profile.measured_at.desc(), PipelineRun.id.desc())
        .limit(limit)
    ).all()
    return [ProfilePoint(*row) for row in reversed(rows)]


def _reference_profiles(session: Session, points: Sequence[ProfilePoint]) -> list[_Reference]:
    if not points:
        return []
    ids = [point.pipeline_run_id for point in points]
    values: defaultdict[UUID, list[Profile]] = defaultdict(list)
    for row in session.scalars(
        select(Profile).where(
            Profile.pipeline_run_id.in_(ids),
            Profile.metric.in_(("row_count", "null_pct", "distinct_count")),
        )
    ):
        values[row.pipeline_run_id].append(row)
    details = {
        run_id: (samples, segments)
        for run_id, samples, segments in session.execute(
            select(
                PipelineRun.id, PipelineRun.details[_SAMPLES], PipelineRun.details[_SEGMENTS]
            ).where(PipelineRun.id.in_(ids))
        )
    }
    reference: list[_Reference] = []
    for point in points:
        rows = values[point.pipeline_run_id]
        samples, segments = details[point.pipeline_run_id]
        reference.append(
            _Reference(
                point,
                {
                    (row.column_name, row.metric): row.value
                    for row in rows
                    if row.column_name is not None
                },
                cast(dict[str, list[float]], samples or {}),
                cast(_SegmentSnapshot, segments)
                if segments is not None
                else _legacy_segments(rows),
            )
        )
    return reference


def _legacy_segments(rows: Sequence[Profile]) -> _SegmentSnapshot:
    counts = {
        row.segment: row.value
        for row in rows
        if row.metric == "row_count" and row.segment is not None and row.value is not None
    }
    total = next(
        (row.value for row in rows if row.metric == "row_count" and row.segment is None), None
    )
    return {
        "ingested": False,
        "dimensions": sorted({_dimension(key) for key in counts}),
        "counts": counts,
        "total": total if total is not None else 0,
    }


def _column_detections(
    point: ProfilePoint,
    profile: TableProfile,
    samples: Mapping[str, list[float]],
    reference: Sequence[_Reference],
    config: AnomalyConfig,
    *,
    ingested: bool,
) -> list[Detection]:
    detections: list[Detection] = []
    for item in profile.column_metrics:
        if item.metric == "null_pct" or item.metric == "distinct_count":
            key = (item.column, item.metric)
            history = [
                replace(run.point, value=run.metrics[key])
                for run in reference
                if key in run.metrics
            ]
            detection = detect_robust_z(
                replace(point, value=item.value),
                history,
                column=item.column,
                metric=item.metric,
                threshold=3.0 / config.sensitivity,
            )
            if detection is not None:
                detections.append(detection)
    for column, current in samples.items():
        sampled_runs = [
            run
            for run in reference
            if run.segments["ingested"] == ingested and run.samples.get(column)
        ]
        if sampled_runs:
            baseline = [value for run in sampled_runs for value in run.samples[column]]
            detection = detect_distribution(
                current,
                baseline,
                column=column,
                reference_window=(
                    sampled_runs[0].point.measured_at,
                    sampled_runs[-1].point.measured_at,
                ),
                threshold=0.25 / config.sensitivity,
            )
            if detection is not None:
                detections.append(detection)
    return detections


def _dimension(segment: str) -> str:
    return unquote(segment.partition("=")[0])


def _segment_detections(
    point: ProfilePoint,
    current: _SegmentSnapshot,
    reference: Sequence[_Reference],
    config: AnomalyConfig,
) -> list[Detection]:
    comparable = [run for run in reference if run.segments["ingested"] == current["ingested"]]
    keys = sorted({key for run in comparable for key in run.segments["counts"]})
    detections: list[Detection] = []
    for segment in keys:
        dimension = _dimension(segment)
        if dimension not in current["dimensions"]:
            continue
        eligible = [run for run in comparable if dimension in run.segments["dimensions"]]
        totals = [replace(run.point, value=run.segments["total"]) for run in eligible]
        counts = [
            replace(run.point, value=run.segments["counts"][segment])
            for run in eligible
            if segment in run.segments["counts"]
        ]
        if segment in current["counts"]:
            counts.append(replace(point, value=current["counts"][segment]))
        detection = detect_segment_volume(
            replace(point, value=current["total"]),
            totals,
            counts,
            segment=segment,
            threshold=min(1.0, 0.5 / config.sensitivity),
        )
        if detection is not None:
            detections.append(detection)
    return detections


def _identity(
    kind: str, column: str | None, reference: Mapping[str, object]
) -> tuple[str, str | None, str | None]:
    segment = reference.get("segment")
    return kind, column, segment if isinstance(segment, str) else None


def _store_detections(
    session: Session, run: PipelineRun, point: ProfilePoint, detections: Sequence[Detection]
) -> list[Anomaly]:
    if not detections:
        return []
    previous = session.scalar(
        select(PipelineRun.id)
        .where(
            PipelineRun.dataset_id == run.dataset_id,
            tuple_(PipelineRun.finished_at, PipelineRun.id)
            < (point.measured_at, point.pipeline_run_id),
        )
        .order_by(PipelineRun.finished_at.desc(), PipelineRun.id.desc())
        .limit(1)
    )
    existing = {
        _identity(anomaly.kind, anomaly.column_name, anomaly.reference_window): anomaly
        for anomaly in session.scalars(
            select(Anomaly)
            .where(
                Anomaly.dataset_id == run.dataset_id,
                Anomaly.status == "open",
                Anomaly.last_run_id.in_((previous, run.id)),
            )
            .order_by(Anomaly.last_run_id == run.id)
        )
    }
    opened: list[Anomaly] = []
    for detection in detections:
        key = _identity(detection.kind, detection.column_name, detection.reference_window)
        episode = existing.get(key)
        if episode is None:
            episode = Anomaly(
                dataset_id=run.dataset_id,
                column_name=detection.column_name,
                kind=detection.kind,
                detector=detection.detector,
                severity="high" if detection.kind == "schema_change" else "medium",
                first_run_id=run.id,
                last_run_id=run.id,
                last_seen_tick=run.tick,
                score=detection.score,
                threshold=detection.threshold,
                reference_window=detection.reference_window,
                explanation=detection.explanation,
            )
            session.add(episode)
            existing[key] = episode
            opened.append(episode)
        elif episode.last_run_id != run.id:
            episode.last_run_id = run.id
            episode.last_seen_tick = run.tick
            episode.occurrences += 1
            episode.score = detection.score
            episode.threshold = detection.threshold
            episode.reference_window = detection.reference_window
            episode.explanation = detection.explanation
    return opened
