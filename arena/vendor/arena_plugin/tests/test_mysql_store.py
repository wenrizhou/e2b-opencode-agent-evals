import math

from arena_plugin.mysql_store import _mysql_float


def test_mysql_float_converts_non_finite_values():
    assert _mysql_float(math.inf) == 1_000_000_000.0
    assert _mysql_float(-math.inf) == -1_000_000_000.0
    assert _mysql_float(math.nan) == 0.0
    assert _mysql_float(12.5) == 12.5
