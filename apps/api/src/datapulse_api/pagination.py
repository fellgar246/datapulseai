"""Keyset (cursor) pagination for list endpoints.

Lists are ordered by a unique, time-ordered key (the UUID v7 primary key), so a
cursor only needs the last key seen. Unlike offsets, keyset pages stay consistent
while rows are inserted and cost the same at any depth.
"""

import base64
import binascii
import json
import uuid
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Query
from pydantic import BaseModel
from sqlalchemy import ColumnElement, Select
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


def encode_cursor(after: uuid.UUID) -> str:
    """Return an opaque cursor pointing just after `after`."""
    raw = json.dumps({"after": str(after)}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> uuid.UUID:
    """Return the key encoded in `cursor`.

    Raises:
        InvalidInputError: If the cursor was not produced by `encode_cursor`.
    """
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        return uuid.UUID(json.loads(raw)["after"])
    except (binascii.Error, ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise InvalidInputError("invalid pagination cursor", context={"cursor": cursor}) from None


def paginate(
    session: Session,
    statement: Select[*tuple[Any, ...]],
    *,
    key: ColumnElement[uuid.UUID],
    params: PageParams,
    descending: bool = False,
) -> Page[Any]:
    """Run `statement` one page at a time, ordered by the unique column `key`.

    The statement must select `key`, and its rows must expose it under `key`'s name.
    One extra row is fetched to know whether another page exists.
    """
    if params.cursor is not None:
        after = decode_cursor(params.cursor)
        statement = statement.where(key < after if descending else key > after)
    statement = statement.order_by(key.desc() if descending else key.asc()).limit(params.limit + 1)

    rows = list(session.execute(statement).all())
    has_more = len(rows) > params.limit
    rows = rows[: params.limit]
    next_cursor = encode_cursor(getattr(rows[-1], key.key or "id")) if has_more else None
    return Page[Any](items=rows, next_cursor=next_cursor, limit=params.limit)
