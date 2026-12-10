"""Let the pipeline promote the candidate root when an upstream signal arrives.

Revision ID: 0007
Revises: 0006
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT UPDATE (candidate_root_node) ON TABLE incidents TO datapulse_pipeline")


def downgrade() -> None:
    op.execute("REVOKE UPDATE (candidate_root_node) ON TABLE incidents FROM datapulse_pipeline")
