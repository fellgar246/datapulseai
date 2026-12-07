from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from dagster import build_sensor_context
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    IncidentEvent,
    PipelineRun,
    Profile,
)
from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.events import EventBus
from datapulse_core.incidents.service import IncidentService
from datapulse_core.testing import InlineTaskQueue, InMemoryNotifier
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_dagster_shopflow.hooks import Materialization, PipelineMetadata
from datapulse_dagster_shopflow.schedules import domain_event_sensor
from datapulse_quality.runner import QualityRunner
from datapulse_quality.schema import NotNullRule, RuleSet

pytestmark = pytest.mark.integration
START = datetime(2026, 1, 5, tzinfo=UTC)


def _outcome(dataset: str, tick: int, *, rows: int | None = None) -> Materialization:
    started = START + timedelta(hours=tick)
    return Materialization(
        dataset,
        f"{dataset}-{tick}",
        tick,
        started,
        started + timedelta(minutes=10),
        "succeeded",
        row_count=rows,
    )


def _settings(migrated: Database, dataset: str, settings: dict[str, object]) -> None:
    engine = migrated.engine_for("datapulse_api")
    try:
        with Session(engine) as session, session.begin():
            session.execute(
                update(Dataset).where(Dataset.node_id == dataset).values(settings=settings)
            )
    finally:
        engine.dispose()


def _episodes(engine: Engine, dataset: str) -> list[Anomaly]:
    with Session(engine) as session:
        return list(
            session.scalars(
                select(Anomaly).join(Dataset).where(Dataset.node_id == dataset).order_by(Anomaly.id)
            )
        )


class _AnomalyQueue(InlineTaskQueue):
    def __init__(self, engine: Engine) -> None:
        super().__init__(require_handlers=False)
        self.engine = engine
        self.blocked = True

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        if task_name == "anomaly.detected":
            with Session(self.engine) as session:
                assert session.get(Anomaly, UUID(payload["anomaly_id"])) is not None
            if self.blocked:
                raise DependencyUnavailableError("anomaly event unavailable")
        return await super().enqueue(task_name, payload)


def test_schema_is_detected_while_statistics_are_in_warmup(
    migrated: Database, tmp_path: Path
) -> None:
    dataset = "staging.anomaly_warmup_test"
    path = tmp_path / "warehouse.duckdb"
    engine = migrated.engine_for("datapulse_pipeline")
    api = migrated.engine_for("datapulse_api")
    queue = InlineTaskQueue(require_handlers=False)
    required = NotNullRule(id="anomaly_warmup_region", type="not_null", column="region")
    quality = QualityRunner([RuleSet(dataset=dataset, rules=[required])])
    metadata = PipelineMetadata(
        engine, queue, lambda: DuckDBWarehouse(path, read_only=True), quality
    )
    try:
        metadata.register_datasets({dataset: None})
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute("CREATE SCHEMA staging")
            warehouse.execute(f"CREATE TABLE {dataset} AS SELECT 10 AS amount FROM range(50)")
        for tick in range(3):
            metadata.complete(_outcome(dataset, tick))
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute(f"ALTER TABLE {dataset} ADD COLUMN region VARCHAR")
            warehouse.execute(f"UPDATE {dataset} SET amount = 200")
        changed_run = metadata.complete(_outcome(dataset, 3))

        [episode] = _episodes(engine, dataset)
        assert episode.kind == "schema_change"
        assert (episode.first_run_id, episode.last_seen_tick, episode.occurrences) == (
            changed_run,
            3,
            1,
        )
        assert "schema changed" in episode.explanation
        assert [task.name for task in queue.enqueued[-3:]] == [
            "pipeline_run.completed",
            "check.failed",
            "anomaly.detected",
        ]
        assert [task.payload for task in queue.enqueued if task.name == "anomaly.detected"] == [
            {
                "anomaly_id": str(episode.id),
                "dataset": dataset,
                "kind": "schema_change",
                "score": 1.0,
            }
        ]
        with Session(engine) as session:
            assert episode.incident_id is not None
            incident = session.get_one(Incident, episode.incident_id)
            check = session.scalars(
                select(CheckResult).where(CheckResult.pipeline_run_id == changed_run)
            ).one()
            assert check.status == "failed"
            assert check.incident_id == incident.id
            assert incident.severity == "high"
            timeline = session.scalars(
                select(IncidentEvent).where(IncidentEvent.incident_id == incident.id)
            ).all()
            assert {event.event_type for event in timeline} == {
                "incident.opened",
                "incident.signal_attached",
            }
            incident_id = incident.id
        with Session(api) as session, session.begin():
            IncidentService().transition(
                session, incident_id, "triaging", actor_type="system", actor="triage"
            )

        subscriber = InMemoryNotifier()
        assert not subscriber.events
        with build_sensor_context(
            resources={"pipeline_db": engine, "event_bus": EventBus([subscriber])}
        ) as context:
            domain_event_sensor.evaluate_tick(context)
            domain_event_sensor.evaluate_tick(context)
        delivered = [
            event
            for event in subscriber.events
            if event.payload.get("incident_id") == str(incident_id)
        ]
        assert [(event.name, event.payload) for event in delivered] == [
            (
                "incident.opened",
                {"incident_id": str(incident_id), "severity": "high", "candidate_root": dataset},
            ),
            (
                "incident.status_changed",
                {
                    "incident_id": str(incident_id),
                    "from": "open",
                    "to": "triaging",
                    "actor": "triage",
                },
            ),
        ]
        names = [
            event.name for event in subscriber.events if event.payload.get("dataset") == dataset
        ]
        assert names == ["pipeline_run.completed"] * 4 + ["check.failed", "anomaly.detected"]
    finally:
        api.dispose()
        engine.dispose()


