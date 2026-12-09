"""Resync column dependencies without disturbing other sources of provenance."""

import pytest
from sqlalchemy.orm import Session

from datapulse_core.db.session import create_session_factory
from datapulse_core.testing.postgres import Database
from datapulse_lineage.graph import Edge
from datapulse_lineage.ingest.column_lineage import ColumnLineage, import_column_lineage
from datapulse_lineage.repository import LineageGraphCache, LineageRepository


@pytest.mark.integration
def test_reanalyzing_a_column_refreshes_only_its_sqlglot_edges(migrated: Database) -> None:
    writer = migrated.engine_for("datapulse_pipeline")
    reader = migrated.engine_for("datapulse_agent")
    cache = LineageGraphCache(create_session_factory(reader))
    old = "staging.column_lineage_fixture.amount"
    new = "staging.column_lineage_fixture.amount_usd"
    target = "marts.column_lineage_fixture.revenue"
    other = "marts.other_column_lineage_fixture.revenue"
    try:
        with Session(writer) as session, session.begin():
            import_column_lineage(
                session,
                ColumnLineage(
                    (target, other),
                    (Edge(old, target, "sqlglot"), Edge(old, other, "sqlglot")),
                ),
            )
            LineageRepository(session).add_edge(Edge(old, target, "dbt"))
        initial = cache.get()
        revised = ColumnLineage((target,), (Edge(new, target, "sqlglot"),))
        with Session(writer) as session, session.begin():
            import_column_lineage(session, revised)

        updated = cache.get()
        assert updated.version > initial.version
        graph = updated.to_networkx()
        assert graph.has_edge(new, target, "sqlglot")
        assert not graph.has_edge(old, target, "sqlglot")
        assert graph.has_edge(old, other, "sqlglot")
        assert graph.has_edge(old, target, "dbt")
        with Session(writer) as session, session.begin():
            import_column_lineage(session, revised)
        assert cache.get() is updated
    finally:
        reader.dispose()
        writer.dispose()
