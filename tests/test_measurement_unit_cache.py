"""perf/read-locks review follow-ups: the unit-helper caches and the canonical rebuild."""

from __future__ import annotations

import dataclasses
import datetime

from app.models.measurement import MetricType
from app.services import measurement_units as mu
from app.services.measurement import _with_canonical
from app.services.measurement_codec import ChunkSample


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


def test_with_canonical_matches_dataclasses_replace_and_knows_every_field():
    # _with_canonical rebuilds ChunkSample by hand (hot read path) and also feeds chunk
    # rewrites. A field added to ChunkSample must be carried there too, or every rewrite
    # silently resets it — this list forces the update.
    assert [f.name for f in dataclasses.fields(ChunkSample)] == [
        "measured_at",
        "value",
        "value2",
        "canonical_value",
        "canonical_value2",
        "canonical_unit",
        "canonical_status",
        "canonical_version",
        "original_unit",
        # The custom series name a strict zero-knowledge chunk keeps inside its sealed payload.
        "custom_metric",
    ]
    sample = ChunkSample(
        measured_at=datetime.datetime(2026, 11, 12, tzinfo=datetime.UTC),
        value=80.0,
        value2=None,
        canonical_value=1.0,
        canonical_value2=2.0,
        canonical_unit="old",
        canonical_status="pending",
        canonical_version=1,
        original_unit="kgs",
        custom_metric="mood",
    )
    rebuilt = _with_canonical(sample, 80.5, None, "kg", "ok", 3)
    assert rebuilt == dataclasses.replace(
        sample,
        canonical_value=80.5,
        canonical_value2=None,
        canonical_unit="kg",
        canonical_status="ok",
        canonical_version=3,
    )
