"""A questionnaire kept for existing results but closed to new takes.

The core catalog offers every instrument for new takes, so tests of the closed path install
this one: PHQ-9's questions under its own key, with ``available_for_new=False``.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.services import questionnaire_catalog as qcatalog

UNAVAILABLE = "unavailable_example"


@pytest.fixture
def unavailable_questionnaire(monkeypatch):
    phq9 = qcatalog.get("phq9")
    assert phq9 is not None
    definition = replace(
        phq9,
        key=UNAVAILABLE,
        name="Retired example screener",
        short_name="Retired example",
        available_for_new=False,
    )
    monkeypatch.setitem(qcatalog.CATALOG, UNAVAILABLE, definition)
    return definition
