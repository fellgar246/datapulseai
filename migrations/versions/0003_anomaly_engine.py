"""Track anomaly episodes and allow the pipeline to persist them.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("anomalies", sa.Column("last_seen_tick", sa.Integer(), nullable=True))
    op.execute(
        "UPDATE anomalies SET last_seen_tick = pipeline_runs.tick "
        "FROM pipeline_runs WHERE anomalies.last_run_id = pipeline_runs.id"
    )
    op.create_index(
        "ix_anomalies_dataset_id_last_run_id", "anomalies", ["dataset_id", "last_run_id"]
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE anomalies TO datapulse_pipeline")


def downgrade() -> None:
    op.execute("REVOKE SELECT, INSERT, UPDATE ON TABLE anomalies FROM datapulse_pipeline")
    op.drop_index("ix_anomalies_dataset_id_last_run_id", table_name="anomalies")
    op.drop_column("anomalies", "last_seen_tick")
