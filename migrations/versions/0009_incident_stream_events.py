"""Add durable per-incident SSE stream event log for committed publication ordering.

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "incident_stream_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("incident_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "payload",
            JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source IN ('incident_event', 'agent_step')",
            name=op.f("ck_incident_stream_events_source"),
        ),
        sa.CheckConstraint(
            "event_type IN ('incident.status_changed', 'agent.step', 'agent.hypothesis', "
            "'plan.proposed', 'plan.executed')",
            name=op.f("ck_incident_stream_events_event_type"),
        ),
        sa.CheckConstraint("seq > 0", name=op.f("ck_incident_stream_events_positive_seq")),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_incident_stream_events_incident_id_incidents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_incident_stream_events")),
        sa.UniqueConstraint(
            "incident_id", "seq", name=op.f("uq_incident_stream_events_incident_id_seq")
        ),
        sa.UniqueConstraint(
            "source", "source_id", name=op.f("uq_incident_stream_events_source_source_id")
        ),
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE incident_stream_events TO datapulse_api"
    )


def downgrade() -> None:
    op.drop_table("incident_stream_events")
