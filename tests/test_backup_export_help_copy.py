"""The advanced export boundary has the same heading and copy on all clients."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path",
    [
        "android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt",
        "ios/DossierMD/Help/HelpContentB.swift",
    ],
)
def test_advanced_export_heading_and_paragraphs_match_shared_help(path):
    shared = (ROOT / "shared/src/help/content/backup-export.tsx").read_text()
    shared = shared.split('slug: "export-import"', 1)[1].split('slug: "backup-restore"', 1)[0]
    expected = [
        ("Heading" if tag == "h2" else "Para", text)
        for tag, text in re.findall(r"<(p|h2)>([^<]+)</(?:p|h2)>", shared)
    ][:5]
    assert expected[1] == ("Heading", "Advanced — JSON and FHIR")
    native = (ROOT / path).read_text().split('"export-import"', 1)[1]
    native = native.split('"backup-restore"', 1)[0]
    actual = re.findall(r'\.(Para|Heading)\("([^"\n]*)"\)', native)[:5]
    assert actual == expected
