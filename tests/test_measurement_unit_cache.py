"""perf/read-locks review follow-ups: the unit-helper caches."""

from __future__ import annotations

from app.models.measurement import MetricType
from app.services import measurement_units as mu


def _cached_entries() -> int:
    return sum(c.cache_info().currsize for c in mu._UNIT_CACHES)


def test_over_long_unit_strings_are_never_cached():
    # File import does not bound the unit column; a hostile CSV of long distinct unit cells
    # must not pin them in every worker's caches.
    before = _cached_entries()
    for i in range(50):
        long_unit = f"{i:03d}" + "x" * 300
        assert mu.normalise_unit(MetricType.weight, long_unit) == long_unit
        assert mu.measurement_original_unit(MetricType.weight, "kg", long_unit) is None
    assert _cached_entries() == before


def test_short_unit_strings_still_hit_the_cache():
    mu.normalise_unit(MetricType.weight, "lbs")
    hits = sum(c.cache_info().hits for c in mu._UNIT_CACHES)
    assert mu.normalise_unit(MetricType.weight, "lbs") == mu.normalise_unit(MetricType.weight, "lb")
    assert sum(c.cache_info().hits for c in mu._UNIT_CACHES) > hits
