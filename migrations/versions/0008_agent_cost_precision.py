"""Preserve fractional token costs across recorded steps.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("agent_runs", "agent_steps"):
        op.alter_column(table, "cost_usd", existing_type=sa.Numeric(12, 6), type_=sa.Numeric())


def downgrade() -> None:
    for table in ("agent_runs", "agent_steps"):
        op.alter_column(table, "cost_usd", existing_type=sa.Numeric(), type_=sa.Numeric(12, 6))
