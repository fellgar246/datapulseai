"""Incremental extraction from a paginated REST API.

`RestSource` pages through an endpoint that lists records in a stable order with
cursor pagination, like the ShopFlow payments API:

    GET <path>?since=<timestamp>&cursor=<cursor>&limit=<n>
    -> {"data": [...], "next_cursor": "..." | null, "has_more": true | false}

The first request sends `since` (when given) and `limit`; each later one also
sends the `next_cursor` of the previous page, until a page has no `next_cursor`.
Every non-empty page becomes one `RecordBatch`, named `<batch_id>-<page>` with
the page counted from 0, so repeating an extraction gives the same IDs.

Transient failures are retried: 5xx responses and transport errors (refused
connections, timeouts) wait `backoff`, then twice that, and so on, at most
`max_retries` times, before `DependencyUnavailableError` is raised. A numeric
`Retry-After` header replaces the computed wait. Either wait is capped at
`max_backoff`. A 4xx response or a body that is not a page raises
`SourceResponseError` at once, since retrying cannot fix it.

Records stay as the API returns them (decimals as strings, timestamps as ISO 8601
text); converting them is the data contract's job.
"""

import time
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ValidationError

from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.interfaces import RecordBatch
from datapulse_core.logging import get_logger
from datapulse_ingestion.errors import SourceResponseError
from datapulse_ingestion.sources._common import Now, part_id, utc_now

__all__ = ["DEFAULT_PAGE_SIZE", "DEFAULT_TIMEOUT", "RestSource"]

DEFAULT_PAGE_SIZE = 100
DEFAULT_TIMEOUT = 10.0
"""Seconds to wait for each request, connection included."""


class _HttpResponse(Protocol):
    @property
    def content(self) -> bytes: ...
    @property
    def is_success(self) -> bool: ...
    @property
    def status_code(self) -> int: ...
    @property
    def headers(self) -> Mapping[str, str]: ...


class _HttpClient(Protocol):
    def get(self, url: str, *, params: Any = None) -> _HttpResponse: ...


_logger = get_logger(__name__)


class _Page(BaseModel):
    data: list[dict[str, Any]]
    next_cursor: str | None = None


class RestSource:
    """Extracts the records of a cursor-paginated REST endpoint changed since a watermark.

    Args:
        api: Base URL of the API, or an `httpx.Client` to send the requests with.
            A client passed in is left open; one built from a URL lives for one
            extraction.
        path: Path of the listing endpoint.
        contract: The model every extracted record must satisfy.
        name: Source name recorded on each batch; defaults to the last segment of
            `path`.
        page_size: Records asked for per page (`limit`).
        max_retries: Retries of a failed request before giving up.
        backoff: Seconds before the first retry; each later retry waits twice as long.
        max_backoff: Longest wait between two attempts.
        timeout: Seconds allowed per request when the client is built from a URL.
        sleep: Function that waits; tests replace it.
        now: Clock for `RecordBatch.extracted_at`.
    """

    def __init__(
        self,
        api: str | _HttpClient,
        path: str = "/payments",
        *,
        contract: type[BaseModel],
        name: str | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
        max_retries: int = 3,
        backoff: float = 0.5,
        max_backoff: float = 30.0,
        timeout: float = DEFAULT_TIMEOUT,
        sleep: Callable[[float], None] = time.sleep,
        now: Now = utc_now,
    ) -> None:
        problems = [
            message
            for failed, message in (
                (page_size < 1, f"page_size must be at least 1, got {page_size}"),
                (max_retries < 0, f"max_retries cannot be negative, got {max_retries}"),
                (backoff < 0 or max_backoff < 0, "backoff and max_backoff cannot be negative"),
                (timeout <= 0, f"timeout must be positive, got {timeout}"),
            )
            if failed
        ]
        if problems:
            raise ValueError("; ".join(problems))
        self._api = api
        self.path = "/" + path.strip("/")
        self.name = name or self.path.rsplit("/", 1)[-1]
        self.page_size = page_size
        self.max_retries = max_retries
        self.backoff = backoff
        self.max_backoff = max_backoff
        self.timeout = timeout
        self._contract = contract
        self._sleep = sleep
        self._now = now

    def contract(self) -> type[BaseModel]:
        return self._contract

    def extract(self, since: datetime | None, batch_id: str) -> Iterator[RecordBatch]:
        """Yield every page of records updated after `since` (all records when `None`).

        Raises:
            ValueError: If `since` has no time zone.
            DependencyUnavailableError: If a request still fails after the retries.
            SourceResponseError: If the API rejects a request or returns something
                that is not a page.
        """
        if since is not None and since.utcoffset() is None:
            raise ValueError("since must be timezone-aware")
        base: dict[str, str | int] = {"limit": self.page_size}
        if since is not None:
            base["since"] = since.isoformat()
        with self._client() as client:
            cursor: str | None = None
            page_number = 0
            while True:
                params = base if cursor is None else {**base, "cursor": cursor}
                page = self._get_page(client, params)
                if page.data:
                    yield RecordBatch(
                        source=self.name,
                        batch_id=part_id(batch_id, page_number),
                        records=page.data,
                        extracted_at=self._now(),
                    )
                if page.next_cursor is None:
                    return
                if page.next_cursor == cursor:
                    raise SourceResponseError(
                        f"the {self.name} API returned the same cursor twice",
                        context={"source": self.name, "path": self.path},
                    )
                cursor = page.next_cursor
                page_number += 1

    @contextmanager
    def _client(self) -> Generator[_HttpClient]:
        if not isinstance(self._api, str):
            yield self._api
            return
        with httpx.Client(base_url=self._api, timeout=self.timeout) as client:
            yield client

    def _get_page(self, client: _HttpClient, params: dict[str, str | int]) -> _Page:
        response = self._get(client, params)
        try:
            return _Page.model_validate_json(response.content)
        except ValidationError:
            raise SourceResponseError(
                f"the {self.name} API returned a body that is not a page",
                context={"source": self.name, "path": self.path},
            ) from None

    def _get(self, client: _HttpClient, params: dict[str, str | int]) -> _HttpResponse:
        attempt = 0
        while True:
            retry_after: float | None = None
            try:
                response = client.get(self.path, params=params)
            except httpx.TransportError as exc:
                failure = type(exc).__name__
            else:
                if response.is_success:
                    return response
                if response.status_code < 500:
                    raise SourceResponseError(
                        f"the {self.name} API rejected the request with "
                        f"HTTP {response.status_code}",
                        context={
                            "source": self.name,
                            "path": self.path,
                            "status": response.status_code,
                        },
                    )
                failure = f"HTTP {response.status_code}"
                retry_after = _retry_after(response)
            if attempt >= self.max_retries:
                raise DependencyUnavailableError(
                    f"the {self.name} API failed {attempt + 1} time(s); last failure: {failure}",
                    context={"source": self.name, "path": self.path, "failure": failure},
                )
            wait = retry_after if retry_after is not None else self.backoff * 2**attempt
            delay = min(self.max_backoff, wait)
            _logger.warning(
                "source_request_retry",
                source=self.name,
                failure=failure,
                attempt=attempt + 1,
                delay_s=delay,
            )
            self._sleep(delay)
            attempt += 1


def _retry_after(response: _HttpResponse) -> float | None:
    """Return the `Retry-After` header in seconds when it is a number."""
    try:
        seconds = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if seconds >= 0 else None
