"""Product catalog generator.

Names combine a style with a category-specific item, and prices are drawn
log-uniformly from the category's range so cheap items are more common than
expensive ones. Prices end in .99, as in most retail catalogs.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from datapulse_core.errors import InvalidInputError
from datapulse_simulator.entities import PRODUCT_CATEGORIES, Product, ProductCategory
from datapulse_simulator.generators._random import derive_rng, past_timestamp, require_aware

__all__ = ["ACTIVE_RATIO", "LISTING_WINDOW", "generate_products"]

ACTIVE_RATIO = 0.95
"""Share of products that are still on sale."""

LISTING_WINDOW = timedelta(days=365)
"""Products were listed at some point during the year before the simulation starts."""

_CENT = Decimal("0.01")
_STYLES = ("Classic", "Compact", "Deluxe", "Eco", "Essential", "Pro", "Ultra", "Vintage")


@dataclass(frozen=True, slots=True)
class _CategorySpec:
    sku_prefix: str
    items: tuple[str, ...]
    min_price: Decimal
    max_price: Decimal


_CATALOG: Mapping[ProductCategory, _CategorySpec] = {
    "electronics": _CategorySpec(
        "ELE",
        ("Wireless Earbuds", "Smartwatch", "Bluetooth Speaker", "USB-C Hub", "Webcam"),
        Decimal("19.99"),
        Decimal("899.99"),
    ),
    "home": _CategorySpec(
        "HOM",
        ("Ceramic Mug", "Desk Lamp", "Throw Blanket", "Chef Knife", "Storage Basket"),
        Decimal("7.99"),
        Decimal("249.99"),
    ),
    "apparel": _CategorySpec(
        "APP",
        ("Running Shoes", "Denim Jacket", "Cotton T-Shirt", "Wool Scarf", "Rain Jacket"),
        Decimal("12.99"),
        Decimal("219.99"),
    ),
    "beauty": _CategorySpec(
        "BEA",
        ("Face Serum", "Lip Balm", "Shampoo", "Sunscreen", "Hand Cream"),
        Decimal("4.99"),
        Decimal("89.99"),
    ),
    "sports": _CategorySpec(
        "SPO",
        ("Yoga Mat", "Water Bottle", "Resistance Bands", "Cycling Gloves", "Dumbbell Set"),
        Decimal("9.99"),
        Decimal("399.99"),
    ),
    "books": _CategorySpec(
        "BOO",
        ("Cookbook", "Mystery Novel", "Travel Guide", "Poetry Collection", "Field Guide"),
        Decimal("6.99"),
        Decimal("59.99"),
    ),
}


def generate_products(*, seed: int, count: int, start: datetime) -> list[Product]:
    """Generate `count` products listed before `start`.

    The output depends only on the arguments. Product IDs run from 1 to `count`,
    and each product depends only on the ones before it, so a larger `count` keeps
    every product of a smaller one unchanged.

    Raises:
        InvalidInputError: If `count` is negative or `start` is naive.
    """
    if count < 0:
        raise InvalidInputError("count must not be negative", context={"count": count})
    require_aware("start", start)

    rng = derive_rng(seed, "products")
    start_utc = start.astimezone(UTC)

    products: list[Product] = []
    for product_id in range(1, count + 1):
        category = rng.choice(PRODUCT_CATEGORIES)
        spec = _CATALOG[category]
        listed_at = past_timestamp(rng, start_utc, LISTING_WINDOW)
        products.append(
            Product(
                product_id=product_id,
                sku=f"{spec.sku_prefix}-{product_id:05d}",
                name=f"{rng.choice(_STYLES)} {rng.choice(spec.items)}",
                category=category,
                price=_price(rng.random(), spec.min_price, spec.max_price),
                is_active=rng.random() < ACTIVE_RATIO,
                created_at=listed_at,
                updated_at=listed_at,
            )
        )
    return products


def _price(fraction: float, low: Decimal, high: Decimal) -> Decimal:
    """Map `fraction` in [0, 1) to a log-uniform price in [low, high] ending in .99."""
    value = math.exp(math.log(low) + fraction * (math.log(high) - math.log(low)))
    price = Decimal(math.floor(value)) + Decimal("0.99")
    return min(max(price, low), high).quantize(_CENT)
