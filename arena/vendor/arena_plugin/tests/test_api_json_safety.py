import math

from arena_plugin.api import _json_safe


def test_json_safe_converts_non_finite_floats_recursively():
    assert _json_safe(
        {
            "positive": math.inf,
            "negative": -math.inf,
            "nan": math.nan,
            "nested": [1.5, math.inf],
        }
    ) == {
        "positive": 1_000_000_000.0,
        "negative": -1_000_000_000.0,
        "nan": 0.0,
        "nested": [1.5, 1_000_000_000.0],
    }
