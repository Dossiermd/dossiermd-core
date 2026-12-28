"""Semantic policy evidence and the INSERT trigger's required parent-lock order.

SQL shape is a cheap regression only; PostgreSQL race execution remains mandatory.
"""

import importlib
from pathlib import Path

import pytest

from scripts.generate_route_policy import load_review
from scripts.route_policy import OperationKey, RouteObservation, enforcement_matches

pytestmark = pytest.mark.security_foundation
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path,module,removed,target",
    [
        (
            "/families/{family_id}/documents/{document_id}/share-links/prepare",
            "app.api.outward",
            "require_public_sources",
            "app.services.private_egress.require_public_sources",
        ),
        (
            "/families/{family_id}/collections/{collection_id}/share-links/prepare",
            "app.api.outward",
            "require_public_sources",
            "app.services.private_egress.require_public_sources",
        ),
    ],
)
def test_private_egress_evidence_rejects_removed_policy_call(
    monkeypatch, path, module, removed, target
):
    policies, endpoints = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    key = OperationKey("POST", path)
    observation = RouteObservation(key, "api", ("POST",), endpoints[key], (), 0)
    refs = [
        ref
        for ref in policies[key].authority.enforcement
        if ref.callable == target and any(name.startswith(module + ".") for name in ref.call_chain)
    ]
    assert refs
    assert all(enforcement_matches(ref, observation) for ref in refs)

    async def bypass(*args, **kwargs):
        pass

    monkeypatch.setattr(importlib.import_module(module), removed, bypass)
    assert not any(enforcement_matches(ref, observation) for ref in refs)


def test_collection_insert_locks_parents_before_reading_their_privacy():
    schema = (ROOT / "migrations/baseline/core_schema.sql").read_text()
    start = schema.index("CREATE FUNCTION public.a5_new_collection_dependency()")
    body = schema[start : schema.index("END $$;", start)]
    assert "ORDER BY r.id FOR SHARE OF r" in body
    assert body.index("pg_advisory_xact_lock") < body.index("FOR SHARE OF r")
    assert body.index("FOR SHARE OF r") < body.index("NEW.exclude_from_processing :=")
