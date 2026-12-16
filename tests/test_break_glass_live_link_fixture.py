"""The server half of the break-glass live-link twin: the same vectors the web, Android
and iOS grant dialogs read (tests/fixtures/break_glass_live_link_v1.json) decide what
``update_grant`` / the ``create_grant`` upsert end. A client that warns differently from what
the server does would either end an emergency link unasked or ask about nothing."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.breakglass import link_exceeds

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "break_glass_live_link_v1.json").read_text()
)


def _grant(terms: dict) -> SimpleNamespace:
    return SimpleNamespace(
        sections=",".join(terms["sections"]), include_private=terms["include_private"]
    )


def _link(live: dict) -> SimpleNamespace:
    # A released emergency link (no policy version, no hub). "[]" stands for a scope this server
    # no longer knows: an unknown-only CSV, which link_sections reads as unavailable.
    return SimpleNamespace(
        sections=",".join(live["sections"]) or "retired_section",
        include_tier2=live["include_private"],
        selection_policy_version=None,
        hub_ref=None,
    )


def _ends(case: dict) -> bool:
    """What the save does: nothing unless the sections or private opt-in changed (the API's
    ``terms_changed``), then end the live link when it goes beyond the new terms."""
    if case["live"] is None:
        return False
    current, nxt = case["current"], case["next"]
    changed = (
        set(current["sections"]) != set(nxt["sections"])
        or current["include_private"] != nxt["include_private"]
    )
    return changed and link_exceeds(_grant(nxt), _link(case["live"]))


def test_fixture_version_and_copy():
    assert FIXTURE["version"] == 1
    copy = FIXTURE["copy"]
    for example in copy["body_examples"]:
        family = (example["family"] or "").strip() or copy["family_fallback"]
        assert copy["body_template"].format(family=family) == example["expected"]


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=[c["name"] for c in FIXTURE["cases"]])
def test_server_rule_matches_the_client_vectors(case):
    assert _ends(case) is case["ends"]
