"""Allow the pipeline to register incident signals and append timeline entries.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT SELECT, INSERT ON TABLE incidents, incident_events TO datapulse_pipeline")
    op.execute("GRANT UPDATE (severity, updated_at) ON TABLE incidents TO datapulse_pipeline")
    op.execute(
        "GRANT UPDATE (incident_id, updated_at) ON TABLE check_results TO datapulse_pipeline"
    )


def downgrade() -> None:
    op.execute(
        "REVOKE UPDATE (incident_id, updated_at) ON TABLE check_results FROM datapulse_pipeline"
    )
    op.execute("REVOKE UPDATE (severity, updated_at) ON TABLE incidents FROM datapulse_pipeline")
    op.execute("REVOKE SELECT, INSERT ON TABLE incidents, incident_events FROM datapulse_pipeline")
