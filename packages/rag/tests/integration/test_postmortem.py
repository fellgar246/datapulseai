"""Integration tests for automatic postmortem generation and knowledge indexing."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from datapulse_core.db.tables import Document, Incident, IncidentEvent, RemediationPlan
from datapulse_core.errors import InvalidInputError, NotFoundError
from datapulse_core.ids import new_id
from datapulse_core.testing.postgres import Database
from datapulse_rag.chunker import chunk_markdown
from datapulse_rag.embeddings import LocalEmbeddingProvider
from datapulse_rag.indexer import DocumentIndexer
from datapulse_rag.postmortem import generate_and_index_postmortem
from datapulse_rag.search import HybridSearch

pytestmark = pytest.mark.integration


@pytest.fixture
def api_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def agent_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_agent")
    try:
        yield engine
    finally:
        engine.dispose()


def test_postmortem_generates_required_sections_indexes_and_is_searchable(
    api_engine: Engine, agent_engine: Engine, tmp_path: Path
) -> None:
    embedder = LocalEmbeddingProvider()
    indexer = DocumentIndexer(embedder)
    detected = datetime(2026, 2, 12, 10, 0, tzinfo=UTC)
    resolved = detected + timedelta(minutes=18)

    with Session(api_engine) as session:
        session.execute(delete(Document))
        incident = Incident(
            title="Amount column renamed to amount_cents in raw.orders",
            status="resolved",
            severity="critical",
            candidate_root_node="source.orders",
            root_cause_category="schema_change",
            hypothesis={
                "root_node": "source.orders",
                "category": "schema_change",
                "explanation": "Upstream producer renamed amount to amount_cents without notice.",
                "confidence": 0.93,
                "evidence": [
                    {"kind": "change", "summary": "schema_diffs recorded amount -> amount_cents"},
                    {"kind": "query", "summary": "100% NULL amount rows after tick 30"},
                ],
            },
            detected_at=detected,
            resolved_at=resolved,
        )
        session.add(incident)
        session.flush()
        session.add_all(
            [
                IncidentEvent(
                    incident_id=incident.id,
                    actor_type="system",
                    actor="pipeline",
                    event_type="incident.opened",
                    to_status="open",
                ),
                IncidentEvent(
                    incident_id=incident.id,
                    actor_type="human",
                    actor="oncall@shopflow.test",
                    event_type="incident.status_changed",
                    from_status="investigating",
                    to_status="resolved",
                ),
                RemediationPlan(
                    incident_id=incident.id,
                    action="sql_patch",
                    target_nodes=["staging.stg_orders", "marts.daily_revenue"],
                    statements=["COALESCE(amount, amount_cents / 100.0)"],
                    rollback=["SELECT amount"],
                    risk="medium",
                    requires_approvers=1,
                    rationale="Restore staging order amounts from amount_cents and rebuild marts.",
                    status="executed",
                    executed_at=resolved,
                ),
            ]
        )
        session.commit()
        incident_id = incident.id

    out_dir = tmp_path / "postmortems"
    with Session(api_engine) as session:
        pm = generate_and_index_postmortem(session, indexer, incident_id, output_dir=out_dir)
        session.commit()

        assert pm.file_path is not None
        assert pm.file_path.exists()
        assert pm.index_result.status == "created"
        assert pm.index_result.chunk_count >= 6

        chunks = chunk_markdown(pm.markdown, doc_type="postmortem")
        headings = {c.heading_path[1] for c in chunks if len(c.heading_path) >= 2}
        assert {
            "Summary",
            "Timeline",
            "Root Cause",
            "Remediation",
            "Impact (Blast Radius)",
            "Preventive Actions",
        }.issubset(headings)
        assert "staging.stg_orders" in pm.markdown
        assert "marts.daily_revenue" in pm.markdown

        # Re-generating an unchanged postmortem is idempotent.
        pm_again = generate_and_index_postmortem(session, indexer, incident_id, output_dir=out_dir)
        session.commit()
        assert pm_again.index_result.status == "unchanged"

        doc = session.get_one(Document, pm.index_result.document_id)
        assert doc.doc_type == "postmortem"
        assert doc.incident_id == incident_id

    searcher = HybridSearch(embedder)
    with Session(agent_engine) as session:
        hits = searcher.search(session, "amount_cents sql_patch", limit=3, doc_types=["postmortem"])
        assert hits
        assert hits[0].doc_type == "postmortem"
        assert hits[0].document_id == pm.index_result.document_id


def test_postmortem_rejects_missing_or_unresolved_incidents(api_engine: Engine) -> None:
    indexer = DocumentIndexer(LocalEmbeddingProvider())
    with Session(api_engine) as session:
        with pytest.raises(NotFoundError):
            generate_and_index_postmortem(session, indexer, new_id())

        open_inc = Incident(
            title="Unresolved incident",
            status="open",
            severity="high",
            detected_at=datetime.now(UTC),
        )
        session.add(open_inc)
        session.flush()
        with pytest.raises(InvalidInputError, match="resolved"):
            generate_and_index_postmortem(session, indexer, open_inc.id)
