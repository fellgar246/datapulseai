"""Persist provenance and reload consistent lineage snapshots across database roles."""

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from datapulse_core.db.session import create_session_factory
from datapulse_core.db.tables import Dataset, LineageNode
from datapulse_core.errors import NotFoundError
from datapulse_core.testing.postgres import Database
from datapulse_lineage import repository
from datapulse_lineage.graph import Edge, LineageGraph, Node
from datapulse_lineage.repository import LineageGraphCache, LineageRepository

pytestmark = pytest.mark.integration


@pytest.fixture
def lineage_db(migrated: Database) -> Iterator[tuple[Engine, LineageGraphCache]]:
    writer = migrated.engine_for("datapulse_pipeline")
    reader = migrated.engine_for("datapulse_agent")
    try:
        yield writer, LineageGraphCache(create_session_factory(reader))
    finally:
        writer.dispose()
        reader.dispose()


def test_round_trip_updates_and_retries(lineage_db: tuple[Engine, LineageGraphCache]) -> None:
    writer, cache = lineage_db
    initial = cache.get()
    assert cache.get() is initial

    upstream, downstream = "raw.lineage_orders", "staging.lineage_orders"
    input_column, output_column = f"{upstream}.amount", f"{downstream}.amount"
    with Session(writer) as session:
        dataset = Dataset(node_id=upstream, layer="raw", name="lineage_orders")
        session.add(dataset)
        session.flush()
        dataset_id = dataset.id
        lineage = LineageRepository(session)
        source_id = lineage.upsert_node(Node(upstream, dataset_id, {"owner": "commerce"}))
        lineage.upsert_node(Node(downstream))
        lineage.upsert_node(Node(input_column))
        lineage.upsert_node(Node(output_column))
        assert lineage.add_edge(Edge(upstream, downstream, "dbt"))
        assert lineage.add_edge(Edge(upstream, downstream, "openlineage"))
        assert lineage.add_edge(Edge(input_column, output_column, "sqlglot"))
        assert cache.get() is initial
        session.commit()

    committed = cache.get()
    assert committed.version > initial.version
    graph = committed.to_networkx()
    assert {key for _, _, key in graph.edges(upstream, keys=True)} == {"dbt", "openlineage"}
    assert not graph.has_edge(downstream, upstream)
    assert graph.has_edge(input_column, output_column, "sqlglot")
    assert graph.nodes[input_column]["parent_node_id"] == upstream
    assert graph.nodes[upstream]["dataset_id"] == dataset_id
    assert upstream not in initial.to_networkx()

    with Session(writer) as session, session.begin():
        lineage = LineageRepository(session)
        assert lineage.upsert_node(Node(upstream, attributes={"owner": "commerce"})) == source_id
        assert not lineage.add_edge(Edge(upstream, downstream, "dbt"))
        assert (
            session.scalar(select(LineageNode.parent_id).where(LineageNode.node_id == input_column))
            == source_id
        )
    assert cache.get() is committed

    with Session(writer) as session, session.begin():
        lineage = LineageRepository(session)
        assert (
            lineage.upsert_node(Node(upstream, attributes={"description": "Orders"})) == source_id
        )
    current = cache.get()
    assert current.version > committed.version
    assert current.to_networkx().nodes[upstream]["attributes"] == {
        "owner": "commerce",
        "description": "Orders",
    }

    with Session(writer) as session:
        LineageRepository(session).upsert_node(Node("source.lineage_uncommitted"))
        session.rollback()
    assert cache.get() is current

    with Session(writer) as session, session.begin():
        session.execute(delete(LineageNode).where(LineageNode.node_id == upstream))
    after_delete = cache.get()
    assert after_delete.version > current.version
    after_graph = after_delete.to_networkx()
    assert upstream not in after_graph
    assert input_column not in after_graph
    assert not after_graph.has_edge(input_column, output_column)
    assert output_column in after_graph


def test_reload_sees_one_snapshot_when_a_writer_commits(
    lineage_db: tuple[Engine, LineageGraphCache], monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, cache = lineage_db
    load = repository._load_graph
    name = "source.lineage_after_version_check"

    def load_after_write(session: Session, version: int) -> LineageGraph:
        with Session(writer) as transaction, transaction.begin():
            transaction.add(LineageNode(node_id=name, kind="source", layer="source"))
        return load(session, version)

    with monkeypatch.context() as patch:
        patch.setattr(repository, "_load_graph", load_after_write)
        first = cache.get()
    assert name not in first.to_networkx()
    later = cache.get()
    assert later.version > first.version
    assert name in later.to_networkx()

    with Session(writer) as session, session.begin():
        session.execute(
            update(LineageNode)
            .where(LineageNode.node_id == name)
            .values(attributes={"owner": "sql"})
        )
    assert cache.get().to_networkx().nodes[name]["attributes"] == {"owner": "sql"}


def test_missing_endpoints_and_invalid_database_identity(
    lineage_db: tuple[Engine, LineageGraphCache],
) -> None:
    writer, cache = lineage_db
    before = cache.get()
    with Session(writer) as session:
        lineage = LineageRepository(session)
        with pytest.raises(NotFoundError, match="lineage node not found"):
            lineage.upsert_node(Node("raw.lineage_missing_parent.amount"))
        with pytest.raises(NotFoundError, match="lineage node not found"):
            lineage.add_edge(Edge("raw.lineage_missing", "staging.lineage_missing", "dbt"))

    with (
        pytest.raises(IntegrityError, match="ck_lineage_nodes_node_identity"),
        Session(writer) as session,
        session.begin(),
    ):
        session.add(LineageNode(node_id="raw.lineage_bad", kind="source", layer="source"))
    assert cache.get() is before
