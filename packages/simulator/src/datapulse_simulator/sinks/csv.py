"""CSV sink: the ShopFlow product catalog export.

Each simulated day the catalog system exports a full snapshot of the products to
`<landing_dir>/products/<YYYY-MM-DD>.csv`. Writing the same day again replaces
that day's file. The file is written to a temporary name first and then renamed,
so a reader never sees a partial file.

Values are written as text: decimals as-is, booleans as `true`/`false`, nulls as
empty fields and timestamps in ISO 8601 with their UTC offset. The header lists
the columns in entity order, and `updated_at` is included for incremental
processing. `write_products_rows()` writes rows that a fault may have reshaped;
its header follows the rows instead of the entity.
"""

import csv
import os
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import astuple
from datetime import date, datetime
from pathlib import Path
from typing import Any

from datapulse_simulator.entities import Product, column_names

__all__ = [
    "PRODUCTS_DIR",
    "clear_products",
    "products_csv_path",
    "write_products_csv",
    "write_products_rows",
]

PRODUCTS_DIR = "products"


def products_csv_path(landing_dir: str | Path, day: date) -> Path:
    """Return where the product snapshot of `day` is written."""
    return Path(landing_dir) / PRODUCTS_DIR / f"{day.isoformat()}.csv"


def write_products_csv(products: Sequence[Product], landing_dir: str | Path, day: date) -> Path:
    """Write the product snapshot of `day` and return its path."""
    rows = ([_format(value) for value in astuple(p)] for p in products)
    return _write(products_csv_path(landing_dir, day), column_names(Product), rows)


def write_products_rows(
    rows: Sequence[Mapping[str, Any]], landing_dir: str | Path, day: date
) -> Path:
    """Write raw product `rows` as the snapshot of `day` and return its path.

    The header lists every column the rows carry, in order of first appearance;
    with no rows it is the entity's header.
    """
    columns = list(dict.fromkeys(name for row in rows for name in row)) or list(
        column_names(Product)
    )
    lines = ([_format(row.get(c)) for c in columns] for row in rows)
    return _write(products_csv_path(landing_dir, day), columns, lines)


def clear_products(landing_dir: str | Path) -> int:
    """Delete every product snapshot in `landing_dir` and return how many there were."""
    files = list((Path(landing_dir) / PRODUCTS_DIR).glob("*.csv"))
    for path in files:
        path.unlink()
    return len(files)


def _write(target: Path, header: Sequence[str], rows: Iterable[Sequence[str]]) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.stem}.", dir=target.parent)
    try:
        with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)
        Path(temporary).replace(target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target


def _format(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)
