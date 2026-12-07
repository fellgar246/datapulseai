"""Keyset (cursor) pagination for list endpoints.

Lists can be ordered by their UUID v7 primary key or by a timestamp with the
primary key as the tie-breaker. The cursor records the last position seen.
"""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any

from fastapi import Query
from pydantic import BaseModel
from sqlalchemy import ColumnElement, Select, tuple_
from sqlalchemy.orm import Session

from datapulse_core.errors import InvalidInputError

__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "Page",
    "PageParams",
    "decode_cursor",
    "encode_cursor",
    "page_params",
    "paginate",
]

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


class Page[T](BaseModel):
    """One page of results; pass `next_cursor` back as `cursor` to get the next one."""

    items: list[T]
    next_cursor: str | None
    limit: int

    def map[U](self, project: Callable[[T], U]) -> Page[U]:
        return Page[U](
            items=[project(item) for item in self.items],
            next_cursor=self.next_cursor,
            limit=self.limit,
        )


@dataclass(frozen=True, slots=True)
class PageParams:
    """Validated pagination input."""

    cursor: str | None = None
    limit: int = DEFAULT_LIMIT

    def __post_init__(self) -> None:
        if not 1 <= self.limit <= MAX_LIMIT:
            raise InvalidInputError(
                f"limit must be between 1 and {MAX_LIMIT}", context={"limit": self.limit}
            )


def page_params(
    cursor: Annotated[
        str | None, Query(description="Cursor returned by the previous page.")
    ] = None,
    limit: Annotated[
        int, Query(ge=1, le=MAX_LIMIT, description=f"Page size, at most {MAX_LIMIT}.")
    ] = DEFAULT_LIMIT,
) -> PageParams:
    """FastAPI dependency that reads `cursor` and `limit` from the query string."""
    return PageParams(cursor=cursor, limit=limit)


def encode_cursor(after: uuid.UUID, *, timestamp: datetime | None = None) -> str:
    """Return an opaque cursor pointing just after `after`."""
    value = {"after": str(after)}
    if timestamp is not None:
        value["timestamp"] = timestamp.isoformat()
    raw = json.dumps(value, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> uuid.UUID:
    """Return the key encoded in `cursor`.

    Raises:
        InvalidInputError: If the cursor was not produced by `encode_cursor`.
    """
    return _decode_cursor(cursor, dated=False)[0]


def _decode_cursor(cursor: str, *, dated: bool) -> tuple[uuid.UUID, datetime | None]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        value = json.loads(raw)
        after = uuid.UUID(value["after"])
        timestamp = datetime.fromisoformat(value["timestamp"]) if dated else None
        if timestamp is not None and timestamp.utcoffset() is None:
            raise ValueError("missing time zone")
        return after, timestamp
    except (binascii.Error, ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise InvalidInputError("invalid pagination cursor", context={"cursor": cursor}) from None


def paginate(
    session: Session,
    statement: Select[*tuple[Any, ...]],
    *,
    key: ColumnElement[uuid.UUID],
    params: PageParams,
    descending: bool = False,
    timestamp: ColumnElement[datetime] | None = None,
) -> Page[Any]:
    """Run `statement` one page at a time, ordered by the unique column `key`.

    Select `key` and any `timestamp` as named columns. A timestamp sorts first,
    with the unique key breaking ties.
    One extra row is fetched to know whether another page exists.
    """
    if params.cursor is not None:
        after, after_time = _decode_cursor(params.cursor, dated=timestamp is not None)
        if timestamp is None:
            statement = statement.where(key < after if descending else key > after)
        else:
            pair = tuple_(timestamp, key)
            boundary = (after_time, after)
            statement = statement.where(pair < boundary if descending else pair > boundary)
    order = (key,) if timestamp is None else (timestamp, key)
    statement = statement.order_by(
        *(column.desc() if descending else column.asc() for column in order)
    ).limit(params.limit + 1)

    rows = list(session.execute(statement).all())
    has_more = len(rows) > params.limit
    rows = rows[: params.limit]
    next_cursor = None
    if has_more:
        last = rows[-1]
        next_cursor = encode_cursor(
            getattr(last, key.key or "id"),
            timestamp=getattr(last, timestamp.key or "timestamp")
            if timestamp is not None
            else None,
        )
    return Page[Any](items=rows, next_cursor=next_cursor, limit=params.limit)
