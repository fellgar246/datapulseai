"""Connection helpers for integration tests that run against a real Postgres.

The repository's root `conftest.py` provides a session-wide `database` fixture of
type `Database`: a disposable container bootstrapped with
`infra/docker/postgres/init.sql`, or an existing database given by
`DATAPULSE_TEST_POSTGRES_URL`. Test modules import `Database` from here to annotate
that fixture.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from alembic.config import Config
from sqlalchemy import Engine, create_engine, make_url

__all__ = ["Database"]


@dataclass(frozen=True)
class Database:
    """Connection URLs for the admin user and every application role.

    Attributes:
        admin_url: URL of the superuser that owns the database.
        role_passwords: Password of each application role, by role name.
        alembic_ini: Path of the `alembic.ini` used to migrate this database.
    """

    admin_url: str
    role_passwords: Mapping[str, str] = field(default_factory=dict[str, str])
    alembic_ini: Path = Path("alembic.ini")

    def url_for(self, role: str) -> str:
        """Return a connection URL that logs in as `role`."""
        url = make_url(self.admin_url).set(username=role, password=self.role_passwords[role])
        return url.render_as_string(hide_password=False)

    def engine_for(self, role: str) -> Engine:
        """Return a new engine that logs in as `role`; the caller disposes of it."""
        return create_engine(self.url_for(role))

    def admin_engine(self) -> Engine:
        """Return a new superuser engine; the caller disposes of it."""
        return create_engine(self.admin_url)

    def alembic_config(self) -> Config:
        """Return an Alembic configuration that migrates this database."""
        config = Config(str(self.alembic_ini))
        config.set_main_option("sqlalchemy.url", self.admin_url.replace("%", "%%"))
        return config
