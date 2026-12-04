"""Transactional loading of source batches into the DuckDB raw layer."""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time
from typing import Any

from datapulse_core.errors import InvalidInputError, NotFoundError
from datapulse_core.interfaces import RecordBatch, TableRef, TransactionalWarehouse, Warehouse
from datapulse_core.schema import schema_hash
from datapulse_ingestion.contracts.validation import ContractReport, RejectedRecord
from datapulse_ingestion.sources._common import Now, utc_now

__all__ = ["RawWriteResult", "RawWriter"]

_CONTROL_COLUMNS = {
    "_ingested_at": "TIMESTAMPTZ",
    "_batch_id": "VARCHAR",
    "_source": "VARCHAR",
    "_schema_hash": "VARCHAR",
    "_partition_date": "DATE",
}
_NULL_TYPE = '"NULL"'
_SIGNED_INTEGERS = {"TINYINT", "SMALLINT", "INTEGER", "BIGINT"}


@dataclass(frozen=True, slots=True)
class RawWriteResult:
    rows_written: int
    schema_hash: str | None


class RawWriter:
    """Loads batches and derives incremental watermarks from the rows in raw."""

    def __init__(self, warehouse: TransactionalWarehouse, *, now: Now = utc_now) -> None:
        self._warehouse = warehouse
        self._now = now

    def write(self, dataset: str, batch: RecordBatch) -> int:
        """Replace the rows of `batch.batch_id` with this batch and return the count inserted."""
        return self.write_batches(dataset, (batch,)).rows_written

    def write_batches(
        self,
        dataset: str,
        batches: Iterable[RecordBatch],
        *,
        contract: ContractReport | None = None,
    ) -> RawWriteResult:
        """Replace batches atomically, reporting the count and the last nonempty batch's hash.

        Use this to load all pages of an incremental extraction together. If a page fails,
        the preceding pages cannot advance the watermark and hide rows with equal timestamps.
        """
        table = _raw_table(dataset)
        rows_written = 0
        digest: str | None = None
        with self._warehouse.transaction() as session:
            columns = _columns(session, table)
            schema, target = _location(session, table)
            for batch in batches:
                if contract is not None:
                    batch, rejected = contract.validate(batch)
                    if rejected:
                        _write_quarantine(
                            session, _quarantine_table(table), batch, contract.run_id, rejected
                        )
                if columns:
                    session.execute(
                        f"delete from {target} where _batch_id = $batch_id",
                        {"batch_id": batch.batch_id},
                    )
                if batch.records:
                    digest = _insert(session, schema, target, columns, batch, self._now())
                    rows_written += len(batch.records)
        return RawWriteResult(rows_written, digest)

    def watermark(self, dataset: str, source: str | None = None) -> datetime | None:
        """Return the latest timestamp loaded or quarantined for the source."""
        table = _raw_table(dataset)
        latest = max(
            (
                cursor
                for relation in (table, _quarantine_table(table))
                if (cursor := _watermark(self._warehouse, relation, source)) is not None
            ),
            default=None,
        )
        return latest.astimezone(UTC) if latest is not None else None

    def latest_schema_hash(self, dataset: str, source: str) -> str | None:
        """Return the last batch hash when a run has no new rows to describe."""
        table = _raw_table(dataset)
        if "_schema_hash" not in _columns(self._warehouse, table):
            return None
        _, target = _location(self._warehouse, table)
        rows = self._warehouse.query(
            f"""
            select _schema_hash from {target} where _source = $source
            order by _ingested_at desc, _batch_id desc limit 1
            """,
            {"source": source},
        ).rows
        digest: str | None = rows[0][0] if rows else None
        return digest

    def replace_partition(
        self, dataset: str, day: date, batches: Iterable[RecordBatch], *, country: str | None = None
    ) -> int:
        """Read the batches fully, then replace only the chosen date and country."""
        if type(day) is not date:
            raise InvalidInputError("the partition date must be a date")
        table = _raw_table(dataset)
        selected: list[RecordBatch] = []
        for batch in batches:
            records = [
                row
                for row in batch.records
                if _partition_date(row) == day
                and (country is None or row.get("country") == country)
            ]
            if records:
                selected.append(replace(batch, records=records))

        with self._warehouse.transaction() as session:
            columns = _columns(session, table)
            schema, target = _location(session, table)
            if columns and (country is None or "country" in columns):
                predicate = "_partition_date = $day"
                params: dict[str, Any] = {"day": day}
                if country is not None:
                    predicate += " and country = $country"
                    params["country"] = country
                session.execute(f"delete from {target} where {predicate}", params)
            ingested_at = self._now()
            for batch in selected:
                _insert(session, schema, target, columns, batch, ingested_at)
        return sum(len(batch.records) for batch in selected)


def _raw_table(dataset: str) -> TableRef:
    try:
        return TableRef("raw", dataset.lower())
    except ValueError as exc:
        raise InvalidInputError(str(exc), context={"dataset": dataset}) from None


def _quarantine_table(table: TableRef) -> TableRef:
    return TableRef(table.schema, f"{table.name}_quarantine")


def _watermark(warehouse: Warehouse, table: TableRef, source: str | None) -> datetime | None:
    if "updated_at" not in _columns(warehouse, table):
        return None
    _, target = _location(warehouse, table)
    latest: datetime | None = warehouse.query(
        f"select max(updated_at) from {target} where $source is null or _source = $source",
        {"source": source},
    ).rows[0][0]
    return latest


