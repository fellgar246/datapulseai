"""Integration tests for LLM rule suggestions, manual acceptance, and audit logging."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from scripts.seed_users import seed_demo_users
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from datapulse_api.main import create_app
from datapulse_core.db.tables import (
    AuditLogEntry,
    Dataset,
    PipelineRun,
    Profile,
    QualityRule,
)
from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database
from datapulse_quality.suggestions import PROPOSE_RULES_TOOL, RuleSuggestionService

pytestmark = pytest.mark.integration


def _settings_for(migrated: Database) -> Settings:
    return Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "integration-jwt-secret",
        }
    )


@pytest.fixture
def api_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        with Session(engine) as session:
            seed_demo_users(session)
            session.commit()
        yield engine
    finally:
        engine.dispose()


def _login(client: TestClient, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/v1/auth/token", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_rule_suggestions_stay_pending_until_accepted_and_write_audit_log(
    migrated: Database, api_engine: Engine
) -> None:
    ds_name = f"orders_sug_{new_id().hex[-8:]}"
    node_id = f"staging.{ds_name}"
    rule_key_1 = f"{node_id}.amount_range"
    rule_key_2 = f"{node_id}.customer_not_null"

    class ScriptedSuggestionProvider:
        def complete(self, request: LLMRequest) -> LLMResponse:
            return LLMResponse(
                model=request.model,
                content="",
                tool_calls=[
                    ToolCall(
                        id="toolu_sug",
                        name=PROPOSE_RULES_TOOL,
                        arguments={
                            "suggestions": [
                                {
                                    "rule": {
                                        "id": rule_key_1,
                                        "type": "range",
                                        "column": "amount",
                                        "min": 0,
                                        "max": 1000,
                                        "severity": "high",
                                    },
                                    "rationale": "Observed amounts stay within [1, 450].",
                                },
                                {
                                    "rule": {
                                        "id": rule_key_2,
                                        "type": "not_null",
                                        "column": "customer_id",
                                        "severity": "medium",
                                    },
                                    "rationale": "Observed null_rate is 0.0.",
                                },
                            ]
                        },
                    )
                ],
                usage=LLMUsage(input_tokens=80, output_tokens=60),
                cost_usd=0.0002,
            )

    with Session(api_engine) as session, session.begin():
        ds = Dataset(node_id=node_id, layer="staging", name=ds_name)
        session.add(ds)
        session.flush()
        run = PipelineRun(
            dataset_id=ds.id,
            asset_key=node_id,
            external_run_id=f"run-{new_id().hex[-8:]}",
            tick=10,
            status="succeeded",
            started_at=datetime.now(UTC),
        )
        session.add(run)
        session.flush()
        session.add_all(
            [
                Profile(
                    pipeline_run_id=run.id,
                    dataset_id=ds.id,
                    column_name="amount",
                    metric="max",
                    value=450.0,
                    measured_at=datetime.now(UTC),
                ),
                Profile(
                    pipeline_run_id=run.id,
                    dataset_id=ds.id,
                    column_name="customer_id",
                    metric="null_rate",
                    value=0.0,
                    measured_at=datetime.now(UTC),
                ),
            ]
        )
        session.flush()
        suggestions = RuleSuggestionService().suggest_from_profiles(
            session,
            ScriptedSuggestionProvider(),
            dataset_node_id=node_id,
            model="claude-haiku-4-5",
        )
        assert len(suggestions) == 2
        assert all(s.status == "pending" for s in suggestions)
        sug1_id, sug2_id = suggestions[0].id, suggestions[1].id
        ds_id = ds.id

    # No QualityRule should exist before manual acceptance.
    with Session(api_engine) as session:
        existing = list(session.scalars(select(QualityRule).where(QualityRule.dataset_id == ds_id)))
        assert existing == []

    with TestClient(create_app(_settings_for(migrated), health_checks=[])) as client:
        viewer_h = _login(client, "viewer@datapulse.local", "viewer-demo-pass")
        eng_h = _login(client, "engineer@datapulse.local", "engineer-demo-pass")

        # Viewer can list pending suggestions, cannot accept.
        listed = client.get(
            "/api/v1/rules/suggestions",
            headers=viewer_h,
            params={"dataset_id": str(ds_id)},
        )
        assert listed.status_code == 200
        assert len(listed.json()["items"]) == 2
        assert client.post(f"/api/v1/rules/suggestions/{sug1_id}/accept").status_code == 401
        assert (
            client.post(f"/api/v1/rules/suggestions/{sug1_id}/accept", headers=viewer_h).status_code
            == 403
        )

        # Engineer accepts sug1 -> creates QualityRule + audit log entry.
        accepted = client.post(f"/api/v1/rules/suggestions/{sug1_id}/accept", headers=eng_h)
        assert accepted.status_code == 200
        body = accepted.json()
        assert body["status"] == "accepted"
        assert body["rule_key"] == rule_key_1
        assert body["quality_rule_id"] is not None
        created_rule_id = body["quality_rule_id"]

        # Accepting again -> 409 Conflict.
        assert (
            client.post(f"/api/v1/rules/suggestions/{sug1_id}/accept", headers=eng_h).status_code
            == 409
        )

        # Engineer dismisses sug2 -> no QualityRule created, audit log recorded.
        dismissed = client.post(f"/api/v1/rules/suggestions/{sug2_id}/dismiss", headers=eng_h)
        assert dismissed.status_code == 200
        assert dismissed.json()["status"] == "dismissed"
        assert dismissed.json()["quality_rule_id"] is None

    with Session(api_engine) as session:
        rules = list(session.scalars(select(QualityRule).where(QualityRule.dataset_id == ds_id)))
        assert len(rules) == 1
        assert rules[0].rule_key == rule_key_1
        assert rules[0].origin == "suggested"
        assert rules[0].is_enabled is True

        audit_accept = session.scalar(
            select(AuditLogEntry).where(
                AuditLogEntry.action == "rule_suggestion.accepted",
                AuditLogEntry.resource_id == created_rule_id,
            )
        )
        assert audit_accept is not None
        assert audit_accept.actor == "engineer@datapulse.local"

        audit_dismiss = session.scalar(
            select(AuditLogEntry).where(
                AuditLogEntry.action == "rule_suggestion.dismissed",
                AuditLogEntry.resource_id == str(sug2_id),
            )
        )
        assert audit_dismiss is not None
