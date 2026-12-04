"""Track ShopFlow runs and allow the pipeline to register its datasets and rules.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_runs", sa.Column("duration_ms", sa.Float(), nullable=True))
    op.add_column(
        "pipeline_runs",
        sa.Column("completion_pending", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "ix_pipeline_runs_pending_completion",
        "pipeline_runs",
        ["id"],
        postgresql_where=sa.text("completion_pending"),
    )
    op.drop_constraint(op.f("ck_quality_rules_origin"), "quality_rules", type_="check")
    op.create_check_constraint(
        op.f("ck_quality_rules_origin"),
        "quality_rules",
        "origin IN ('yaml', 'dbt', 'suggested', 'contract')",
    )
    op.execute("GRANT INSERT ON TABLE datasets, quality_rules TO datapulse_pipeline")


def downgrade() -> None:
    op.execute("REVOKE INSERT ON TABLE datasets, quality_rules FROM datapulse_pipeline")
    op.drop_constraint(op.f("ck_quality_rules_origin"), "quality_rules", type_="check")
    op.execute("UPDATE quality_rules SET origin = 'yaml' WHERE origin = 'contract'")
    op.create_check_constraint(
        op.f("ck_quality_rules_origin"), "quality_rules", "origin IN ('yaml', 'dbt', 'suggested')"
    )
    op.drop_index("ix_pipeline_runs_pending_completion", table_name="pipeline_runs")
    op.drop_column("pipeline_runs", "completion_pending")
    op.drop_column("pipeline_runs", "duration_ms")
