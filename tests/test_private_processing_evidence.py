"""Real call-chain evidence for private processing; no cost/admission debt is reclassified."""

import importlib
from pathlib import Path

import pytest

from scripts.generate_route_policy import load_review
from scripts.route_policy import OperationKey, RouteObservation, enforcement_matches

pytestmark = pytest.mark.security_foundation
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path,caller",
    [
        ("/families/{family_id}/search", "app.services.search_index.current_search_entries"),
        ("/api/v1/supplements", "app.services.supplement.list_supplements"),
    ],
)
def test_processing_evidence_rejects_removed_batch_guard(monkeypatch, path, caller):
    policies, endpoints = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    key = OperationKey("GET", path)
    observation = RouteObservation(key, "api", ("GET",), endpoints[key], (), 0)
    refs = [
        ref
        for ref in policies[key].authority.enforcement
        if ref.callable == "app.services.private_egress.eligible_processing_sources"
    ]
    assert refs and all(enforcement_matches(ref, observation) for ref in refs)

    async def bypass(*args, **kwargs):
        pass

    module, name = caller.rsplit(".", 1)
    monkeypatch.setattr(importlib.import_module(module), name, bypass)
    assert not any(enforcement_matches(ref, observation) for ref in refs)


@pytest.mark.parametrize("route", ["extract", "lab-extract"])
def test_processing_evidence_rejects_removed_preflight(monkeypatch, route):
    policies, endpoints = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    key = OperationKey("POST", f"/families/{{family_id}}/documents/{{document_id}}/{route}")
    observation = RouteObservation(key, "api", ("POST",), endpoints[key], (), 0)
    refs = [
        ref
        for ref in policies[key].authority.enforcement
        if ref.callable == "app.services.private_egress.require_processing_sources"
    ]
    assert refs
    assert all(enforcement_matches(ref, observation) for ref in refs)

    async def bypass(*args, **kwargs):
        pass

    monkeypatch.setattr(
        importlib.import_module("app.api.documents"), "require_processing_sources", bypass
    )
    assert not any(enforcement_matches(ref, observation) for ref in refs)


@pytest.mark.parametrize("route", ["extract", "lab-extract"])
def test_processing_evidence_preserves_real_parser_admission(monkeypatch, route):
    from app.services import parser_algorithms

    policies, endpoints = load_review(ROOT / "tests/snapshots/route-policy-review.json")
    key = OperationKey("POST", f"/families/{{family_id}}/documents/{{document_id}}/{route}")
    policy = policies[key]
    observation = RouteObservation(key, "api", ("POST",), endpoints[key], (), 0)
    assert policy.limiter_ids == ("parser.admission", "parser.candidates")
    refs = [
        bound.enforcement
        for bound in policy.payload_bounds
        if bound.enforcement.callable == "app.services.parser_client.ClientReservation.execute"
    ]
    assert refs and all(enforcement_matches(ref, observation) for ref in refs)

    async def bypass(*args, **kwargs):
        pass

    # Remove the actual invocation of ClientReservation.execute from its caller.
    monkeypatch.setattr(parser_algorithms, "_candidates", bypass)
    assert not any(enforcement_matches(ref, observation) for ref in refs)
