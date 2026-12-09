"""Reimport dependencies while preserving independent origins and catalog links."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.db.session import create_session_factory
from datapulse_core.db.tables import Dataset, LineageNode
from datapulse_core.testing.postgres import Database
from datapulse_lineage.graph import Edge, Node
from datapulse_lineage.ingest.dbt_manifest import DbtLineage, import_dbt_lineage
from datapulse_lineage.repository import LineageGraphCache, LineageRepository


@pytest.mark.integration
def test_manifest_reimport_syncs_only_incoming_dbt_edges(migrated: Database) -> None:
    writer = migrated.engine_for("datapulse_pipeline")
    reader = migrated.engine_for("datapulse_agent")
    cache = LineageGraphCache(create_session_factory(reader))
    upstream, replacement = "raw.manifest_fixture_a", "raw.manifest_fixture_b"
    target, other = "staging.manifest_fixture_a", "marts.manifest_fixture_other"
    seed_nodes = (Node(upstream), Node(replacement), Node(target, attributes={"owner": "platform"}))
    before = DbtLineage(seed_nodes, (Edge(upstream, target, "dbt"),))
    changed = DbtLineage(
        (*seed_nodes[:2], Node(target, attributes={"owner": "analytics"})),
        (Edge(replacement, target, "dbt"),),
    )
    try:
        with Session(writer) as session, session.begin():
            dataset = Dataset(node_id=target, layer="staging", name="manifest_fixture_a")
            session.add(dataset)
            session.flush()
            dataset_id = dataset.id
            import_dbt_lineage(session, DbtLineage((), ()))
            import_dbt_lineage(session, before)
            repository = LineageRepository(session)
            repository.upsert_node(Node(other))
            repository.add_edge(Edge(upstream, other, "dbt"))
            repository.add_edge(Edge(upstream, target, "openlineage"))
            stable_id = session.scalar(select(LineageNode.id).where(LineageNode.node_id == target))

        first = cache.get()
        with Session(writer) as session, session.begin():
            import_dbt_lineage(session, changed)
            assert (
                session.scalar(select(LineageNode.id).where(LineageNode.node_id == target))
                == stable_id
            )
        current = cache.get()
        assert current.version > first.version
        graph = current.to_networkx()
        assert graph.has_edge(replacement, target, "dbt")
        assert not graph.has_edge(upstream, target, "dbt")
        assert graph.has_edge(upstream, target, "openlineage")
        assert graph.has_edge(upstream, other, "dbt")
        assert graph.nodes[target]["attributes"] == {"owner": "analytics"}
        assert graph.nodes[target]["dataset_id"] == dataset_id

        with Session(writer) as session, session.begin():
            import_dbt_lineage(session, changed)
        assert cache.get() is current
    finally:
        writer.dispose()
        reader.dispose()
