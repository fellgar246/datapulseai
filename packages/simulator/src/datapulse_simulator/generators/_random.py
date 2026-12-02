"""Helpers that turn one simulation seed into independent random streams.

Every generator draws from its own stream, derived from the simulation seed and a
stream name. Changing how much one generator draws therefore never shifts the
values produced by another, which keeps scenario runs reproducible as the
simulator grows.
"""

import hashlib
import math
import random
from datetime import datetime, timedelta

from datapulse_core.errors import InvalidInputError

__all__ = ["derive_rng", "derive_seed", "past_timestamp", "poisson", "require_aware"]

_POISSON_NORMAL_THRESHOLD = 30.0


def derive_seed(seed: int, stream: str) -> int:
    """Return a 64-bit seed for `stream` that depends only on `seed` and `stream`."""
    digest = hashlib.sha256(f"{seed}:{stream}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def derive_rng(seed: int, stream: str) -> random.Random:
    """Return a `random.Random` seeded for `stream`."""
    return random.Random(derive_seed(seed, stream))  # synthetic data, not security


def require_aware(name: str, value: datetime) -> None:
    """Reject naive datetimes so generated timestamps are unambiguous."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidInputError(
            f"{name} must be timezone-aware", context={"parameter": name, "value": str(value)}
        )


def past_timestamp(rng: random.Random, before: datetime, max_age: timedelta) -> datetime:
    """Return a whole-second timestamp in `[before - max_age, before)`."""
    seconds = rng.randrange(1, int(max_age.total_seconds()) + 1)
    return (before - timedelta(seconds=seconds)).replace(microsecond=0)


def poisson(rng: random.Random, lam: float) -> int:
    """Draw a Poisson-distributed count with mean `lam`.

    Small means use Knuth's exact method; from a mean of 30 the normal
    approximation is used, which is accurate there and runs in constant time.
    """
    if lam <= 0:
        return 0
    if lam >= _POISSON_NORMAL_THRESHOLD:
        return max(0, round(rng.gauss(lam, math.sqrt(lam))))
    limit = math.exp(-lam)
    count, product = 0, rng.random()
    while product > limit:
        count += 1
        product *= rng.random()
    return count
