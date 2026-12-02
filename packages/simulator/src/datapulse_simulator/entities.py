"""ShopFlow source entities.

These dataclasses describe rows as the fictional ShopFlow systems publish them,
before any ingestion or transformation. Field names are the source column names.

Columns that hold personal data carry the `PII` field metadata; `pii_columns()` reads
the tags so publishers and catalogs can mark those columns without keeping a
separate list in sync.
"""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Literal, get_args

__all__ = [
    "CHANNELS",
    "COUNTRIES",
    "PAYMENT_METHODS",
    "PII",
    "PII_METADATA_KEY",
    "PRODUCT_CATEGORIES",
    "Channel",
    "Country",
    "Customer",
    "Order",
    "OrderStatus",
    "Payment",
    "PaymentMethod",
    "PaymentStatus",
    "Product",
    "ProductCategory",
    "column_names",
    "fingerprint",
    "pii_columns",
]

PII_METADATA_KEY = "pii"

Country = Literal["US", "MX", "BR", "GB", "DE", "ES"]
"""ISO 3166-1 alpha-2 codes of the countries where ShopFlow sells."""

ProductCategory = Literal["electronics", "home", "apparel", "beauty", "sports", "books"]

Channel = Literal["web", "mobile_app", "marketplace"]
"""Where an order was placed."""

OrderStatus = Literal["placed", "cancelled"]
"""`cancelled` orders are the ones whose payment failed."""

PaymentMethod = Literal["card", "paypal", "bank_transfer", "gift_card"]

PaymentStatus = Literal["captured", "failed"]

COUNTRIES: tuple[Country, ...] = get_args(Country)
PRODUCT_CATEGORIES: tuple[ProductCategory, ...] = get_args(ProductCategory)
CHANNELS: tuple[Channel, ...] = get_args(Channel)
PAYMENT_METHODS: tuple[PaymentMethod, ...] = get_args(PaymentMethod)


PII = MappingProxyType({PII_METADATA_KEY: True})
"""Field metadata for columns that hold personally identifiable information."""


@dataclass(frozen=True, slots=True)
class Customer:
    """A registered ShopFlow customer (published to the Postgres source)."""

    customer_id: int
    full_name: str = field(metadata=PII)
    email: str = field(metadata=PII)
    phone: str = field(metadata=PII)
    country: Country
    city: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Product:
    """A catalog item (published to the CSV source). Prices are in USD."""

    product_id: int
    sku: str
    name: str
    category: ProductCategory
    price: Decimal
    is_active: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Order:
    """A single-item order (published to the Postgres source).

    `country` is the customer's country. `amount` is `quantity` times the unit price,
    in `currency` (an ISO 4217 code; the healthy source always reports USD).
    """

    order_id: int
    customer_id: int
    product_id: int
    quantity: int
    amount: Decimal
    currency: str
    country: Country
    channel: Channel
    status: OrderStatus
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Payment:
    """The payment attempt for an order (published by the payments REST API)."""

    payment_id: str
    order_id: int
    amount: Decimal
    currency: str
    method: PaymentMethod
    status: PaymentStatus
    created_at: datetime
    updated_at: datetime


def column_names(entity: type[Any]) -> tuple[str, ...]:
    """Return the source column names of an entity class, in declaration order."""
    return tuple(f.name for f in fields(entity))


def pii_columns(entity: type[Any]) -> tuple[str, ...]:
    """Return the columns of an entity class that are tagged as PII."""
    return tuple(f.name for f in fields(entity) if f.metadata.get(PII_METADATA_KEY, False))


def fingerprint(records: Iterable[Any]) -> str:
    """Return a SHA-256 digest of entity records that is stable across processes.

    Records are serialised as canonical JSON (sorted keys, `str()` for datetimes and
    decimals), so the digest only changes when the data does.
    """
    digest = hashlib.sha256()
    for record in records:
        line = json.dumps(asdict(record), sort_keys=True, default=str, separators=(",", ":"))
        digest.update(line.encode())
        digest.update(b"\n")
    return digest.hexdigest()
