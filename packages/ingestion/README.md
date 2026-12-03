# datapulse-ingestion

Moves data from the ShopFlow sources into the `raw` layer. Every connector implements the `Source` protocol of `datapulse_core.interfaces`: `extract(since, batch_id)` yields `RecordBatch`es, and `contract()` returns the Pydantic model the records must satisfy.

Connectors read the simulated sources the way they would read real ones: through Postgres as the `datapulse_pipeline` role, through files in the landing directory, and through HTTP. They never import simulator code, and an import contract in `pyproject.toml` enforces that.

## Batches

One `extract()` call can yield several batches. Each is named after the caller's batch ID followed by what identifies the part (`run-7-00000`, `run-7-00001`, ...), so repeating an extraction gives the same IDs and loading can be idempotent by batch ID.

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

## Public API

| Module | What it provides |
|---|---|
| `datapulse_ingestion.sources` | `PostgresSource`, `CsvSource`, the `ProcessedMarkers` protocol and `FileMarkerStore` |
