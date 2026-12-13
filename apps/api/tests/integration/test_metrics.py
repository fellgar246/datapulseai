"""Check one scrape against persisted metadata with the API's database role."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from datapulse_agents.guardrails.sql import validate_sql
from datapulse_api.main import create_app
from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    PipelineRun,
    QualityRule,
)
from datapulse_core.errors import InvalidInputError
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration


def _scrape(client: TestClient) -> tuple[set[str], dict[str, float]]:
    response = client.get("/metrics")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert response.text.endswith("\n")
    declarations: set[str] = set()
    samples: dict[str, float] = {}
    for line in response.text.splitlines():
        if line.startswith("#"):
            assert line not in declarations
            declarations.add(line)
        else:
            series, value = line.rsplit(" ", 1)
            assert series not in samples
            samples[series] = float(value)
    return declarations, samples


def test_scrape_counts_observations_across_transactions(migrated: Database) -> None:
    settings = Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "test-secret",
        }
    )
    node_id = 'raw.metrics_"café"\\v1\nnext'
    encoded = r"raw.metrics_\"café\"\\v1\nnext"
    now = datetime(2026, 1, 10, tzinfo=UTC)
    high = 'datapulse_incidents_open{severity="high"}'
    succeeded = f'datapulse_pipeline_runs_total{{dataset="{encoded}",status="succeeded"}}'
    failed = f'datapulse_pipeline_runs_total{{dataset="{encoded}",status="failed"}}'
    anomaly_series = f'datapulse_anomalies_total{{dataset="{encoded}",kind="volume"}}'
    engine = migrated.admin_engine()
    try:
        with (
            TestClient(create_app(settings, health_checks=[])) as client,
            Session(engine) as session,
        ):
            declarations, before = _scrape(client)
            assert {line for line in declarations if line.startswith("# TYPE ")} == {
                "# TYPE datapulse_pipeline_runs_total counter",
                "# TYPE datapulse_checks_total counter",
                "# TYPE datapulse_anomalies_total counter",
                "# TYPE datapulse_incidents_open gauge",
                "# TYPE datapulse_incident_mttd_ticks histogram",
                "# TYPE datapulse_incident_mttr_seconds histogram",
                "# TYPE datapulse_agent_runs_total counter",
                "# TYPE datapulse_agent_tokens_total counter",
                "# TYPE datapulse_agent_cost_usd_total counter",
                "# TYPE datapulse_agent_run_seconds histogram",
                "# TYPE datapulse_guardrail_violations_total counter",
                "# TYPE datapulse_http_request_seconds histogram",
            }
            assert all(
                f'datapulse_incidents_open{{severity="{severity}"}}' in before
                for severity in ("low", "medium", "high", "critical")
            )
            dataset = Dataset(node_id=node_id, name="metrics", layer="raw")
            session.add(dataset)
            session.flush()

            runs = [
                PipelineRun(
                    dataset_id=dataset.id,
                    asset_key=dataset.node_id,
                    external_run_id=f"metrics-{status}",
                    started_at=now,
                    finished_at=None if status == "started" else now,
                    status=status,
                )
                for status in ("succeeded", "failed", "started")
            ]
            rule = QualityRule(
                dataset_id=dataset.id,
                rule_key="metrics_volume",
                rule_type="row_count",
                origin="yaml",
                definition={},
                severity="low",
            )
            active = Incident(
                title="Metrics test active",
                severity="high",
                status="investigating",
                detected_at=now,
            )
            resolved = Incident(
                title="Metrics test resolved",
                severity="high",
                status="resolved",
                detected_at=now,
                resolved_at=now,
            )
            session.add_all([*runs, rule, active, resolved])
            session.flush()
            for status, severity in (("passed", "low"), ("failed", "high"), ("passed", "low")):
                session.add(
                    CheckResult(
                        rule_id=rule.id,
                        pipeline_run_id=runs[0].id,
                        dataset_id=dataset.id,
                        status=status,
                        severity=severity,
                    )
                )
            session.add(
                Anomaly(
                    dataset_id=dataset.id,
                    kind="volume",
                    detector="seasonal",
                    severity="high",
                    status="resolved",
                    score=5,
                    threshold=4,
                    reference_window={},
                    explanation="Repeated deviation",
                    first_run_id=runs[0].id,
                    last_run_id=runs[0].id,
                    occurrences=4,
                )
            )
            _, uncommitted = _scrape(client)
            assert succeeded not in uncommitted
            session.commit()

            _, current = _scrape(client)
            assert current[succeeded] == current[failed] == 1
            assert (
                f'datapulse_pipeline_runs_total{{dataset="{encoded}",status="started"}}'
                not in current
            )
            assert current[anomaly_series] == 1
            assert current[high] == before[high] + 1
            prefix = f'datapulse_checks_total{{dataset="{encoded}",rule_type="row_count"'
            assert current[prefix + ',status="passed",severity="low"}'] == 2
            assert current[prefix + ',status="failed",severity="high"}'] == 1

            runs[2].status = "succeeded"
            runs[2].finished_at = now
            active.status = "resolved"
            active.resolved_at = now
            session.commit()
            _, updated = _scrape(client)
            assert updated[succeeded] == 2
            assert updated[high] == before[high]
            assert updated[anomaly_series] == current[anomaly_series]
            with pytest.raises(InvalidInputError, match="one SELECT"):
                validate_sql("DELETE FROM raw.orders")
            _, rejected = _scrape(client)
            violations = 'datapulse_guardrail_violations_total{rule="statement"}'
            assert rejected[violations] == updated[violations] + 1
    finally:
        engine.dispose()
