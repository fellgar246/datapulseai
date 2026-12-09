"""Apply pipeline events through the API and check persisted provenance."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from datapulse_api.main import create_app
from datapulse_core.db.session import create_session_factory
from datapulse_core.db.tables import Dataset
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database
from datapulse_lineage.graph import Edge, Node
from datapulse_lineage.ingest.openlineage import RUN_EVENT_SCHEMA
from datapulse_lineage.repository import LineageGraphCache, LineageRepository


@pytest.mark.integration
def test_openlineage_events_create_committed_idempotent_dependencies(migrated: Database) -> None:
    settings = Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "test-secret",
            "openlineage_token": "pipeline-fixture",
        }
    )
    reader = migrated.engine_for("datapulse_agent")
    writer = migrated.engine_for("datapulse_pipeline")
    cache = LineageGraphCache(create_session_factory(reader))
    output = "raw.lineage_event_orders"
    source = "source.lineage_event_orders"
    route = "/api/v1/lineage/events"
    body = {
        "eventTime": "2026-12-08T15:00:00Z",
        "producer": "urn:datapulse:shopflow:dagster",
        "schemaURL": RUN_EVENT_SCHEMA,
        "run": {"runId": "6ab45bf3-abf6-4b04-b615-47e44cf289bd"},
        "job": {"namespace": "shopflow", "name": output},
        "inputs": [
            {
                "namespace": "postgres://shopflow",
                "name": "shopflow.shopflow_src.lineage_event_orders",
            }
        ],
        "outputs": [{"namespace": "warehouse", "name": f"shopflow.{output}"}],
    }
    try:
        with Session(writer) as session, session.begin():
            dataset = Dataset(node_id=output, name="lineage_event_orders", layer="raw")
            session.add(dataset)
            session.flush()
            dataset_id = dataset.id
            repository = LineageRepository(session)
            repository.upsert_node(Node(source))
            repository.upsert_node(Node(output, attributes={"owner": "platform"}))
            repository.add_edge(Edge(source, output, "dbt"))
        initial = cache.get()
        with TestClient(
            create_app(settings, health_checks=[]),
            headers={"Authorization": "Bearer pipeline-fixture"},
        ) as client:
            start = client.post(
                route, json={**body, "eventType": "START", "inputs": [], "outputs": []}
            )
            assert start.status_code == 204, start.text
            assert cache.get() is initial
            completed = client.post(route, json={**body, "eventType": "COMPLETE"})
            assert completed.status_code == 204, completed.text
            assert completed.content == b""
            current = cache.get()
            assert current.version > initial.version
            graph = current.to_networkx()
            assert graph.has_edge(source, output, "dbt")
            assert graph.has_edge(source, output, "openlineage")
            assert graph.nodes[output]["dataset_id"] == dataset_id
            assert graph.nodes[output]["attributes"] == {"owner": "platform"}
            failed = client.post(
                route,
                json={
                    **body,
                    "eventType": "FAIL",
                    "run": {"runId": "528a59c4-9e80-4f73-a76c-70be0f5085a2"},
                    "outputs": [{"namespace": "warehouse", "name": "raw.lineage_event_recovery"}],
                },
            )
            assert failed.status_code == 204, failed.text
            after_failure = cache.get()
            assert after_failure.to_networkx().has_edge(
                source, "raw.lineage_event_recovery", "openlineage"
            )
            repeated = client.post(route, json={**body, "eventType": "COMPLETE"})
            assert repeated.status_code == 204, repeated.text
            assert cache.get() is after_failure
    finally:
        reader.dispose()
        writer.dispose()
