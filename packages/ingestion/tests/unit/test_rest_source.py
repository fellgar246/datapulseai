"""Tests for `RestSource`: cursor pagination and retries, against scripted responses."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta, timezone

import httpx
import pytest
from pydantic import BaseModel

from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.interfaces import Source
from datapulse_ingestion.errors import SourceResponseError
from datapulse_ingestion.sources import RestSource

NOW = datetime(2026, 1, 6, 12, tzinfo=UTC)
BASE = "http://payments.test"

type Handler = Callable[[httpx.Request], httpx.Response]


class Payment(BaseModel):
    payment_id: str


def _page(ids: list[str], cursor: str | None) -> httpx.Response:
    data = [{"payment_id": i} for i in ids]
    return httpx.Response(
        200, json={"data": data, "next_cursor": cursor, "has_more": cursor is not None}
    )


class Script:
    """Answers requests from a list of responses (or exceptions), recording each request."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self._responses: Iterator[httpx.Response | Exception] = iter(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = next(self._responses)
        if isinstance(response, Exception):
            raise response
        return response

    @property
    def params(self) -> list[dict[str, str]]:
        return [dict(r.url.params) for r in self.requests]


@pytest.fixture
def waits() -> list[float]:
    return []


def _source(handler: Handler, waits: list[float], **kwargs: object) -> RestSource:
    client = httpx.Client(base_url=BASE, transport=httpx.MockTransport(handler))
    return RestSource(
        client,
        contract=Payment,
        sleep=waits.append,
        now=lambda: NOW,
        **kwargs,  # pyright: ignore[reportArgumentType]
    )


def _ids(source: RestSource, since: datetime | None = None) -> list[list[str]]:
    return [[r["payment_id"] for r in b.records] for b in source.extract(since, "run-1")]


@pytest.mark.unit
def test_pages_are_followed_until_there_is_no_cursor(waits: list[float]) -> None:
    script = Script(_page(["a", "b"], "c1"), _page(["c"], "c2"), _page(["d"], None))
    source = _source(script, waits, page_size=2)

    batches = list(source.extract(datetime(2026, 1, 5, tzinfo=UTC), "run-1"))

    assert [b.batch_id for b in batches] == ["run-1-00000", "run-1-00001", "run-1-00002"]
    assert [[r["payment_id"] for r in b.records] for b in batches] == [["a", "b"], ["c"], ["d"]]
    assert all(b.source == "payments" and b.extracted_at == NOW for b in batches)
    since = "2026-01-05T00:00:00+00:00"
    assert script.params == [
        {"limit": "2", "since": since},
        {"limit": "2", "since": since, "cursor": "c1"},
        {"limit": "2", "since": since, "cursor": "c2"},
    ]
    assert {r.url.path for r in script.requests} == {"/payments"}
    assert waits == []


@pytest.mark.unit
def test_without_since_everything_is_listed_and_empty_pages_yield_nothing(
    waits: list[float],
) -> None:
    script = Script(_page([], None))

    assert _ids(_source(script, waits)) == []
    assert script.params == [{"limit": "100"}]


@pytest.mark.unit
def test_server_errors_are_retried_with_exponential_backoff(waits: list[float]) -> None:
    script = Script(
        httpx.Response(503),
        httpx.Response(500),
        _page(["a"], "c1"),
        httpx.Response(502),
        _page(["b"], None),
    )

    assert _ids(_source(script, waits)) == [["a"], ["b"]]
    assert waits == [0.5, 1.0, 0.5]
    assert script.params[3] == script.params[4]  # the failed page is asked for again


@pytest.mark.unit
def test_transport_errors_are_retried(waits: list[float]) -> None:
    script = Script(httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), _page(["a"], None))

    assert _ids(_source(script, waits, backoff=0.1)) == [["a"]]
    assert waits == [0.1, 0.2]


