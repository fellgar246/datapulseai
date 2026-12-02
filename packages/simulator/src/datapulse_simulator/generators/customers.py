"""Customer catalog generator.

Customers are spread across countries by weight, and each country uses a Faker
locale so names, cities and phone numbers look local. Emails are built from the
name and the customer ID on reserved example domains (RFC 2606), so they are
unique and can never reach a real mailbox.
"""

import re
import unicodedata
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from faker import Faker

from datapulse_core.errors import InvalidInputError
from datapulse_simulator.entities import COUNTRIES, Country, Customer
from datapulse_simulator.generators._random import (
    derive_rng,
    derive_seed,
    past_timestamp,
    require_aware,
)

__all__ = ["DEFAULT_COUNTRY_WEIGHTS", "generate_customers"]

DEFAULT_COUNTRY_WEIGHTS: Mapping[Country, float] = {
    "US": 0.40,
    "MX": 0.18,
    "BR": 0.15,
    "GB": 0.10,
    "DE": 0.09,
    "ES": 0.08,
}

SIGNUP_WINDOW = timedelta(days=365)
"""Customers signed up at some point during the year before the simulation starts."""

_LOCALES: Mapping[Country, str] = {
    "US": "en_US",
    "MX": "es_MX",
    "BR": "pt_BR",
    "GB": "en_GB",
    "DE": "de_DE",
    "ES": "es_ES",
}
_EMAIL_DOMAINS = ("example.com", "example.net", "example.org")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def generate_customers(
    *,
    seed: int,
    count: int,
    start: datetime,
    country_weights: Mapping[Country, float] = DEFAULT_COUNTRY_WEIGHTS,
) -> list[Customer]:
    """Generate `count` customers who signed up before `start`.

    The output depends only on the arguments. Customer IDs run from 1 to `count`,
    and each customer depends only on the ones before it, so a larger `count`
    keeps every customer of a smaller one unchanged.

    Raises:
        InvalidInputError: If `count` is negative, `start` is naive, or
            `country_weights` is empty, names an unknown country or has a weight
            that is not positive.
    """
    if count < 0:
        raise InvalidInputError("count must not be negative", context={"count": count})
    require_aware("start", start)
    countries, weights = _validate_weights(country_weights)

    rng = derive_rng(seed, "customers")
    fakers = {
        country: _seeded_faker(_LOCALES[country], derive_seed(seed, f"customers:{country}"))
        for country in countries
    }
    start_utc = start.astimezone(UTC)

    customers: list[Customer] = []
    for customer_id in range(1, count + 1):
        country = rng.choices(countries, weights=weights)[0]
        fake = fakers[country]
        full_name = f"{fake.first_name()} {fake.last_name()}"
        signed_up_at = past_timestamp(rng, start_utc, SIGNUP_WINDOW)
        customers.append(
            Customer(
                customer_id=customer_id,
                full_name=full_name,
                email=_email(full_name, customer_id, rng.choice(_EMAIL_DOMAINS)),
                phone=fake.phone_number(),
                country=country,
                city=fake.city(),
                created_at=signed_up_at,
                updated_at=signed_up_at,
            )
        )
    return customers


def _validate_weights(
    country_weights: Mapping[Country, float],
) -> tuple[list[Country], list[float]]:
    if not country_weights:
        raise InvalidInputError("country_weights must name at least one country")
    unknown = sorted(set(country_weights) - set(COUNTRIES))
    if unknown:
        raise InvalidInputError(
            "country_weights names unsupported countries",
            context={"unknown": unknown, "supported": list(COUNTRIES)},
        )
    not_positive = sorted(c for c, weight in country_weights.items() if not weight > 0)
    if not_positive:
        raise InvalidInputError(
            "country weights must be positive", context={"countries": not_positive}
        )
    # Iterate in the canonical order so the caller's dict order cannot change the output.
    countries: list[Country] = [c for c in COUNTRIES if c in country_weights]
    return countries, [country_weights[c] for c in countries]


def _seeded_faker(locale: str, seed: int) -> Faker:
    fake = Faker(locale)
    fake.seed_instance(seed)
    return fake


def _email(full_name: str, customer_id: int, domain: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", full_name).encode("ascii", "ignore").decode()
    local_part = _NON_ALNUM.sub(".", ascii_name.lower()).strip(".") or "customer"
    return f"{local_part}.{customer_id}@{domain}"
