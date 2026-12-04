"""Tests for canonical dataset schema hashes."""

import pytest

from datapulse_core.schema import schema_hash

pytestmark = pytest.mark.unit


def test_schema_hash_is_order_independent_and_respects_names_and_types() -> None:
    digest = schema_hash([("id", "BIGINT"), ("name", "VARCHAR")])

    assert len(bytes.fromhex(digest)) == 32
    assert digest == schema_hash([("name", "VARCHAR"), ("id", "BIGINT")])
    assert digest != schema_hash([("name", "VARCHAR"), ("id", "VARCHAR")])
    assert digest != schema_hash([("name", "VARCHAR"), ("new_id", "BIGINT")])
