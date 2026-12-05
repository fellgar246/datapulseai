from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from dagster import materialize
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from datapulse_core.db.tables import CheckResult, Dataset, PipelineRun, QualityRule
from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.testing import InlineTaskQueue
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_dagster_shopflow.assets.raw import payments
from datapulse_dagster_shopflow.definitions import defs
from datapulse_dagster_shopflow.hooks import PROFILE_AS_OF_TAG


class InterruptibleQueue(InlineTaskQueue):
    available = False

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        if not self.available:
            raise DependencyUnavailableError("queue unavailable")
        return await super().enqueue(task_name, payload)


@pytest.mark.integration
def test_contract_policies_and_recovery_of_pending_events(
    migrated: Database, tmp_path: Path
) -> None:
    warehouse_path = tmp_path / "warehouse.duckdb"
    queue = InterruptibleQueue(require_handlers=False)
    cursors: list[str | None] = []
    timestamps = [f"2026-01-05T0{hour}:00:00+00:00" for hour in range(1, 4)]

    def record(
        payment_id: int, amount: str | None, *, created_at: str = timestamps[0]
    ) -> dict[str, Any]:
        return {
            "payment_id": str(payment_id),
            "order_id": 1,
            "amount": amount,
            "currency": "USD",
            "method": "card",
            "status": "captured",
            "created_at": created_at,
            "updated_at": timestamps[payment_id - 1],
        }

    def api(request: httpx.Request) -> httpx.Response:
        cursors.append(request.url.params.get("since"))
        if len(cursors) == 4:
            return httpx.Response(400)
        pages = [
            [record(1, None)],
            [record(2, "1.00"), record(3, "invalid", created_at="broken")],
            [],
        ]
        return httpx.Response(200, json={"data": pages[len(cursors) - 1]})

    admin = migrated.admin_engine()
    engine = migrated.engine_for("datapulse_pipeline")
    original_settings: dict[str, Any] | None = None
    try:
        with httpx.Client(
            base_url="http://payments.test", transport=httpx.MockTransport(api)
        ) as client:
            resources = {
                **(defs.resources or {}),
                "pipeline_db": engine,
                "payments_api_url": client,
                "warehouse": lambda: DuckDBWarehouse(warehouse_path),
                "task_queue": queue,
            }
            warned = materialize(
                [payments],
                resources=resources,
                tags={"tick": "4", PROFILE_AS_OF_TAG: timestamps[1]},
            )
            assert warned.success
            with Session(engine) as session:
                pending = session.scalars(
                    select(PipelineRun).where(PipelineRun.external_run_id == warned.run_id)
                ).one()
                assert pending.completion_pending
            assert not queue.enqueued

            with Session(admin) as session, session.begin():
                dataset = session.scalars(
                    select(Dataset).where(Dataset.node_id == "raw.payments")
                ).one()
                original_settings = dataset.settings
                dataset.settings = {**original_settings, "contract_policy": "quarantine"}

            queue.available = True
            quarantined = materialize(
                [payments],
                resources=resources,
                tags={"tick": "5", PROFILE_AS_OF_TAG: timestamps[2]},
            )
            assert quarantined.success
            no_changes = materialize(
                [payments],
                resources=resources,
                tags={"tick": "6", PROFILE_AS_OF_TAG: timestamps[2]},
            )
            assert no_changes.success
            failed = materialize(
                [payments], resources=resources, tags={"tick": "7"}, raise_on_error=False
            )
            assert not failed.success

        assert cursors == [None, timestamps[0], timestamps[2], timestamps[2]]
        with DuckDBWarehouse(warehouse_path, read_only=True) as warehouse:
            assert warehouse.query(
                "select payment_id from raw.payments order by payment_id"
            ).rows == (("1",), ("2",))
            assert warehouse.query(
                "select json_extract_string(record, '$.payment_id'), json_array_length(error) "
                "from raw.payments_quarantine"
            ).rows == (("3", 2),)

        with Session(engine) as session:
            checks = session.execute(
                select(CheckResult, PipelineRun)
                .join(PipelineRun, PipelineRun.id == CheckResult.pipeline_run_id)
                .join(QualityRule, QualityRule.id == CheckResult.rule_id)
                .where(
                    PipelineRun.external_run_id.in_([warned.run_id, quarantined.run_id]),
                    QualityRule.origin == "contract",
                )
                .order_by(PipelineRun.tick)
            ).all()
            assert [check.threshold for check, _ in checks] == [
                {"invalid_rows": 0, "policy": "warn"},
                {"invalid_rows": 0, "policy": "quarantine"},
            ]
            assert all(
                check.status == "failed" and check.observed_value == 1 for check, _ in checks
            )
            rule = session.scalars(
                select(QualityRule).where(QualityRule.rule_key == "raw.payments.contract")
            ).one()
            assert rule.rule_type == "contract"
            assert {check.rule_id for check, _ in checks} == {rule.id}
            assert all(not run.completion_pending for _, run in checks)
            failed_run = session.scalars(
                select(PipelineRun).where(PipelineRun.external_run_id == failed.run_id)
            ).one()
            assert failed_run.status == "failed"
            assert failed_run.tick == 7
            assert failed_run.duration_ms is not None
            no_changes_run = session.scalars(
                select(PipelineRun).where(PipelineRun.external_run_id == no_changes.run_id)
            ).one()
            assert no_changes_run.row_count == 0
            assert no_changes_run.schema_hash == checks[1][1].schema_hash
            contract_ids = {str(check.id) for check, _ in checks}

        completions = [task for task in queue.enqueued if task.name == "pipeline_run.completed"]
        assert [task.payload["tick"] for task in completions] == [4, 5, 6, 7]
        assert {
            task.payload["check_result_id"]
            for task in queue.enqueued
            if task.name == "check.failed"
        } == contract_ids
        assert queue.enqueued[0].payload == {
            "dataset": "raw.payments",
            "tick": 4,
            "status": "succeeded",
            "pipeline_run_id": str(pending.id),
        }
        assert queue.enqueued[-1].payload["status"] == "failed"
    finally:
        if original_settings is not None:
            with Session(admin) as session, session.begin():
                session.execute(
                    update(Dataset)
                    .where(Dataset.node_id == "raw.payments")
                    .values(settings=original_settings)
                )
        admin.dispose()
        engine.dispose()
