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

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "archive_journal_v1.json").read_text(encoding="utf-8")
)


def test_the_fixture_is_what_the_exporter_writes():
    data = base64.b64decode(FIXTURE["zip"])
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        rows = json.loads(z.read("data/journal_entries.json"))
        assert z.read("data/journal_entries.json").decode() == json.dumps(rows, indent=2)
        for part, shard_rows in enumerate((rows[:4], rows[4:])):
            payload = json.dumps({"rows": shard_rows}, separators=(",", ":"))
            name = f"viewer/data/journal_entries-{part:03d}.js"
            assert z.read(name).decode() == _statement("journal_entries", part, payload)
            assert z.getinfo(name).compress_type == zipfile.ZIP_STORED
    assert {row["id"] for row in rows} > set(FIXTURE["words"])
