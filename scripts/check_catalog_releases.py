"""Are the catalog download URLs shipped in app/config.py still the newest releases?

Run monthly by .github/workflows/catalog-releases.yml. Prints a Markdown report and exits 1
when a default needs bumping or a release page couldn't be checked (the workflow then opens or
updates an issue), 0 when everything is current, 2 on an unexpected error. Open Food
Facts isn't checked here: its default URL always serves the latest export.

    python scripts/check_catalog_releases.py
"""

from __future__ import annotations

import asyncio
import datetime
import sys
import traceback

from app.config import Settings
from app.services.catalog_releases import (
    LABELS,
    ReleaseCheckError,
    fetch_latest,
    pinned_opener,
    release_of,
    update_available,
)


async def main() -> int:
    settings = Settings()
    today = datetime.date.today()
    shipped = {
        "icd10": ("icd10_codes_url", [settings.icd10_codes_url]),
        "usda": ("usda_dump_urls", settings.usda_dump_urls),
    }
    lines: list[str] = []
    attention = False
    for source, (setting, refs) in shipped.items():
        label = LABELS[source]
        have = release_of(source, refs, today=today)
        try:
            latest = await fetch_latest(source, pinned_opener)
        except ReleaseCheckError as exc:
            attention = True
            lines.append(f"- **{label}**: couldn't check — {exc}. Check the page by hand.")
            continue
        if have is None:
            attention = True
            lines.append(
                f"- **{label}**: couldn't tell which release `{setting}` points at. "
                f"The newest is {latest.release}."
            )
        elif update_available(source, have, latest.release):
            attention = True
            where = latest.url or "find the download URL on the publisher's site"
            lines.append(
                f"- **{label}**: {latest.release} is out, but `{setting}` in "
                f"`app/config.py` still points at {have}. New URL: {where}"
            )
        else:
            lines.append(f"- {label}: up to date ({have}).")

    print("## Catalog release check\n")
    print("\n".join(lines))
    if attention:
        print(
            "\nBump the default in `app/config.py` (and the docs that name it), then tell each "
            "region's operators to click Import on Data sources."
        )
    return 1 if attention else 0


def cli() -> int:
    try:
        return asyncio.run(main())
    except Exception:
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(cli())
