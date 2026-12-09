"""Version persisted lineage for cache invalidation across processes.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

_TABLES = ("lineage_nodes", "lineage_edges")
_SINGLETON = "019af000-0000-7000-8000-000000000001"


def upgrade() -> None:
    op.create_check_constraint(
        op.f("ck_lineage_nodes_node_identity"),
        "lineage_nodes",
        "node_id ~ '^(source|raw|staging|marts)[.][a-z_][a-z0-9_]*([.][a-z_][a-z0-9_]*)?$' "
        "AND layer = split_part(node_id, '.', 1) "
        "AND kind = CASE WHEN split_part(node_id, '.', 3) <> '' THEN 'column' "
        "WHEN layer = 'source' THEN 'source' ELSE 'table' END",
    )
    op.create_table(
        "lineage_graph_version",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("version", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lineage_graph_version")),
        sa.CheckConstraint(
            f"id = '{_SINGLETON}'::uuid", name=op.f("ck_lineage_graph_version_singleton")
        ),
    )
    op.execute(f"INSERT INTO lineage_graph_version (id) VALUES ('{_SINGLETON}')")
    op.execute(
        "GRANT SELECT ON TABLE lineage_graph_version TO datapulse_api, datapulse_agent, datapulse_pipeline"
    )
    op.execute(
        """
        CREATE FUNCTION public.track_lineage_version() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF TG_WHEN = 'BEFORE' THEN
                -- Serialize writers before they lock individual nodes or edges.
                PERFORM 1 FROM public.lineage_graph_version FOR UPDATE;
            ELSE
                UPDATE public.lineage_graph_version
                SET version = version + 1, updated_at = clock_timestamp();
            END IF;
            RETURN NULL;
        END;
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.track_lineage_version() FROM PUBLIC")
    for table in _TABLES:
        op.execute(
            f"CREATE TRIGGER lock_lineage_version BEFORE INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION public.track_lineage_version()"
        )
        op.execute(
            f"CREATE TRIGGER advance_lineage_version AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION public.track_lineage_version()"
        )
        op.execute(
            f"CREATE TRIGGER truncate_lineage_version AFTER TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION public.track_lineage_version()"
        )


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"DROP TRIGGER truncate_lineage_version ON {table}")
        op.execute(f"DROP TRIGGER advance_lineage_version ON {table}")
        op.execute(f"DROP TRIGGER lock_lineage_version ON {table}")
    op.execute("DROP FUNCTION public.track_lineage_version()")
    op.drop_table("lineage_graph_version")
    op.drop_constraint(op.f("ck_lineage_nodes_node_identity"), "lineage_nodes", type_="check")
