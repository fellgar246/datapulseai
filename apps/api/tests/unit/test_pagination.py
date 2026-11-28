"""Tests for cursor pagination."""

import uuid

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Column, MetaData, String, Table, Uuid, create_engine, select
from sqlalchemy.orm import Session

from datapulse_api.pagination import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    Page,
    PageParams,
    decode_cursor,
    encode_cursor,
    page_params,
    paginate,
)
from datapulse_core.errors import InvalidInputError
from datapulse_core.ids import new_id

pytestmark = pytest.mark.unit

metadata = MetaData()
items = Table("items", metadata, Column("id", Uuid, primary_key=True), Column("name", String))


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    session = Session(engine)
    session.execute(items.insert(), [{"id": new_id(), "name": f"item-{i}"} for i in range(7)])
    session.commit()
    return session


def _names(session: Session, params: PageParams, *, descending: bool = False) -> Page[str]:
    page = paginate(
        session,
        select(items.c.id, items.c.name),
        key=items.c.id,
        params=params,
        descending=descending,
    )
    return Page(
        items=[row.name for row in page.items], next_cursor=page.next_cursor, limit=page.limit
    )


def test_walks_every_row_once_in_key_order(session: Session) -> None:
    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = _names(session, PageParams(cursor=cursor, limit=3))
        seen.extend(page.items)
        pages += 1
        cursor = page.next_cursor
        if cursor is None:
            break

    assert seen == [f"item-{i}" for i in range(7)]
    assert pages == 3


def test_descending_order_returns_newest_first(session: Session) -> None:
    first = _names(session, PageParams(limit=2), descending=True)
    second = _names(session, PageParams(cursor=first.next_cursor, limit=2), descending=True)

    assert first.items == ["item-6", "item-5"]
    assert second.items == ["item-4", "item-3"]


def test_last_page_has_no_cursor(session: Session) -> None:
    page = _names(session, PageParams(limit=7))

    assert len(page.items) == 7
    assert page.next_cursor is None


def test_page_params_enforce_the_maximum_limit() -> None:
    assert PageParams().limit == DEFAULT_LIMIT
    assert PageParams(limit=MAX_LIMIT).limit == 200
    with pytest.raises(InvalidInputError, match="200"):
        PageParams(limit=MAX_LIMIT + 1)
    with pytest.raises(InvalidInputError):
        PageParams(limit=0)


def test_cursors_round_trip_and_reject_tampering() -> None:
    value = uuid.uuid4()

    assert decode_cursor(encode_cursor(value)) == value
    with pytest.raises(InvalidInputError, match="cursor"):
        decode_cursor("not-a-cursor")
    with pytest.raises(InvalidInputError, match="cursor"):
        decode_cursor(encode_cursor(value)[:-4])


def test_query_parameters_are_validated_by_the_dependency() -> None:
    app = FastAPI()

    @app.get("/things")
    def things(params: PageParams = Depends(page_params)) -> dict[str, object]:  # noqa: B008
        return {"cursor": params.cursor, "limit": params.limit}

    client = TestClient(app)

    assert client.get("/things").json() == {"cursor": None, "limit": DEFAULT_LIMIT}
    assert client.get("/things", params={"limit": 200}).json()["limit"] == 200
    assert client.get("/things", params={"limit": 201}).status_code == 422
