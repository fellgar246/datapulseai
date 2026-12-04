# datapulse-ingestion

Moves data from the ShopFlow sources into the `raw` layer. Every connector implements the `Source` protocol of `datapulse_core.interfaces`: `extract(since, batch_id)` yields `RecordBatch`es, and `contract()` returns the Pydantic model the records must satisfy.

Connectors read the simulated sources the way they would read real ones: through Postgres as the `datapulse_pipeline` role, through files in the landing directory, and through the payments API over HTTP. They never import simulator code, and an import contract in `pyproject.toml` enforces that.

## Batches

One `extract()` call can yield several batches. Each is named after the caller's batch ID followed by what identifies the part (`run-7-00000`, `run-7-00001`, ...), so repeating an extraction gives the same IDs and loading can be idempotent by batch ID.

## Loading and backfilling raw

Pass a writable `DuckDBWarehouse` to `RawWriter`. It replaces each batch in one transaction, adds new source columns as they arrive and records `_ingested_at`, `_batch_id`, `_source`, `_schema_hash` and `_partition_date` on every row. The schema hash describes the source columns in that batch. The partition date is the UTC calendar date of `created_at`. Both source timestamps are stored as DuckDB timestamps with time zone so `max(updated_at)` compares instants.

```python
from datapulse_ingestion.backfill import Backfiller
from datapulse_ingestion.writer import RawWriter

writer = RawWriter(warehouse)
since = writer.watermark("orders", orders.name)
for batch in orders.extract(since=since, batch_id="run-7"):
    writer.write("orders", batch)

backfiller = Backfiller(writer, {"orders": orders, "products": products})
backfiller.backfill("orders", day, country="MX")
```

Read the watermark at the start of a new incremental run. When replaying a run, reuse its original `since` and batch ID. Backfills read the requested partition from Postgres with SQL filters and filter REST records and all available CSV files in Python. CSV backfills replay files independently of the processed markers. Successful backfills replace the entire selected partition, including when the source has no matching rows. Country filtering is available for orders and customers.

## Postgres

`PostgresSource` extracts the rows of one table whose cursor column (`updated_at` by default) is later than the `since` watermark, or every row when `since` is `None`. Rows come in batches ordered by the cursor and then the primary key, and each batch continues after the last row of the previous one, so rows that share a timestamp are never skipped or repeated. Each batch is a short query of its own, which keeps no transaction open while the caller loads a batch.

Columns are read as they are when each batch runs, so a column the source adds or renames reaches the raw layer. Rows whose cursor is null are not extracted, and a row committed with a cursor older than the watermark is not seen, as with any watermark.

```python
from datapulse_ingestion.sources import PostgresSource

orders = PostgresSource(pipeline_engine, "shopflow_src.orders", contract=OrderContract)
for batch in orders.extract(since=watermark, batch_id="run-7"):
    load(batch)
```

## CSV landing files

`CsvSource` reads the `*.csv` files of one directory, such as `<landing_dir>/products`, in name order. Each file is read once: after the caller has handled the file's last batch, a processed marker records the file name and the SHA-256 of its content. A file replaced with different content is read again; an identical copy is not. The default `FileMarkerStore` keeps one JSON marker per file in `<directory>/.processed`; any object that implements the `ProcessedMarkers` protocol can replace it.

A run that fails in the middle of a file leaves it unmarked, so the next run reads the whole file again (at-least-once delivery). Values stay as text, with empty fields as `None`; converting them is the data contract's job. Each file is a full export, so `since` is ignored.

## REST APIs

`RestSource` pages through an endpoint with cursor pagination, such as the ShopFlow payments API (`GET /payments?since&cursor&limit`, answering `{"data": [...], "next_cursor": ...}`). It sends `since` and `limit` first, then the `next_cursor` of each page until a page has none, and yields one batch per non-empty page.

Transient failures are retried: 5xx responses and transport errors (refused connections, timeouts) wait 0.5 s, 1 s and 2 s by default, at most 3 retries, and then raise `DependencyUnavailableError`. A numeric `Retry-After` header replaces the computed wait, and every wait is capped at `max_backoff`. A 4xx response, a body that is not a page, or a cursor that repeats raises `SourceResponseError` at once, since retrying would not help. Records stay as the API returns them; decimals and timestamps are strings until the data contract converts them.

```python
from datapulse_ingestion.sources import RestSource

payments = RestSource("http://localhost:8100", "/payments", contract=PaymentContract)
for batch in payments.extract(since=watermark, batch_id="run-7"):
    load(batch)
```

Pass an `httpx.Client` instead of a URL to control timeouts, headers or transports; the source leaves a client passed in open.

## Public API

| Module | What it provides |
|---|---|
| `datapulse_ingestion.sources` | `PostgresSource`, `CsvSource`, `RestSource`, the `ProcessedMarkers` protocol and `FileMarkerStore` |
| `datapulse_ingestion.writer` | `RawWriter`, batch replacement and raw watermarks |
| `datapulse_ingestion.backfill` | `Backfiller`, partition replacement from a configured source |
| `datapulse_ingestion.errors` | `SourceResponseError`, raised when a source answers with something unusable |
