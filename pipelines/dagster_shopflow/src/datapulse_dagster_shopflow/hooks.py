"""Register datasets and persist materialization outcomes before publishing them."""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from dagster import InitResourceContext, ResourceDefinition, resource
from sqlalchemy import Engine, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from datapulse_anomaly.config import AnomalyConfig
from datapulse_anomaly.engine import observe_anomalies
from datapulse_core.db.dbt import DBT_MODEL_REVISION, DbtModelRevision
from datapulse_core.db.session import create_session_factory, lock_dataset, session_scope
from datapulse_core.db.tables import Anomaly, CheckResult, Dataset, PipelineRun, QualityRule
from datapulse_core.errors import ConfigurationError, DependencyUnavailableError, NotFoundError
from datapulse_core.events import (
    CompletionStatus,
    anomaly_detected_event,
    check_failed_event,
    pipeline_run_completed_event,
    publish_anomaly_detected,
    publish_check_failed,
    publish_pipeline_run_completed,
    stage_event,
)
from datapulse_core.incidents.service import IncidentService
from datapulse_core.interfaces import TableRef, TaskQueue, Warehouse
from datapulse_core.logging import get_logger
from datapulse_core.models import AnomalyKind, Severity
from datapulse_core.settings import load_incident_settings
from datapulse_ingestion.contracts import ContractPolicy
from datapulse_ingestion.contracts.validation import ContractReport
from datapulse_lineage.graph import Node
from datapulse_lineage.ingest.column_lineage import (
    CompiledModel,
    extract_column_lineage,
    import_column_lineage,
)
from datapulse_lineage.ingest.dbt_manifest import DbtLineage, import_dbt_lineage, load_dbt_lineage
from datapulse_lineage.repository import LineageRepository
from datapulse_profiling.profiler import TableProfile, profile_table
from datapulse_profiling.repository import ProfileRepository
from datapulse_profiling.segments import configured_dimensions
from datapulse_quality.dbt_import import DbtRule, import_dbt_rules, load_dbt_rules
from datapulse_quality.loader import load_rules
from datapulse_quality.runner import QualityRunner

_logger = get_logger(__name__)
PROFILE_AS_OF_TAG = "profile_as_of"
_PENDING_CHECK_FAILURES = "pending_check_failures"
_PENDING_ANOMALY_DETECTIONS = "pending_anomaly_detections"
_COMPLETION_PUBLISHED = "completion_published"


@dataclass(frozen=True, slots=True)
class Materialization:
    dataset: str
    external_run_id: str
    tick: int | None
    started_at: datetime
    finished_at: datetime
    status: CompletionStatus
    row_count: int | None = None
    profile_as_of: datetime | None = None
    dbt_revision: DbtModelRevision | None = None


