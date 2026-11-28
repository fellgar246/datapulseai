"""Time-ordered identifiers.

All primary keys are UUID version 7 (RFC 9562): the first 48 bits hold the Unix
time in milliseconds, so IDs sort by creation time, which keeps B-tree indexes
compact and makes "newest first" queries cheap.

Within one process IDs are also strictly increasing, even when many are created in
the same millisecond: the 12 `rand_a` bits are used as a counter that starts at a
random value each millisecond (the "fixed bit-length dedicated counter" method of
RFC 9562, section 6.2).
"""

import secrets
import threading
import time
import uuid
from datetime import UTC, datetime

__all__ = ["id_timestamp", "new_id"]

_COUNTER_BITS = 12
_COUNTER_MAX = (1 << _COUNTER_BITS) - 1
_lock = threading.Lock()
_last_ms = -1
_counter = 0


def new_id() -> uuid.UUID:
    """Return a new UUID v7 that sorts after every ID previously returned by this process."""
    global _last_ms, _counter

    with _lock:
        now_ms = time.time_ns() // 1_000_000
        if now_ms > _last_ms:
            _last_ms = now_ms
            # Start below the midpoint so a burst of IDs rarely exhausts the counter.
            _counter = secrets.randbits(_COUNTER_BITS - 1)
        elif _counter < _COUNTER_MAX:
            _counter += 1
        else:
            # Counter exhausted (or the clock went backwards): borrow the next millisecond.
            _last_ms += 1
            _counter = secrets.randbits(_COUNTER_BITS - 1)
        timestamp_ms, counter = _last_ms, _counter

    value = (timestamp_ms & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76  # version
    value |= counter << 64  # rand_a, used as a monotonic counter
    value |= 0b10 << 62  # RFC 9562 variant
    value |= secrets.randbits(62)  # rand_b
    return uuid.UUID(int=value)


def id_timestamp(value: uuid.UUID) -> datetime:
    """Return the creation time (UTC, millisecond precision) encoded in a UUID v7.

    Raises:
        ValueError: If `value` is not a version 7 UUID.
    """
    if value.version != 7:
        raise ValueError(f"expected a version 7 UUID, got version {value.version}")
    return datetime.fromtimestamp((value.int >> 80) / 1000, tz=UTC)
