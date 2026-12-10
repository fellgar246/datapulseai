"""Integration tests for the metadata store schema, migrations and role privileges."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from datapulse_core.db.base import Base
from datapulse_core.db.tables import EMBEDDING_DIM, Dataset, DocChunk, Document, Incident
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration

PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")
RW: set[str] = set(PRIVILEGES)
R: set[str] = {"SELECT"}

# Expected privileges per role, written independently of the migration on purpose.
EXPECTED: dict[str, dict[str, set[str]]] = {
    "datapulse_api": {
        **{table: RW for table in Base.metadata.tables if table != "audit_log"},
        "audit_log": {"SELECT", "INSERT"},
        "lineage_graph_version": R,
    },
    "datapulse_agent": dict.fromkeys(
        (
            "datasets",
            "dataset_columns",
            "lineage_nodes",
            "lineage_edges",
            "lineage_graph_version",
            "pipeline_runs",
            "profiles",
            "quality_rules",
            "check_results",
            "anomalies",
            "incidents",
            "incident_events",
            "documents",
            "doc_chunks",
        ),
        R,
    ),
    "datapulse_executor": {
        "remediation_plans": {"SELECT", "UPDATE"},
        "approvals": R,
        "quality_rules": R,
        "datasets": R,
        "audit_log": {"SELECT", "INSERT"},
    },
    "datapulse_pipeline": {
        "anomalies": {"SELECT", "INSERT", "UPDATE"},
        "pipeline_runs": {"SELECT", "INSERT", "UPDATE"},
        "profiles": {"SELECT", "INSERT"},
        "check_results": {"SELECT", "INSERT"},
        "domain_events": {"SELECT", "INSERT"},
        "incidents": {"SELECT", "INSERT"},
        "incident_events": {"SELECT", "INSERT"},
        "lineage_nodes": RW,
        "lineage_edges": RW,
        "lineage_graph_version": R,
        "datasets": {"SELECT", "INSERT"},
        "dataset_columns": R,
        "quality_rules": {"SELECT", "INSERT"},
    },
}


@pytest.fixture
def admin(migrated: Database) -> Iterator[Engine]:
    engine = create_engine(migrated.admin_url)
    yield engine
    engine.dispose()


def _public_tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names(schema="public")) - {"alembic_version"}


def test_upgrade_creates_every_table_and_the_vector_extension(admin: Engine) -> None:
    assert _public_tables(admin) == set(Base.metadata.tables)
    with admin.connect() as connection:
        assert connection.scalar(text("select 1 from pg_extension where extname = 'vector'"))


def test_models_match_the_migrated_schema(admin: Engine) -> None:
    with admin.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_server_default": True})
        assert compare_metadata(context, Base.metadata) == []


def test_downgrade_removes_every_table_and_upgrade_restores_it(migrated: Database) -> None:
    config = migrated.alembic_config()
    engine = create_engine(migrated.admin_url)
    try:
        command.downgrade(config, "base")
        assert _public_tables(engine) == set()

        command.upgrade(config, "head")
        assert _public_tables(engine) == set(Base.metadata.tables)
    finally:
        engine.dispose()


@pytest.mark.parametrize("role", sorted(EXPECTED))
def test_role_privileges_match_the_expected_matrix(admin: Engine, role: str) -> None:
    query = text("select has_table_privilege(:role, :table, :privilege)")
    actual: dict[str, set[str]] = {}
    with admin.connect() as connection:
        for table in Base.metadata.tables:
            granted = {
                privilege
                for privilege in PRIVILEGES
                if connection.scalar(query, {"role": role, "table": table, "privilege": privilege})
            }
            if granted:
                actual[table] = granted

    assert actual == EXPECTED[role]


@pytest.mark.parametrize(
    ("table", "writable"),
    [
        ("check_results", {"incident_id", "updated_at"}),
        ("incidents", {"candidate_root_node", "severity", "updated_at"}),
    ],
)
def test_pipeline_can_only_update_columns_used_to_group_incident_signals(
    admin: Engine, table: str, writable: set[str]
) -> None:
    query = text("select has_column_privilege('datapulse_pipeline', :table, :column, 'UPDATE')")
    with admin.connect() as connection:
        actual = {
            column.name
            for column in Base.metadata.tables[table].columns
            if connection.scalar(query, {"table": table, "column": column.name})
        }
    assert actual == writable


@pytest.mark.parametrize("table", ["users", "audit_log"])
def test_agent_cannot_read_users_or_the_audit_log(migrated: Database, table: str) -> None:
    engine = migrated.engine_for("datapulse_agent")
    try:
        with engine.connect() as connection, pytest.raises(ProgrammingError, match="permission"):
            connection.execute(text(f"select * from {table}"))
    finally:
        engine.dispose()


def test_agent_sessions_are_read_only(migrated: Database) -> None:
    engine = migrated.engine_for("datapulse_agent")
    try:
        with engine.connect() as connection:
            assert connection.scalar(text("show default_transaction_read_only")) == "on"
            assert connection.scalar(text("select count(*) from incidents")) is not None
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "statement", ["update audit_log set action = 'x'", "delete from audit_log"]
)
def test_api_cannot_rewrite_the_audit_log(migrated: Database, statement: str) -> None:
    engine = migrated.engine_for("datapulse_api")
    try:
        with engine.connect() as connection, pytest.raises(ProgrammingError, match="permission"):
            connection.execute(text(statement))
    finally:
        engine.dispose()


def test_api_role_round_trips_orm_objects(migrated: Database) -> None:
    engine = migrated.engine_for("datapulse_api")
    embedding = [0.0] * EMBEDDING_DIM
    embedding[0] = 1.0
    try:
        with Session(engine, expire_on_commit=False) as session:
            dataset = Dataset(node_id="staging.stg_orders_it", layer="staging", name="stg_orders")
            incident = Incident(
                title="Null explosion in customer_id",
                severity="critical",
                detected_at=datetime.now(UTC),
            )
            document = Document(
                source_path="knowledge/runbooks/nulls-it.md",
                title="Null spikes",
                doc_type="runbook",
                content_hash="abc",
            )
            session.add_all([dataset, incident, document])
            session.flush()
            chunk = DocChunk(
                document_id=document.id,
                position=0,
                content="Null values in customer identifiers",
                content_hash="def",
                embedding=embedding,
            )
            session.add(chunk)
            session.commit()

        with Session(engine) as session:
            stored_incident = session.get_one(Incident, incident.id)
            stored_chunk = session.get_one(DocChunk, chunk.id)

            assert incident.id.version == 7
            assert stored_incident.number >= 1
            assert stored_incident.status == "open"
            assert stored_incident.created_at.tzinfo is not None
            assert stored_chunk.embedding == embedding
            assert stored_chunk.search_vector is not None
            assert "custom" in stored_chunk.search_vector
            nearest = session.scalar(
                select(DocChunk.id).order_by(
                    text("embedding <=> CAST(:query AS vector)").bindparams(
                        query="[" + ",".join(str(value) for value in embedding) + "]"
                    )
                )
            )
            assert nearest == chunk.id

            session.delete(stored_chunk)
            session.execute(text("delete from documents where id = :id"), {"id": document.id})
            session.delete(stored_incident)
            session.execute(text("delete from datasets where id = :id"), {"id": dataset.id})
            session.commit()
    finally:
        engine.dispose()


def test_check_constraints_reject_unknown_values(migrated: Database) -> None:
    engine = migrated.engine_for("datapulse_api")
    incident = Incident(
        title="bad", severity="low", status="exploded", detected_at=datetime.now(UTC)
    )
    try:
        with Session(engine) as session:
            session.add(incident)
            with pytest.raises(IntegrityError, match="ck_incidents_status"):
                session.commit()
    finally:
        engine.dispose()
