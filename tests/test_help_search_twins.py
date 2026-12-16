"""Literal help ranking contract; expected ordering is independent of production code."""

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = json.loads(r"""{
  "version": 1,
  "category": {"slug": "care", "title": "Care plans"},
  "articles": [
    {"slug": "report", "title": "Doctor report", "summary": "", "keywords": ["share with doctor", "doctor report"]},
    {"slug": "document", "title": "Share a document with a doctor", "summary": "", "keywords": []},
    {"slug": "z", "title": "Alpha guide", "summary": "needle", "keywords": []},
    {"slug": "a", "title": "Alpha guide", "summary": "needle", "keywords": []},
    {"slug": "b", "title": "Beta guide", "summary": "needle", "keywords": []},
    {"slug": "phrase", "title": "Needle guide", "summary": "", "keywords": []}
  ],
  "cases": [
    {"query": "", "slugs": []},
    {"query": " \n\t ", "slugs": []},
    {"query": "share with doctor", "slugs": ["report", "document"]},
    {"query": "doctor report", "slugs": ["report"]},
    {"query": "doctor nonexistent", "slugs": []},
    {"query": " NEEDLE   guide ", "slugs": ["phrase", "a", "z", "b"]},
    {"query": "needle needle guide", "slugs": ["phrase", "a", "z", "b"]},
    {"query": "care needle", "slugs": ["phrase", "a", "z", "b"]}
  ]
}""")
PATHS = [
    "web/src/pages/HelpCenter.test.tsx",
    "android/app/src/test/java/com/dossiermd/ui/HelpSearchTest.kt",
    "ios/DossierMDTests/HelpContentTests.swift",
]


def extract(text):
    marked = text.split("HELP_SEARCH_VECTORS_V1_BEGIN", 1)[1].split(
        "HELP_SEARCH_VECTORS_V1_END", 1
    )[0]
    return json.JSONDecoder().raw_decode(marked[marked.index("{") :])[0]


@pytest.mark.parametrize("path", PATHS)
def test_help_search_vectors_are_the_literal_v1_contract(path):
    assert extract((ROOT / path).read_text()) == EXPECTED


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    "before,after",
    [
        ("doctor nonexistent", "doctor existing"),
        ('["report", "document"]', '["document", "report"]'),
    ],
)
def test_drift_guard_detects_changed_query_or_order(path, before, after):
    text = (ROOT / path).read_text()
    assert extract(text.replace(before, after, 1)) != EXPECTED
