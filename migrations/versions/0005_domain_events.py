"""Store domain events for delivery outside application transactions.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "domain_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dedupe_key", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "name IN ('pipeline_run.completed', 'check.failed', 'anomaly.detected', "
            "'incident.opened', 'incident.status_changed', 'plan.proposed', 'plan.approved', "
            "'plan.rejected', 'plan.executed')",
            name=op.f("ck_domain_events_name"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_domain_events")),
        sa.UniqueConstraint("dedupe_key", name=op.f("uq_domain_events_dedupe_key")),
    )
    op.create_index(
        op.f("ix_domain_events_occurred_at_id"),
        "domain_events",
        ["occurred_at", "id"],
        postgresql_where=sa.text("dispatched_at IS NULL"),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE domain_events TO datapulse_api")
    op.execute("GRANT SELECT, INSERT ON TABLE domain_events TO datapulse_pipeline")
    op.execute(
        "GRANT UPDATE (dispatched_at, updated_at) ON TABLE domain_events TO datapulse_pipeline"
    )


def downgrade() -> None:
    op.drop_table("domain_events")
