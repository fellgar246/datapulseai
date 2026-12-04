"""Register datasets and persist materialization outcomes before publishing them."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import cast
from uuid import UUID

from dagster import InitResourceContext, ResourceDefinition, resource
from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from datapulse_core.db.session import create_session_factory, session_scope
from datapulse_core.db.tables import CheckResult, Dataset, PipelineRun, QualityRule
from datapulse_core.errors import ConfigurationError, DependencyUnavailableError
from datapulse_core.events import CompletionStatus, publish_pipeline_run_completed
from datapulse_core.interfaces import TableRef, TaskQueue
from datapulse_core.logging import get_logger
from datapulse_ingestion.contracts import ContractPolicy
from datapulse_ingestion.contracts.validation import ContractReport

_logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Materialization:
    dataset: str
    external_run_id: str
    tick: int | None
    started_at: datetime
    finished_at: datetime
    status: CompletionStatus
    row_count: int | None = None
    schema_hash: str | None = None


class PipelineMetadata:
    """The catalog, materialization ledger and pending completion events for ShopFlow."""

    def __init__(self, engine: Engine, queue: TaskQueue) -> None:
        self._sessions = create_session_factory(engine)
        self._queue = queue
        self._queue_available = True

    def register_datasets(self, datasets: Mapping[str, str | None]) -> None:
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
            dataset_id = session.scalars(
                select(Dataset.id).where(Dataset.node_id == outcome.dataset)
            ).one()
            metrics = {
                "tick": outcome.tick,
                "status": outcome.status,
                "started_at": outcome.started_at,
                "finished_at": outcome.finished_at,
                "duration_ms": (outcome.finished_at - outcome.started_at).total_seconds() * 1000,
                "row_count": outcome.row_count,
                "schema_hash": outcome.schema_hash,
                "completion_pending": True,
                "updated_at": outcome.finished_at,
            }
            statement = insert(PipelineRun).values(
                dataset_id=dataset_id,
                asset_key=outcome.dataset.replace(".", "/"),
                external_run_id=outcome.external_run_id,
                **metrics,
            )
            run_id = session.scalars(
                statement.on_conflict_do_update(
                    index_elements=[PipelineRun.external_run_id, PipelineRun.asset_key],
                    set_=metrics,
                ).returning(PipelineRun.id)
            ).one()
            if contract is not None and contract.invalid_rows:
                _record_contract_failure(session, dataset_id, run_id, outcome.dataset, contract)
        self.publish_pending()
        return run_id

    def publish_pending(self) -> None:
        """Retry committed events on startup. A failed send leaves the row pending."""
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
                    asyncio.run(
                        publish_pipeline_run_completed(
                            self._queue,
                            pipeline_run_id=run.id,
                            dataset=dataset,
                            tick=run.tick,
                            status=cast(CompletionStatus, run.status),
                        )
                    )
                except DependencyUnavailableError:
                    self._queue_available = False
                    _logger.warning("pipeline_completion_pending", pipeline_run_id=str(run.id))
                    return
                run.completion_pending = False


def _record_contract_failure(
    session: Session, dataset_id: UUID, run_id: UUID, dataset: str, contract: ContractReport
) -> None:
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
        session.add(
            CheckResult(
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
        )


def pipeline_metadata_resource(datasets: Mapping[str, str | None]) -> ResourceDefinition:
    @resource(required_resource_keys={"pipeline_db", "task_queue"})
    def pipeline_metadata(context: InitResourceContext) -> PipelineMetadata:
        metadata = PipelineMetadata(context.resources.pipeline_db, context.resources.task_queue)
        metadata.register_datasets(datasets)
        return metadata

    return pipeline_metadata
