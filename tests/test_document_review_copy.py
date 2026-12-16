"""The clients' document-review refusal copy is the server's own sentence.

web/src/lib/documentReview.ts ↔ Android ui/DocumentReview.kt ↔ iOS UI/DocumentReview.swift all
read tests/fixtures/document_review_v1.json; this pins its two 409 sentences to the literal
``detail`` dicts ``update_document`` raises, so a server wording change fails here first.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/document_review_v1.json").read_text("utf-8"))


def _server_refusals() -> dict[str, str]:
    tree = ast.parse((ROOT / "app/api/documents.py").read_text("utf-8"))
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        pairs = {
            k.value: v.value
            for k, v in zip(node.keys, node.values, strict=True)
            if isinstance(k, ast.Constant) and isinstance(v, ast.Constant)
        }
        code = pairs.get("code")
        if code in ("document_review_changed", "review_upgrade_required"):
            found[code] = pairs["message"]
    return found


def test_fixture_refusals_match_the_server_detail() -> None:
    server = _server_refusals()
    assert set(server) == {"document_review_changed", "review_upgrade_required"}
    for refusal in FIXTURE["refusals"]:
        assert refusal["status"] == 409
        assert server[refusal["code"]] == refusal["message"]


def test_fixture_copy_names_the_same_sentences() -> None:
    copy = FIXTURE["copy"]
    by_code = {r["code"]: r["message"] for r in FIXTURE["refusals"]}
    assert copy["review_changed_message"] == by_code["document_review_changed"]
    assert copy["review_upgrade_message"] == by_code["review_upgrade_required"]
    # The changed sentence names the action the clients offer.
    assert copy["refresh_suggestions"].lower() in copy["review_changed_message"].lower()
