"""Serve lineage queries using committed PostgreSQL graph and catalog data."""

from http import HTTPStatus

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from datapulse_api.auth import create_access_token
from datapulse_api.main import create_app
from datapulse_core.db.tables import Dataset
from datapulse_core.ids import new_id
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database
from datapulse_lineage.graph import Edge, Node
from datapulse_lineage.repository import LineageRepository

PREFIX = "/api/v1/lineage"
SOURCE = "source.impact_orders"
RAW = "raw.impact_orders"
MART = "marts.impact_orders"


@pytest.mark.integration
def test_lineage_reads_resolve_graph_and_catalog_changes(migrated: Database) -> None:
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
    writer = migrated.engine_for("datapulse_pipeline")
    admin = migrated.admin_engine()
    try:
        with Session(writer) as session, session.begin():
            repository = LineageRepository(session)
            repository.upsert_node(Node(SOURCE))
            repository.upsert_node(Node(RAW))
            repository.upsert_node(
                Node(MART, attributes={"owner": "dbt-team", "sla_severity": "high"})
            )
            repository.upsert_node(Node(f"{RAW}.amount"))
            repository.upsert_node(Node(f"{MART}.revenue"))
            repository.add_edge(Edge(SOURCE, RAW, "openlineage"))
            repository.add_edge(Edge(RAW, MART, "dbt"))
            repository.add_edge(Edge(f"{RAW}.amount", f"{MART}.revenue", "sqlglot"))

        token = create_access_token(
            user_id=new_id(),
            email="viewer@datapulse.local",
            display_name="Test Viewer",
            role="viewer",
            secret=settings.jwt_secret.get_secret_value(),
        )
        with TestClient(
            create_app(settings, health_checks=[]),
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            downstream = client.get(f"{PREFIX}/{SOURCE}/downstream", params={"depth": 1})
            assert downstream.status_code == HTTPStatus.OK, downstream.text
            graph = downstream.json()
            assert graph["root"] == SOURCE
            assert {node["node_id"] for node in graph["nodes"]} == {SOURCE, RAW}
            assert graph["edges"] == [
                {"upstream": SOURCE, "downstream": RAW, "origin": "openlineage"}
            ]

            upstream = client.get(f"{PREFIX}/{MART}/upstream", params={"depth": 1})
            assert upstream.status_code == HTTPStatus.OK, upstream.text
            assert {node["node_id"] for node in upstream.json()["nodes"]} == {RAW, MART}

            column_graph = client.get(
                f"{PREFIX}/graph", params={"root": f"{MART}.revenue", "level": "column"}
            )
            assert column_graph.status_code == HTTPStatus.OK, column_graph.text
            assert {node["node_id"] for node in column_graph.json()["nodes"]} == {
                RAW,
                MART,
                f"{RAW}.amount",
                f"{MART}.revenue",
            }
            path = client.get(f"{PREFIX}/path", params={"source": SOURCE, "target": MART})
            assert path.status_code == HTTPStatus.OK, path.text
            assert path.json() == {"version": graph["version"], "path": [SOURCE, RAW, MART]}

            blast_route = f"{PREFIX}/{SOURCE}/blast-radius"
            impact = client.get(blast_route)
            assert impact.status_code == HTTPStatus.OK, impact.text
            assert impact.json()["owners"] == ["dbt-team"]
            assert impact.json()["max_sla_severity"] == "high"

            with Session(writer) as session, session.begin():
                session.add(
                    Dataset(
                        node_id=MART,
                        name="impact_orders",
                        layer="marts",
                        owner="catalog-team",
                        settings={"sla_severity": "critical"},
                    )
                )
            refreshed = client.get(blast_route)
            assert refreshed.status_code == HTTPStatus.OK, refreshed.text
            radius = refreshed.json()
            assert radius["version"] == graph["version"]
            assert radius["owners"] == ["catalog-team"]
            assert radius["max_sla_severity"] == "critical"
            mart = next(node for node in radius["nodes"] if node["node_id"] == MART)
            assert mart["owner"] == "catalog-team"
            assert mart["sla_severity"] == "critical"

            with Session(admin) as session, session.begin():
                session.execute(
                    update(Dataset)
                    .where(Dataset.node_id == MART)
                    .values(settings={"sla_severity": "urgent"})
                )
            fallback = client.get(blast_route)
            assert fallback.status_code == HTTPStatus.OK, fallback.text
            assert fallback.json()["max_sla_severity"] == "high"
            assert fallback.json()["version"] == graph["version"]

            with Session(writer) as session, session.begin():
                LineageRepository(session).add_edge(Edge(RAW, MART, "openlineage"))
            changed = client.get(f"{PREFIX}/{SOURCE}/downstream")
            assert changed.status_code == HTTPStatus.OK, changed.text
            assert changed.json()["version"] > graph["version"]
            assert len(changed.json()["edges"]) == 3

            missing = client.get(f"{PREFIX}/raw.impact_unknown/upstream")
            assert missing.status_code == HTTPStatus.NOT_FOUND
            assert missing.headers["content-type"] == "application/problem+json"
            assert missing.json()["code"] == "not_found"
            invalid = client.get(f"{PREFIX}/graph", params={"root": SOURCE, "depth": -1})
            assert invalid.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
            assert invalid.json()["code"] == "invalid_input"
    finally:
        admin.dispose()
        writer.dispose()