def test_incremental_signals_persist_deduplicate_and_retry_publication(
    migrated: Database, tmp_path: Path
) -> None:
    dataset = "raw.anomaly_batch_test"
    path = tmp_path / "warehouse.duckdb"
    engine = migrated.engine_for("datapulse_pipeline")
    queue = _AnomalyQueue(engine)

    def metadata() -> PipelineMetadata:
        return PipelineMetadata(engine, queue, lambda: DuckDBWarehouse(path, read_only=True))

    def materialize(tick: int, *, shifted: bool) -> Materialization:
        outcome = _outcome(dataset, tick, rows=91 if shifted else 100)
        stamp = outcome.started_at + timedelta(minutes=1)
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute(
                f"INSERT INTO {dataset} SELECT 'MX', $amount, $stamp FROM range(91)",
                {"amount": 200 if shifted else 10, "stamp": stamp},
            )
            if not shifted:
                warehouse.execute(
                    f"INSERT INTO {dataset} SELECT 'BR', 10, $stamp FROM range(6) "
                    "UNION ALL SELECT 'CA', 10, $stamp FROM range(3)",
                    {"stamp": stamp},
                )
        return outcome

    try:
        runner = metadata()
        runner.register_datasets({dataset: None})
        _settings(migrated, dataset, {"warmup_runs": 3})
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute("CREATE SCHEMA raw")
            warehouse.execute(
                f"CREATE TABLE {dataset} (country VARCHAR, amount INT, _ingested_at TIMESTAMPTZ)"
            )
        for tick in range(3):
            runner.complete(materialize(tick, shifted=False))
        first = runner.complete(materialize(3, shifted=True))
        repeat = materialize(4, shifted=True)
        second = runner.complete(repeat)
        assert runner.complete(repeat) == second

        episodes = _episodes(engine, dataset)
        [distribution] = [episode for episode in episodes if episode.kind == "distribution"]
        segments = [episode for episode in episodes if episode.kind == "segment_volume"]
        assert {episode.reference_window["segment"] for episode in segments} == {
            "country=BR",
            "country=CA",
        }
        for episode in [distribution, *segments]:
            assert (episode.first_run_id, episode.last_run_id, episode.last_seen_tick) == (
                first,
                second,
                4,
            )
            assert episode.occurrences == 2
            assert episode.explanation
        assert distribution.score > 0.25
        assert all(episode.reference_window["observed_total"] == 91 for episode in segments)
        with Session(engine) as session:
            run = session.get_one(PipelineRun, first)
            assert run.completion_pending
            assert run.details["completion_published"] is True
            assert run.details["pending_anomaly_detections"]
        assert all(task.name == "pipeline_run.completed" for task in queue.enqueued)

        queue.blocked = False
        runner = metadata()
        runner.publish_pending()
        runner.publish_pending()
        published_ids = [
            task.payload["anomaly_id"] for task in queue.enqueued if task.name == "anomaly.detected"
        ]
        assert sorted(published_ids) == sorted(str(episode.id) for episode in episodes)
        with Session(engine) as session:
            run = session.get_one(PipelineRun, first)
            assert not run.completion_pending
            assert "pending_anomaly_detections" not in run.details

        runner.complete(materialize(5, shifted=False))
        recurred = runner.complete(materialize(6, shifted=True))
        episodes = _episodes(engine, dataset)
        new_segments = [
            episode
            for episode in episodes
            if episode.kind == "segment_volume" and episode.first_run_id == recurred
        ]
        assert {episode.reference_window["segment"] for episode in new_segments} == {
            "country=BR",
            "country=CA",
        }
        assert all(episode.occurrences == 1 for episode in new_segments)
    finally:
        engine.dispose()


def test_volume_uses_prior_runs_and_dataset_sensitivity(migrated: Database, tmp_path: Path) -> None:
    dataset = "staging.anomaly_volume_test"
    path = tmp_path / "warehouse.duckdb"
    engine = migrated.engine_for("datapulse_pipeline")
    queue = InlineTaskQueue(require_handlers=False)
    metadata = PipelineMetadata(engine, queue, lambda: DuckDBWarehouse(path, read_only=True))
    try:
        metadata.register_datasets({dataset: None})
        _settings(migrated, dataset, {"anomaly_sensitivity": 2.0})
        with Session(engine) as session, session.begin():
            dataset_id = session.scalars(select(Dataset.id).where(Dataset.node_id == dataset)).one()
            for tick in range(72):
                outcome = _outcome(dataset, tick)
                run = PipelineRun(
                    dataset_id=dataset_id,
                    asset_key=dataset,
                    external_run_id=outcome.external_run_id,
                    status="succeeded",
                    started_at=outcome.started_at,
                    finished_at=outcome.finished_at,
                    tick=tick,
                )
                session.add(run)
                session.flush()
                session.add(
                    Profile(
                        pipeline_run_id=run.id,
                        dataset_id=dataset_id,
                        measured_at=outcome.finished_at,
                        metric="row_count",
                        value=100,
                    )
                )
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute("CREATE SCHEMA staging")
            warehouse.execute(f"CREATE TABLE {dataset} AS SELECT 'MX' AS country FROM range(40)")
        current = metadata.complete(_outcome(dataset, 72))

        [episode] = [episode for episode in _episodes(engine, dataset) if episode.kind == "volume"]
        assert episode.last_run_id == current
        assert episode.threshold == 2.25
        assert episode.reference_window["expected"] == pytest.approx(100.0)
        assert episode.reference_window["observed"] == 40.0
    finally:
        engine.dispose()
