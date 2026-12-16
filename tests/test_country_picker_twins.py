"""The strict country pickers share one ISO list, folded order and alias table."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from app.localization import ISO_COUNTRY_CODES

ROOT = Path(__file__).resolve().parent.parent


def _fold(text: str) -> str:
    text = "".join(
        c for c in unicodedata.normalize("NFD", text) if not unicodedata.category(c).startswith("M")
    ).lower()
    return " ".join("".join(c if unicodedata.category(c)[0] in "LN" else " " for c in text).split())


def _sources() -> list[str]:
    return [
        (ROOT / path).read_text()
        for path in (
            "web/src/lib/countries.ts",
            "android/app/src/main/java/com/dossiermd/ui/Countries.kt",
            "ios/DossierMD/UI/Countries.swift",
        )
    ]


def test_country_lists_match_iso_set_and_folded_order() -> None:
    web, android, ios = (source.split("COUNTRY_ALIASES")[0] for source in _sources())
    lists = [
        re.findall(r'\{ code: "([A-Z]{2})", name: "([^"]+)" \}', web),
        re.findall(r'"([A-Z]{2})" to "([^"]+)"', android),
        re.findall(r'\("([A-Z]{2})", "([^"]+)"\)', ios),
    ]
    assert lists[0] == lists[1] == lists[2]
    assert len(lists[0]) == len(ISO_COUNTRY_CODES) == 249
    assert {code for code, _ in lists[0]} == ISO_COUNTRY_CODES
    assert lists[0] == sorted(lists[0], key=lambda entry: (_fold(entry[1]), entry[0]))


def test_country_alias_tables_match() -> None:
    web, android, ios = (source.split("COUNTRY_ALIASES", 1)[1] for source in _sources())
    patterns = (
        r"\b([A-Z]{2}): \[([^\]]*)\]",
        r'"([A-Z]{2})" to listOf\(([^)]*)\)',
        r'"([A-Z]{2})": \[([^\]]*)\]',
    )
    tables = [
        {code: json.loads(f"[{aliases}]") for code, aliases in re.findall(pattern, source)}
        for source, pattern in zip((web, android, ios), patterns, strict=True)
    ]
    assert tables[0] == tables[1] == tables[2]
    assert len(tables[0]) == 25
    assert set(tables[0]) <= ISO_COUNTRY_CODES


def test_country_format_policy_covers_every_picker_code() -> None:
    policy = json.loads((ROOT / "app/data/country_formats.v1.json").read_text())
    assert set(policy["countries"]) == ISO_COUNTRY_CODES
    assert len(policy["countries"]) == 249
