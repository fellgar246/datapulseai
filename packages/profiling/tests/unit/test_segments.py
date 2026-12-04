from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from datapulse_core.errors import ConfigurationError
from datapulse_core.interfaces import TableRef, Warehouse
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_profiling.profiler import profile_table
from datapulse_profiling.segments import SegmentVolume, configured_dimensions, segment_key

pytestmark = pytest.mark.unit

AS_OF = datetime(2026, 1, 5, tzinfo=UTC)
TABLE = TableRef("raw", "orders")


def test_default_segment_histograms_share_the_table_aggregation() -> None:
    with DuckDBWarehouse() as warehouse:
        warehouse.execute("create schema raw")
        warehouse.execute("create table raw.orders (country varchar, channel varchar)")
        warehouse.execute(
            """insert into raw.orders values
                   ('MX', 'web'), ('MX', 'store'), ('US', 'web'), (null, 'web'), ('<null>', null)
            """
        )
        columns = warehouse.get_schema(TABLE)
        monitored = Mock(spec=Warehouse, wraps=warehouse)
        profile = profile_table(monitored, TABLE, columns, as_of=AS_OF)
        monitored.query.assert_called_once()

    assert profile.row_count == 5
    assert {segment.segment: segment.row_count for segment in profile.segment_volumes} == {
        "country=MX": 2,
        "country=US": 1,
        "country=<null>": 1,
        "country=%3Cnull%3E": 1,
        "channel=web": 3,
        "channel=store": 1,
        "channel=<null>": 1,
    }


def test_configured_dimension_supports_quoted_names_and_empty_tables() -> None:
    with DuckDBWarehouse() as warehouse:
        warehouse.execute("create schema raw")
        warehouse.execute('create table raw.orders (country varchar, "region=""id" varchar)')
        options = ('region="id', "missing", 'region="id')
        columns = warehouse.get_schema(TABLE)
        empty = profile_table(warehouse, TABLE, columns, as_of=AS_OF, segment_dimensions=options)
        warehouse.execute("insert into raw.orders values ('MX', 'north=central'), ('US', '')")
        selected = profile_table(warehouse, TABLE, columns, as_of=AS_OF, segment_dimensions=options)
        disabled = profile_table(warehouse, TABLE, columns, as_of=AS_OF, segment_dimensions=())

    assert empty.segment_volumes == ()
    assert selected.segment_volumes == (
        SegmentVolume("region%3D%22id=", 1),
        SegmentVolume("region%3D%22id=north%3Dcentral", 1),
    )
    assert selected.segment_volumes[1].segment == segment_key('region="id', "north=central")
    assert disabled.segment_volumes == ()


def test_dimensions_use_defaults_and_allow_an_explicit_empty_list() -> None:
    assert configured_dimensions({}, "raw.orders") == ("country", "channel")
    assert configured_dimensions({"segment_dimensions": []}, "raw.orders") == ()
    assert configured_dimensions({"segment_dimensions": ["region"]}, "raw.orders") == ("region",)


@pytest.mark.parametrize("configured", ["country", None, [1], [""]])
def test_invalid_dimension_settings_identify_the_dataset(configured: object) -> None:
    with pytest.raises(ConfigurationError, match=r"raw\.orders segment_dimensions"):
        configured_dimensions({"segment_dimensions": configured}, "raw.orders")
