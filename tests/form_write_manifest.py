"""The reviewed list of creates (↔ web/src/test/formWriteManifest.ts)."""

import json
from pathlib import Path

from tests.edition import hosted_cases

KEYED_MODES = ("form", "queue", "batch")


def server_operations() -> dict[tuple[str, str], tuple[str, str]]:
    """Every listed POST route (and the journal PUT) with its mode and its receipt kind, or the
    reason it keeps no receipt: web/src/lib/formWriteSites.json, plus the hosted extension's own
    rows when it is loaded."""
    files = [Path(__file__).resolve().parents[1] / "web/src/lib/formWriteSites.json"]
    extension = hosted_cases("form_write_sites")
    if extension is not None:
        files.append(extension.OVERLAY)
    found: dict[tuple[str, str], tuple[str, str]] = {}
    for file in files:
        for mode, rows in json.loads(file.read_text())["operations"].items():
            for route, value in rows.items():
                method, path = route.split(" ")
                assert (method, path) not in found, f"{route} is listed twice"
                found[method, path] = (mode, value)
    return found
