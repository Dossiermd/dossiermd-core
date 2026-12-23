"""Foreground admission in the reviewed route policy.

The adopted KDF and ZIP controls are bound on the real rows with exact call chains, the
removed HTTP build semaphore is gone from every chain, and the validator lets executed
controls only SHRINK a row's sealed debt — never add a missing control outside it.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.config import get_settings
from scripts.generate_route_policy import reviewed_policies
from scripts.limiter_policy import limiter_registry
from scripts.route_policy import OperationKey
from tests.test_route_policy import (
    baseline_for,
    cheap_policy,
    codes,
    debt_for,
    enforced_budget,
    fixture_budget,
    observe_fixture,
)

pytestmark = pytest.mark.security_foundation

F = "/families/{family_id}"
KDF_ROWS = (
    ("POST", F + "/documents/{document_id}/share-links"),
    ("POST", F + "/collections/{collection_id}/share-links"),
    ("POST", F + "/members/{member_id}/report-links"),
    ("POST", F + "/members/{member_id}/intake-links"),
    ("POST", F + "/report-schedules"),
    ("POST", F + "/report-schedules/{schedule_id}/password"),
    ("POST", "/capabilities/document/content"),
    ("POST", "/capabilities/document/meta"),
    ("POST", "/capabilities/report/content"),
    ("POST", "/capabilities/intake/catalog"),
    ("POST", "/capabilities/intake/submit"),
    ("GET", F + "/archive"),
    ("POST", F + "/archive/import"),
)
ZIP_ROWS = (
    ("GET", F + "/backup"),
    ("GET", F + "/archive"),
    ("GET", F + "/collections/{collection_id}/download"),
    ("POST", "/capabilities/document/content"),
)


def _registry():
    return limiter_registry(get_settings())


def _endpoint(policy):  # type: ignore[no-untyped-def]
    """The sealed endpoint for a historical row; for a capability row (born after the
    seal, so it carries no debt) the registered handler itself."""
    if policy.legacy_cost_debt is not None:
        return policy.legacy_cost_debt.endpoint
    from app.api.capabilities import router

    [route] = [
        r
        for r in router.routes
        if getattr(r, "path", None) == policy.key.path
        and policy.key.method in (getattr(r, "methods", None) or ())
    ]
    return f"{route.endpoint.__module__}.{route.endpoint.__qualname__}"


@pytest.mark.parametrize(("method", "path"), KDF_ROWS)
def test_every_adopted_kdf_caller_has_process_and_family_bindings(method, path):
    key = OperationKey(method, path)
    policy = reviewed_policies()[key]
    assert {"kdf.process", "kdf.family"} <= set(policy.limiter_ids)
    registry = _registry()
    for limiter in ("kdf.process", "kdf.family"):
        chains = [
            ref.call_chain
            for ref in registry[limiter].enforcement
            if ref.call_chain[:1] == (_endpoint(policy),)
        ]
        assert chains, (limiter, _endpoint(policy))
        assert all(c[-1] == "app.services.cost_admission.run_kdf" for c in chains)
    # A sealed row keeps its complete debt object: a partial resolution is not graduation.
    if not path.startswith("/capabilities/"):
        assert policy.legacy_cost_debt is not None


@pytest.mark.parametrize(("method", "path"), ZIP_ROWS)
def test_zip_rows_reference_builder_admission_not_the_removed_semaphore(method, path):
    policy = reviewed_policies()[OperationKey(method, path)]
    assert {"zip.family", "zip.process"} <= set(policy.limiter_ids)
    registry = _registry()
    for limiter in ("zip.family", "zip.process"):
        definition = registry[limiter]
        assert definition.outage_mode == "closed"
        assert definition.maximum_concurrency == (1 if limiter == "zip.family" else 2)
        assert all(
            ref.callable == "app.services.zip_build.zip_build_slot"
            for ref in definition.enforcement
        )
        assert any(ref.call_chain[:1] == (_endpoint(policy),) for ref in definition.enforcement)
    for definition in registry.values():
        for ref in definition.enforcement:
            assert "app.api.data._build_semaphore" not in ref.call_chain


def _kdf_debt_policy():
    policy = replace(cheap_policy(), cost=("kdf",))
    return policy, baseline_for(policy), debt_for(policy)


def test_an_executed_control_may_shrink_the_sealed_debt_but_not_graduate_it():
    policy, base, debt = _kdf_debt_policy()
    partial = replace(policy, limiter_ids=("fixture.kdf",), legacy_cost_debt=debt[policy.key])
    budgets = {"fixture.kdf": fixture_budget()}
    observed = observe_fixture(dependencies=(enforced_budget,))
    assert codes(observed, {partial.key: partial}, budgets=budgets, baseline=base, debt=debt) == (
        set()
    )
    # A partial row still carries debt: the launch profile rejects it.
    assert "legacy_cost_debt_at_launch" in codes(
        observed, {partial.key: partial}, budgets=budgets, baseline=base, debt=debt, launch=True
    )
    # Removing the actual call restores the missing control; it is never resolved by
    # declaration alone.
    assert "unenforced_limiter" in codes(
        observe_fixture(), {partial.key: partial}, budgets=budgets, baseline=base, debt=debt
    )


def test_a_missing_control_outside_the_sealed_approval_still_fails():
    policy, base, _ = _kdf_debt_policy()
    narrow = debt_for(policy, missing_controls=("closed-admission",))
    claimed = replace(policy, legacy_cost_debt=narrow[policy.key])
    assert "invalid_legacy_cost_debt" in codes(
        observe_fixture(), {claimed.key: claimed}, baseline=base, debt=narrow
    )
