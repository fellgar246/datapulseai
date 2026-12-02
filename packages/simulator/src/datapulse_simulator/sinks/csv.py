"""CSV sink: the ShopFlow product catalog export.

Each simulated day the catalog system exports a full snapshot of the products to
`<landing_dir>/products/<YYYY-MM-DD>.csv`. Writing the same day again replaces
that day's file. The file is written to a temporary name first and then renamed,
so a reader never sees a partial file.

Values are written as text: decimals as-is, booleans as `true`/`false` and
timestamps in ISO 8601 with their UTC offset. The header lists the columns in
entity order, and `updated_at` is included for incremental processing.
"""

import csv
import os
import tempfile
from collections.abc import Sequence
from dataclasses import astuple
from datetime import date, datetime
from pathlib import Path

from datapulse_simulator.entities import Product, column_names

__all__ = ["PRODUCTS_DIR", "products_csv_path", "write_products_csv"]

PRODUCTS_DIR = "products"


def products_csv_path(landing_dir: str | Path, day: date) -> Path:
    """Return where the product snapshot of `day` is written."""
    return Path(landing_dir) / PRODUCTS_DIR / f"{day.isoformat()}.csv"


def write_products_csv(products: Sequence[Product], landing_dir: str | Path, day: date) -> Path:
    """Write the product snapshot of `day` and return its path."""
    target = products_csv_path(landing_dir, day)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.stem}.", dir=target.parent)
    try:
        with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(column_names(Product))
            writer.writerows([_format(value) for value in astuple(p)] for p in products)
        Path(temporary).replace(target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target


def _format(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)
