"""Alembic environment for the metadata store.

Migrations run as the database owner through `DATAPULSE_DB_MIGRATION_URL` (read
from the environment or `.env`). Callers such as tests can override it by setting
`sqlalchemy.url` on the Alembic config.
"""

import warnings

from alembic import context
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import pool

from datapulse_core.db import tables  # noqa: F401  (registers every table on the metadata)
from datapulse_core.db.base import Base
from datapulse_core.db.session import create_db_engine

# pgvector columns reflect as an unknown type; the model defines them explicitly.
warnings.filterwarnings("ignore", message="Did not recognize type 'vector'")

config = context.config
target_metadata = Base.metadata


class MigrationSettings(BaseSettings):
    """Connection used only for schema changes."""

    model_config = SettingsConfigDict(
        env_prefix="DATAPULSE_", env_file=".env", env_ignore_empty=True, extra="ignore"
    )

    db_migration_url: SecretStr


def _database_url() -> str:
    override = config.get_main_option("sqlalchemy.url")
    if override:
        return override
    return MigrationSettings().db_migration_url.get_secret_value()  # pyright: ignore[reportCallIssue]


def run_migrations_offline() -> None:
    """Emit the migration SQL to stdout instead of applying it (`alembic upgrade --sql`)."""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Apply migrations over a live connection, all in one transaction."""
    engine = create_db_engine(_database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_server_default=True,
            transaction_per_migration=False,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