class PipelineMetadata:
    """The catalog, materialization ledger and pending completion events for ShopFlow."""

    def __init__(
        self,
        engine: Engine,
        queue: TaskQueue,
        warehouse: Callable[[], AbstractContextManager[Warehouse]],
        quality: QualityRunner | None = None,
        *,
        incidents: IncidentService | None = None,
    ) -> None:
        self._sessions = create_session_factory(engine)
        self._queue = queue
        self._warehouse = warehouse
        self._quality = quality or QualityRunner()
        self._incidents = incidents or IncidentService()
        self._queue_available = True

    def register_datasets(
        self,
        datasets: Mapping[str, str | None],
        *,
        dbt_rules: Sequence[DbtRule] = (),
        dbt_lineage: DbtLineage | None = None,
        pii_columns: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        rows: list[dict[str, str | None]] = []
        for node_id, description in sorted(datasets.items()):
            table = TableRef.parse(node_id)
            rows.append(
                {
                    "node_id": node_id,
                    "layer": table.schema,
                    "name": table.name,
                    "description": description,
                }
            )
        with session_scope(self._sessions) as session:
            session.execute(
                insert(Dataset)
                .values(rows)
                .on_conflict_do_nothing(index_elements=[Dataset.node_id])
            )
            import_dbt_rules(session, dbt_rules)
            if dbt_lineage is not None:
                import_dbt_lineage(session, dbt_lineage)
            if pii_columns:
                repository = LineageRepository(session)
                for node_id, key in session.execute(
                    select(Dataset.node_id, Dataset.id).where(Dataset.node_id.in_(pii_columns))
                ):
                    repository.upsert_node(Node(node_id, dataset_id=key))
                    for column in pii_columns[node_id]:
                        repository.upsert_node(
                            Node(f"{node_id}.{column}", dataset_id=key, attributes={"is_pii": True})
                        )

    def record_column_lineage(self, models: Sequence[CompiledModel]) -> None:
        """Read the post-build catalog and persist SQL-derived dependencies."""
        if not models:
            return
        with self._warehouse() as warehouse:
            graph = extract_column_lineage(warehouse, models)
        with session_scope(self._sessions) as session:
            import_column_lineage(session, graph)

    def contract_policy(self, dataset: str) -> ContractPolicy:
        with session_scope(self._sessions) as session:
            settings = session.scalars(
                select(Dataset.settings).where(Dataset.node_id == dataset)
            ).one()
        policy = settings.get("contract_policy", "warn")
        if policy not in ("warn", "quarantine"):
            raise ConfigurationError(f"{dataset} contract_policy must be warn or quarantine")
        return policy

    def complete(self, outcome: Materialization, contract: ContractReport | None = None) -> UUID:
        with session_scope(self._sessions) as session:
            dataset_id, settings = session.execute(
                select(Dataset.id, Dataset.settings).where(Dataset.node_id == outcome.dataset)
            ).one()
            lock_dataset(session, dataset_id)
            metrics = {
                "tick": outcome.tick,
                "status": outcome.status,
                "started_at": outcome.started_at,
                "finished_at": outcome.finished_at,
                "duration_ms": (outcome.finished_at - outcome.started_at).total_seconds() * 1000,
                "row_count": outcome.row_count,
                "completion_pending": True,
                "updated_at": outcome.finished_at,
            }
            statement = insert(PipelineRun).values(
                dataset_id=dataset_id,
                asset_key=outcome.dataset.replace(".", "/"),
                external_run_id=outcome.external_run_id,
                **metrics,
            )
            updates: dict[str, Any] = dict(metrics)
            if outcome.status == "succeeded":
                updates["row_count"] = func.coalesce(
                    statement.excluded.row_count, PipelineRun.row_count
                )
            run = session.scalars(
                statement.on_conflict_do_update(
                    index_elements=[PipelineRun.external_run_id, PipelineRun.asset_key],
                    set_=updates,
                ).returning(PipelineRun)
            ).one()
            if outcome.dbt_revision is not None:
                run.details = {
                    **run.details,
                    DBT_MODEL_REVISION: outcome.dbt_revision.model_dump(mode="json"),
                }
            stage_event(
                session,
                pipeline_run_completed_event(
                    pipeline_run_id=run.id,
                    dataset=outcome.dataset,
                    tick=outcome.tick,
                    status=outcome.status,
                ),
                dedupe_key=f"pipeline_run.completed:{run.id}:{outcome.status}",
            )
            checks: list[CheckResult] = []
            opened: list[Anomaly] = []
            if contract is not None and contract.invalid_rows:
                check = _record_contract_failure(
                    session, dataset_id, run.id, outcome.dataset, contract
                )
                if check is not None:
                    checks.append(check)
            if outcome.status == "succeeded":
                observed_checks, opened = self._observe_completed(session, run, outcome, settings)
                checks.extend(observed_checks)
            _stage_check_failures(session, run, checks, outcome.dataset)
            _stage_anomaly_detections(session, run, opened, outcome.dataset)
            self._incidents.record_run_signals(session, run)
        self.publish_pending()
        return run.id

    def _observe_completed(
        self,
        session: Session,
        run: PipelineRun,
        outcome: Materialization,
        settings: Mapping[str, object],
    ) -> tuple[list[CheckResult], list[Anomaly]]:
        # The profile marks a run whose checks and observation were committed together.
        repository = ProfileRepository(session)
        if repository.has_profile(run.id):
            return [], []

        table = TableRef.parse(outcome.dataset)
        as_of = outcome.profile_as_of or outcome.finished_at
        dimensions = configured_dimensions(settings, outcome.dataset)
        config = AnomalyConfig.from_settings(settings, outcome.dataset)
        with self._warehouse() as warehouse:
            try:
                columns = warehouse.get_schema(table)
            except NotFoundError:
                # An incremental raw load can succeed without creating a table on its first tick.
                if table.schema != "raw" or outcome.row_count != 0:
                    raise
                columns = []
                profile = TableProfile(0, None)
            else:
                profile = profile_table(
                    warehouse,
                    table,
                    columns,
                    as_of=as_of,
                    segment_dimensions=dimensions,
                )
                if outcome.row_count is None:
                    run.row_count = profile.row_count
                repository.record_schema(run, columns)
            repository.add(run, profile)
            opened = observe_anomalies(
                session,
                run,
                table,
                warehouse,
                profile,
                columns,
                dimensions=dimensions,
                config=config,
            )
            checks = self._quality.on_pipeline_run_completed(
                session, run, table, warehouse, as_of=as_of
            )
        return checks, opened

    def publish_pending(self) -> None:
        """Relay committed completion and signal events, acknowledging each separately."""
        if not self._queue_available:
            return
        for _ in range(100):
            with session_scope(self._sessions) as session:
                pending = session.execute(
                    select(PipelineRun, Dataset.node_id)
                    .join(Dataset, Dataset.id == PipelineRun.dataset_id)
                    .where(PipelineRun.completion_pending)
                    .order_by(PipelineRun.id)
                    .limit(1)
                    .with_for_update(of=PipelineRun, skip_locked=True)
                ).one_or_none()
                if pending is None:
                    return
                run, dataset = pending
                try:
                    self._publish_next(run, dataset)
                except DependencyUnavailableError:
                    self._queue_available = False
                    _logger.warning("pipeline_event_pending", pipeline_run_id=str(run.id))
                    return

    def _publish_next(self, run: PipelineRun, dataset: str) -> None:
        if not run.details.get(_COMPLETION_PUBLISHED):
            asyncio.run(
                publish_pipeline_run_completed(
                    self._queue,
                    pipeline_run_id=run.id,
                    dataset=dataset,
                    tick=run.tick,
                    status=cast(CompletionStatus, run.status),
                )
            )
            if _signals_pending(run.details):
                run.details = {**run.details, _COMPLETION_PUBLISHED: True}
            else:
                run.completion_pending = False
            return

        details = dict(run.details)
        key = (
            _PENDING_CHECK_FAILURES
            if details.get(_PENDING_CHECK_FAILURES)
            else _PENDING_ANOMALY_DETECTIONS
        )
        pending, *remaining = details.pop(key)
        if key == _PENDING_CHECK_FAILURES:
            asyncio.run(
                publish_check_failed(
                    self._queue,
                    check_result_id=UUID(pending["check_result_id"]),
                    rule_id=UUID(pending["rule_id"]),
                    dataset=dataset,
                    severity=cast(Severity, pending["severity"]),
                )
            )
        else:
            asyncio.run(
                publish_anomaly_detected(
                    self._queue,
                    anomaly_id=UUID(pending["anomaly_id"]),
                    dataset=dataset,
                    kind=cast(AnomalyKind, pending["kind"]),
                    score=pending["score"],
                )
            )
        if remaining:
            details[key] = remaining
        if not _signals_pending(details):
            details.pop(_COMPLETION_PUBLISHED)
            run.completion_pending = False
        run.details = details


def _signals_pending(details: Mapping[str, object]) -> bool:
    return bool(details.get(_PENDING_CHECK_FAILURES) or details.get(_PENDING_ANOMALY_DETECTIONS))


def _stage_anomaly_detections(
    session: Session, run: PipelineRun, opened: list[Anomaly], dataset: str
) -> None:
    if not opened:
        return
    session.flush()
    pending: list[dict[str, object]] = []
    for anomaly in opened:
        event = anomaly_detected_event(
            anomaly_id=anomaly.id,
            dataset=dataset,
            kind=cast(AnomalyKind, anomaly.kind),
            score=anomaly.score,
        )
        stage_event(session, event)
        pending.append({key: value for key, value in event.payload.items() if key != "dataset"})
    run.details = {**run.details, _PENDING_ANOMALY_DETECTIONS: pending}


def _stage_check_failures(
    session: Session, run: PipelineRun, checks: list[CheckResult], dataset: str
) -> None:
    failed = [check for check in checks if check.status == "failed"]
    if failed:
        session.flush()
        pending: list[dict[str, object]] = []
        for check in failed:
            event = check_failed_event(
                check_result_id=check.id,
                rule_id=check.rule_id,
                dataset=dataset,
                severity=cast(Severity, check.severity),
            )
            stage_event(session, event)
            pending.append({key: value for key, value in event.payload.items() if key != "dataset"})
        run.details = {
            **run.details,
            _PENDING_CHECK_FAILURES: [*run.details.get(_PENDING_CHECK_FAILURES, []), *pending],
        }


def _record_contract_failure(
    session: Session, dataset_id: UUID, run_id: UUID, dataset: str, contract: ContractReport
) -> CheckResult | None:
    rule_key = f"{dataset}.contract"
    session.execute(
        insert(QualityRule)
        .values(
            rule_key=rule_key,
            version=1,
            dataset_id=dataset_id,
            rule_type="contract",
            severity="medium",
            origin="contract",
            definition={"model": contract.model.__name__},
        )
        .on_conflict_do_nothing(index_elements=[QualityRule.rule_key, QualityRule.version])
    )
    rule_id = session.scalars(
        select(QualityRule.id).where(QualityRule.rule_key == rule_key, QualityRule.version == 1)
    ).one()
    if (
        session.scalar(
            select(CheckResult.id).where(
                CheckResult.rule_id == rule_id, CheckResult.pipeline_run_id == run_id
            )
        )
        is None
    ):
        check = CheckResult(
            rule_id=rule_id,
            pipeline_run_id=run_id,
            dataset_id=dataset_id,
            status="failed",
            severity="medium",
            observed_value=float(contract.invalid_rows),
            threshold={"invalid_rows": 0, "policy": contract.policy},
            failing_rows=contract.samples,
            message=f"{contract.invalid_rows} rows failed {contract.model.__name__}",
        )
        session.add(check)
        return check
    return None


def pipeline_metadata_resource(
    datasets: Mapping[str, str | None],
    *,
    manifest_path: Path | None = None,
    pii_columns: Mapping[str, Sequence[str]] | None = None,
) -> ResourceDefinition:
    @resource(required_resource_keys={"pipeline_db", "task_queue", "warehouse"})
    def pipeline_metadata(context: InitResourceContext) -> PipelineMetadata:
        incident_settings = load_incident_settings()
        metadata = PipelineMetadata(
            context.resources.pipeline_db,
            context.resources.task_queue,
            context.resources.warehouse,
            QualityRunner(load_rules()),
            incidents=IncidentService(
                incident_settings.incident_min_severity,
                group_window_ticks=incident_settings.incident_group_window_ticks,
            ),
        )
        dbt_rules = load_dbt_rules(manifest_path) if manifest_path is not None else ()
        dbt_lineage = load_dbt_lineage(manifest_path) if manifest_path is not None else None
        metadata.register_datasets(
            datasets, dbt_rules=dbt_rules, dbt_lineage=dbt_lineage, pii_columns=pii_columns
        )
        return metadata

    return pipeline_metadata
