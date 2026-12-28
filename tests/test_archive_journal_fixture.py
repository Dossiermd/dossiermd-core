"""The device that downloads an archive puts its owner's journal words in (TWINS.md, "Journal words").

``tests/fixtures/archive_journal_v1.json`` holds a small archive as the exporter writes it; the web,
Android and iOS suites add the words to it. This holds the fixture to the real writer.
"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path

from app.export.viewer import _statement
from app.services.archive_import import compute_archive_fingerprint

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "archive_journal_v1.json").read_text(encoding="utf-8")
)
ZIP = base64.b64decode(FIXTURE["zip"])


def test_the_fixture_is_what_the_exporter_writes():
    with zipfile.ZipFile(io.BytesIO(ZIP)) as z:
        rows = json.loads(z.read("data/journal_entries.json"))
        assert z.read("data/journal_entries.json").decode() == json.dumps(rows, indent=2)
        for part, shard_rows in enumerate((rows[:4], rows[4:])):
            payload = json.dumps({"rows": shard_rows}, separators=(",", ":"))
            name = f"viewer/data/journal_entries-{part:03d}.js"
            assert z.read(name).decode() == _statement("journal_entries", part, payload)
            assert z.getinfo(name).compress_type == zipfile.ZIP_STORED
    assert {row["id"] for row in rows} > set(FIXTURE["words"])


async def test_the_words_a_device_adds_keep_the_archive_the_same_import():
    """Two devices can add different words to one archive; importing both would double everything."""

    def rewritten(changed: str) -> io.BytesIO:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(ZIP)) as old, zipfile.ZipFile(out, "w") as new:
            for info in old.infolist():
                extra = b" " if info.filename.startswith(changed) else b""
                new.writestr(info.filename, old.read(info) + extra)
        return out

    original = await compute_archive_fingerprint(io.BytesIO(ZIP))
    for journal in ("data/journal_entries.json", "viewer/data/journal_entries-"):
        assert await compute_archive_fingerprint(rewritten(journal)) == original
    other = next(
        name for name in zipfile.ZipFile(io.BytesIO(ZIP)).namelist() if "journal" not in name
    )
    assert await compute_archive_fingerprint(rewritten(other)) != original