def _write_quarantine(
    session: Warehouse,
    table: TableRef,
    batch: RecordBatch,
    run_id: str,
    rejected: list[RejectedRecord],
) -> None:
    schema, target = _location(session, table)
    session.execute(f"create schema if not exists {schema}")
    session.execute(
        f"""
        create table if not exists {target} (
            _source varchar, _batch_id varchar, row_number bigint, external_run_id varchar,
            updated_at timestamptz, record json, error json,
            primary key (_source, _batch_id, row_number)
        )
        """
    )
    session.execute(
        f"""
        insert into {target}
        select $source, $batch_id, unnest($row_numbers), $run_id,
               try_cast(unnest($updated_at) as timestamptz),
               cast(unnest($records) as json), cast(unnest($errors) as json)
        on conflict do nothing
        """,
        {
            "source": batch.source,
            "batch_id": batch.batch_id,
            "run_id": run_id,
            "row_numbers": [item.row_number for item in rejected],
            "updated_at": [str(item.record.get("updated_at") or "") for item in rejected],
            "records": [json.dumps(dict(item.record), default=str) for item in rejected],
            "errors": [json.dumps(item.errors) for item in rejected],
        },
    )


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _location(session: Warehouse, table: TableRef) -> tuple[str, str]:
    # Qualify the catalog too, since DuckDB can open a database called raw.duckdb.
    catalog = _quote(str(session.query("select current_database()").rows[0][0]))
    schema = f"{catalog}.{_quote(table.schema)}"
    return schema, f"{schema}.{_quote(table.name)}"


def _columns(session: Warehouse, table: TableRef) -> dict[str, str]:
    try:
        return {column.name.lower(): column.data_type for column in session.get_schema(table)}
    except NotFoundError:
        return {}


def _timestamp(value: object, column: str) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            value = None
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, time.min)
    if not isinstance(value, datetime):
        raise InvalidInputError(f"{column} must be an ISO 8601 date or timestamp")
    return value.replace(tzinfo=UTC) if value.utcoffset() is None else value


def _partition_date(row: Mapping[str, Any]) -> date:
    return _timestamp(row.get("created_at"), "created_at").astimezone(UTC).date()


def _batch_values(batch: RecordBatch) -> tuple[str, dict[str, Any]]:
    names = dict.fromkeys(name for row in batch.records for name in row)
    seen = set(_CONTROL_COLUMNS)
    expressions: list[str] = []
    params: dict[str, Any] = {}
    for index, name in enumerate(names):
        if not name or "\0" in name or name.lower() in seen:
            raise InvalidInputError(f"invalid or reserved source column {name!r}")
        seen.add(name.lower())
        param = f"c{index}"
        values = [row.get(name) for row in batch.records]
        expression = f"unnest(${param})"
        if name in {"created_at", "updated_at"}:
            values = [_timestamp(v, name) if v is not None else None for v in values]
            expression = f"cast({expression} as timestamptz)"
        params[param] = values
        expressions.append(f"{expression} as {_quote(name)}")
    return ", ".join(expressions), params


def _decimal_scale(data_type: str) -> int:
    return int(data_type.removesuffix(")").split(",")[1])


def _storage_type(data_type: str, existing: str | None) -> str:
    if data_type == _NULL_TYPE:
        return existing or "VARIANT"
    if data_type in _SIGNED_INTEGERS:
        return "BIGINT"
    if data_type.startswith("DECIMAL("):
        scale = _decimal_scale(data_type)
        if existing and existing.startswith("DECIMAL("):
            scale = max(scale, _decimal_scale(existing))
        return f"DECIMAL(38,{scale})"
    return data_type


def _insert(
    session: Warehouse,
    schema: str,
    target: str,
    existing: dict[str, str],
    batch: RecordBatch,
    ingested_at: datetime,
) -> str:
    partitions = [_partition_date(row) for row in batch.records]
    expressions, params = _batch_values(batch)
    input_types = session.query(f"describe select {expressions}", params).rows
    incoming = {
        name: _storage_type(data_type, existing.get(name.lower()))
        for name, data_type, *_ in input_types
    }
    digest = schema_hash(
        (name, "DECIMAL" if kind.startswith("DECIMAL(") else kind)
        for name, kind in incoming.items()
    )
    if not existing:
        session.execute(f"create schema if not exists {schema}")
        table_columns = incoming | _CONTROL_COLUMNS
        definitions = ", ".join(
            f"{_quote(name)} {data_type}" for name, data_type in table_columns.items()
        )
        session.execute(f"create table {target} ({definitions})")
        existing.update((name.lower(), data_type) for name, data_type in table_columns.items())
    else:
        for name, data_type in incoming.items():
            previous = existing.get(name.lower())
            if previous is None:
                session.execute(f"alter table {target} add column {_quote(name)} {data_type}")
            elif previous != data_type and (
                previous == "VARIANT"
                or (previous.startswith("DECIMAL(") and data_type.startswith("DECIMAL("))
            ):
                session.execute(
                    f"alter table {target} alter column {_quote(name)} type {data_type}"
                )
            else:
                continue
            existing[name.lower()] = data_type

    names = ", ".join(_quote(name) for name in (*incoming, *_CONTROL_COLUMNS))
    session.execute(
        f"insert into {target} ({names}) select {expressions}, "
        "$ingested_at, $batch_id, $source, $digest, unnest($partitions)",
        {
            **params,
            "ingested_at": ingested_at,
            "batch_id": batch.batch_id,
            "source": batch.source,
            "digest": digest,
            "partitions": partitions,
        },
    )
    return digest
