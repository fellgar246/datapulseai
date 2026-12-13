"""Integration tests for `search_knowledge` tool and RCA citation verification."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_agents.rca.verify import verify_hypothesis
from datapulse_agents.tools import AgentTools
from datapulse_agents.tools.knowledge import SearchKnowledgeOutput
from datapulse_core.db.session import create_session_factory
from datapulse_core.db.tables import Document
from datapulse_core.ids import new_id
from datapulse_core.interfaces import ToolCall
from datapulse_core.models import Citation, EvidenceItem, EvidenceKind, RootCauseHypothesis
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_rag.embeddings import LocalEmbeddingProvider
from datapulse_rag.indexer import DocumentIndexer, DocumentInput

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


def test_search_knowledge_tool_and_db_citation_verification(
    api_engine: Engine, agent_engine: Engine, tmp_path: Path
) -> None:
    embedder = LocalEmbeddingProvider()
    indexer = DocumentIndexer(embedder)

    with Session(api_engine) as session:
        session.execute(delete(Document))
        indexer.index_document(
            session,
            DocumentInput(
                source_path="knowledge/runbooks/schema_change.md",
                doc_type="runbook",
                dataset_node_id="raw.orders",
                content=(
                    "# Schema Change Runbook\n\n"
                    "## Symptoms\n\n"
                    "Upstream renames `amount` to `amount_cents`, causing NULLs in staging.\n"
                ),
            ),
        )
        session.commit()

    db_path = tmp_path / "knowledge.duckdb"
    with DuckDBWarehouse(db_path):
        pass

    tools = AgentTools(
        create_session_factory(agent_engine),
        AgentSqlReader(lambda: DuckDBWarehouse(db_path, read_only=True)),
        embedder=embedder,
    )
    raw_out = tools.invoke(
        ToolCall(
            id="call_kb_1",
            name="search_knowledge",
            arguments={"query": "amount_cents", "limit": 3, "doc_types": ["runbook"]},
        )
    )
    assert isinstance(raw_out, SearchKnowledgeOutput)
    assert len(raw_out.hits) >= 1
    hit = raw_out.hits[0]
    assert hit.source_path == "knowledge/runbooks/schema_change.md"

    observed: dict[str, tuple[EvidenceKind, str]] = {
        "lin_1": ("lineage", "edges"),
        "call_kb_1": ("knowledge", "hits"),
    }
    valid_hyp = RootCauseHypothesis(
        root_node="source.orders",
        category="schema_change",
        explanation="Matched schema change runbook.",
        evidence=[
            EvidenceItem(
                kind="lineage",
                summary="raw.orders -> staging.stg_orders",
                tool_call_id="lin_1",
            ),
            EvidenceItem(
                kind="knowledge",
                summary="Runbook documents amount_cents rename.",
                tool_call_id="call_kb_1",
                citation=Citation(
                    document_id=hit.document_id,
                    chunk_id=hit.chunk_id,
                    title=hit.title,
                ),
            ),
        ],
        confidence=0.9,
    )
    ok = verify_hypothesis(valid_hyp, tools, observed=observed)
    assert ok.accepted is True
    assert [e.valid for e in ok.hypothesis.evidence] == [True, True]

    fake_hyp = valid_hyp.model_copy(
        update={
            "evidence": [
                valid_hyp.evidence[0],
                EvidenceItem(
                    kind="knowledge",
                    summary="Points to a chunk that does not exist.",
                    tool_call_id="call_kb_1",
                    citation=Citation(
                        document_id=hit.document_id,
                        chunk_id=new_id(),
                        title=hit.title,
                    ),
                ),
            ]
        }
    )
    bad = verify_hypothesis(fake_hyp, tools, observed=observed)
    assert bad.accepted is False
    assert bad.reason == "insufficient_valid_evidence"
    assert [e.valid for e in bad.hypothesis.evidence] == [True, False]
