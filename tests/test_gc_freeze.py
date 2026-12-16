"""The suite keeps full garbage collections out of tests (tests/conftest.py ``_freeze_survivors``).

Unfrozen, the objects earlier tests left behind made one automatic full collection stop the
process for seconds late in a long serial run, and /auth/register then answered 503 when its
store deadline expired during a test's setup. These pin both halves of the fix: what earlier
tests left is frozen before the next test runs, and the periodic full collection between tests
still reclaims the garbage cycles that freezing kept.
"""

from __future__ import annotations

import gc
import weakref

from tests import conftest


class _Node:
    pass


def test_earlier_tests_objects_are_frozen_before_this_one_runs() -> None:
    # An automatic collection now scans only what this test (and its fixtures) created.
    assert gc.get_freeze_count() > 0
    assert gc.get_freeze_count() > len(gc.get_objects())


def test_the_periodic_full_collection_reclaims_frozen_cycles(monkeypatch) -> None:
    node = _Node()
    node.self = node  # a cycle: only the collector can free it
    ref = weakref.ref(node)
    monkeypatch.setattr(conftest, "_tests_since_full_collection", 0)
    conftest._freeze_survivors()  # an ordinary test boundary freezes it while it is alive
    del node
    gc.collect()
    assert ref() is not None, "a frozen cycle should survive collections during a test"

    monkeypatch.setattr(
        conftest, "_tests_since_full_collection", conftest._FULL_COLLECTION_EVERY - 1
    )
    conftest._freeze_survivors()  # the periodic boundary: unfreeze, collect, freeze again
    assert ref() is None, "the periodic full collection must free cycles that freezing kept"
    assert gc.get_freeze_count() > 0
