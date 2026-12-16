"""Temporary form-write adoption staging, until full adoption is unconditional."""

import os

import pytest

# The food batch and the three uploads (collections, meal photos, route
# import) are enabled: no backend operation is deferred any more. Keep the set explicit and empty — a
# newly missing receipt/header must fail the default suite, never auto-defer itself.
DEFERRED_FORM_WRITE_OPERATIONS: frozenset[tuple[str, str]] = frozenset()

# ↔ web/src/lib/formWriteCoverage.test.ts: one switch for pytest and Vitest.
full_form_write_adoption = pytest.mark.skipif(
    os.environ.get("DM_FORM_WRITE_ADOPTION") != "1",
    reason="full form-write adoption: set DM_FORM_WRITE_ADOPTION=1",
)


def form_write_manifest() -> dict:
    """The create inventory (web/src/lib/formWriteSites.json), plus the hosted extension's own
    rows when it is loaded (↔ web/src/test/formWriteManifest.ts)."""
    import json
    from pathlib import Path

    from tests.edition import hosted_cases

    manifest = json.loads(
        (Path(__file__).resolve().parents[1] / "web/src/lib/formWriteSites.json").read_text()
    )
    extension = hosted_cases("form_write_sites")
    if extension is not None:
        overlay = json.loads(extension.OVERLAY.read_text())
        for key in ("operations", "sites"):
            manifest[key] = manifest[key] + overlay[key]
    return manifest
