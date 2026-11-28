"""Tests for engine and session helpers, using in-memory SQLite."""

import pytest
from pydantic import SecretStr
from sqlalchemy import Column, Engine, Integer, MetaData, Table, func, select
from sqlalchemy.orm import Session, sessionmaker

from datapulse_core.db.session import create_db_engine, create_session_factory, session_scope

metadata = MetaData()
items = Table("items", metadata, Column("id", Integer, primary_key=True))


def _factory() -> tuple[Engine, sessionmaker[Session]]:
    engine = create_db_engine(SecretStr("sqlite+pysqlite:///:memory:"))
    metadata.create_all(engine)
    return engine, create_session_factory(engine)


@pytest.mark.unit
def test_engine_accepts_plain_and_secret_urls() -> None:
    plain = create_db_engine("sqlite+pysqlite:///:memory:")
    secret = create_db_engine(SecretStr("sqlite+pysqlite:///:memory:"))

    assert plain.url.drivername == secret.url.drivername == "sqlite+pysqlite"
    assert plain.pool._pre_ping  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.unit
def test_session_scope_commits_on_success() -> None:
    engine, factory = _factory()

    with session_scope(factory) as session:
        session.execute(items.insert().values(id=1))

    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(items)) == 1


@pytest.mark.unit
def test_session_scope_rolls_back_on_error() -> None:
    engine, factory = _factory()

    def insert_then_fail() -> None:
        with session_scope(factory) as session:
            session.execute(items.insert().values(id=1))
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        insert_then_fail()

    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(items)) == 0
