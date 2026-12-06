"""Engine and session helpers for the metadata store.

Each component connects with its own least-privilege role, so callers build one
engine per connection URL (for example `settings.db_url` for the API or
`settings.db_agent_url` for agents) and share it for the life of the process.
"""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

__all__ = ["create_db_engine", "create_session_factory", "lock_dataset", "session_scope"]


def create_db_engine(url: SecretStr | str, **engine_options: Any) -> Engine:
    """Create an engine for `url` with defaults suited to long-running services.

    Connections are checked before use (`pool_pre_ping`) so a restarted database
    does not surface as errors on the first queries.
    """
    raw_url = url.get_secret_value() if isinstance(url, SecretStr) else url
    options: dict[str, Any] = {"pool_pre_ping": True, **engine_options}
    return create_engine(raw_url, **options)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Return a session factory bound to `engine`.

    Objects stay usable after commit (`expire_on_commit=False`) so they can be
    returned from a unit of work without triggering lazy reloads.
    """
    return sessionmaker(bind=engine, expire_on_commit=False)


def lock_dataset(session: Session, dataset_id: UUID) -> None:
    """Serialize changes for one dataset until the current transaction finishes."""
    lock_key = f"datapulse.profiling:{dataset_id}"
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0))))


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Generator[Session]:
    """Run a unit of work: commit on success, roll back on error, always close."""
    session = factory()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