@pytest.mark.unit
def test_retry_after_replaces_the_computed_wait_within_the_cap(waits: list[float]) -> None:
    script = Script(
        httpx.Response(503, headers={"Retry-After": "7"}),
        httpx.Response(503, headers={"Retry-After": "120"}),
        httpx.Response(503, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
        _page(["a"], None),
    )

    assert _ids(_source(script, waits, max_backoff=60)) == [["a"]]
    assert waits == [7.0, 60.0, 2.0]


@pytest.mark.unit
def test_giving_up_after_three_retries(waits: list[float]) -> None:
    script = Script(*[httpx.Response(503)] * 4)

    with pytest.raises(DependencyUnavailableError, match="failed 4 time") as raised:
        _ids(_source(script, waits))

    assert len(script.requests) == 4
    assert waits == [0.5, 1.0, 2.0]
    assert raised.value.context["failure"] == "HTTP 503"


@pytest.mark.unit
def test_no_retries_means_one_attempt(waits: list[float]) -> None:
    script = Script(httpx.ConnectError("refused"))

    with pytest.raises(DependencyUnavailableError, match="ConnectError"):
        _ids(_source(script, waits, max_retries=0))
    assert waits == []


@pytest.mark.unit
@pytest.mark.parametrize("status", [400, 401, 404, 422])
def test_client_errors_are_not_retried(waits: list[float], status: int) -> None:
    script = Script(httpx.Response(status, json={"detail": "nope"}))

    with pytest.raises(SourceResponseError, match=f"HTTP {status}") as raised:
        _ids(_source(script, waits))

    assert raised.value.context["status"] == status
    assert waits == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>maintenance</html>"),
        httpx.Response(200, json={"items": []}),
        httpx.Response(200, json={"data": [1, 2], "next_cursor": None}),
        httpx.Response(200, json=[]),
    ],
)
def test_bodies_that_are_not_pages_are_rejected(
    waits: list[float], response: httpx.Response
) -> None:
    with pytest.raises(SourceResponseError, match="not a page"):
        _ids(_source(Script(response), waits))


@pytest.mark.unit
def test_a_repeated_cursor_stops_the_extraction(waits: list[float]) -> None:
    script = Script(_page(["a"], "c1"), _page(["b"], "c1"))

    with pytest.raises(SourceResponseError, match="same cursor"):
        _ids(_source(script, waits))


@pytest.mark.unit
def test_a_client_built_from_a_url_is_used_and_closed(
    waits: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    script = Script(_page(["a"], None))
    built: list[httpx.Client] = []

    class RecordingClient(httpx.Client):
        def __init__(self, **kwargs: object) -> None:
            super().__init__(transport=httpx.MockTransport(script), **kwargs)  # pyright: ignore[reportArgumentType]
            built.append(self)

    monkeypatch.setattr(httpx, "Client", RecordingClient)
    source = RestSource(f"{BASE}/v1", "payments/", contract=Payment, timeout=3, sleep=waits.append)

    assert _ids(source) == [["a"]]
    assert str(script.requests[0].url).startswith(f"{BASE}/v1/payments?")
    [instance] = built
    assert instance.is_closed
    assert instance.timeout.read == 3


@pytest.mark.unit
def test_a_client_passed_in_stays_open(waits: list[float]) -> None:
    client = httpx.Client(base_url=BASE, transport=httpx.MockTransport(Script(_page([], None))))

    list(RestSource(client, contract=Payment).extract(None, "run-1"))

    assert not client.is_closed


@pytest.mark.unit
def test_settings_and_interface(waits: list[float]) -> None:
    source = _source(Script(), waits, name="provider_payments")

    assert isinstance(source, Source)
    assert source.contract() is Payment
    assert source.name == "provider_payments"
    assert RestSource(BASE, "/v2/refunds", contract=Payment).name == "refunds"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"page_size": 0}, "page_size"),
        ({"max_retries": -1}, "max_retries"),
        ({"backoff": -1.0}, "backoff"),
        ({"max_backoff": -1.0}, "backoff"),
        ({"timeout": 0.0}, "timeout"),
    ],
)
def test_invalid_settings_are_rejected(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        RestSource(BASE, contract=Payment, **kwargs)  # pyright: ignore[reportArgumentType]


@pytest.mark.unit
def test_since_must_have_a_time_zone(waits: list[float]) -> None:
    source = _source(Script(), waits)

    with pytest.raises(ValueError, match="timezone-aware"):
        _ids(source, datetime(2026, 1, 5))
    offset = datetime(2026, 1, 5, tzinfo=timezone(timedelta(hours=-6)))
    script = Script(_page([], None))
    _ids(_source(script, waits), offset)
    assert script.params[0]["since"] == "2026-01-05T00:00:00-06:00"
