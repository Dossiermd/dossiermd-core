"""Account admission owns exactly these sealed operations, regardless of later inventory growth."""

from pathlib import Path

import pytest

from app.config import Settings
from scripts.generate_route_policy import load_baseline, load_debt, load_review, reviewed_policies
from scripts.limiter_policy import limiter_registry
from scripts.route_policy import PASSWORD_KDF_RETIRED, OperationKey, missing_budget_controls

pytestmark = pytest.mark.security_foundation

DIRECTORY = Path(__file__).parent / "snapshots"
OWNED_OPERATIONS = frozenset(
    OperationKey(method, path)
    for method, path in (
        ("DELETE", "/auth/passkeys/{passkey_id}"),
        ("GET", "/auth/2fa/status"),
        ("GET", "/auth/country-availability"),
        ("GET", "/auth/passkeys"),
        *(
            ("POST", path)
            for path in (
                "/auth/2fa/disable",
                "/auth/2fa/enable",
                "/auth/2fa/setup",
                "/auth/2fa/verify",
                "/auth/change-email",
                "/auth/close-account",
                "/auth/demo-session",
                "/auth/email/confirm",
                "/auth/email/resend",
                "/auth/email/verify",
                "/auth/logout",
                "/auth/passkeys/login/begin",
                "/auth/passkeys/login/complete",
                "/auth/passkeys/register/begin",
                "/auth/passkeys/register/complete",
                "/auth/refresh",
                "/auth/register/resend",
                "/auth/request-reset",
                "/families/{family_id}/erase",
                "/families/{family_id}/leave",
                "/me/api-tokens",
            )
        ),
    )
)


# Retired token routes and the password-based sign-in, sign-up and recovery among the sealed
# account-admission operations.
REMOVED = frozenset(
    {
        OperationKey("GET", "/invitations/lookup"),
        OperationKey("POST", "/auth/email/verify-link"),
        OperationKey("POST", "/auth/reset-password"),
        OperationKey("POST", "/auth/change-password"),
        OperationKey("POST", "/auth/login"),
        OperationKey("POST", "/auth/recover-account"),
        OperationKey("POST", "/auth/register"),
        OperationKey("POST", "/auth/register-and-accept"),
        OperationKey("POST", "/auth/register-and-graduate"),
        OperationKey("POST", "/auth/register/verify"),
    }
)


def test_live_cost_debt_is_retired():
    owned = [
        p
        for p in reviewed_policies().values()
        if p.legacy_cost_debt is not None
        and p.legacy_cost_debt.owner_package == "account-admission"
    ]
    assert owned == []


def test_every_sealed_owned_operation_is_controlled_or_removed():
    debt = load_debt(DIRECTORY / "route-policy-legacy-debt.json")
    baseline = load_baseline(DIRECTORY / "route-policy-baseline.json")
    assert len(OWNED_OPERATIONS) == 25
    assert not REMOVED & reviewed_policies().keys()
    assert OWNED_OPERATIONS | REMOVED == {
        k for k, d in debt.items() if d.owner_package == "account-admission"
    }
    review, _ = load_review(DIRECTORY / "route-policy-review.json")
    budgets = limiter_registry(Settings())
    for key in OWNED_OPERATIONS:
        assert key in reviewed_policies(), key
        policy = review[key]
        assert policy.legacy_cost_debt is None, key
        expected_cost = baseline[key].cost
        if key in PASSWORD_KDF_RETIRED:
            # The OPAQUE proof replaced the server-side password hash.
            expected_cost = tuple(cost for cost in expected_cost if cost != "kdf")
        assert policy.cost == expected_cost, key
        assert not missing_budget_controls(
            policy, tuple(budgets[i] for i in policy.limiter_ids), policy.payload_bounds
        ), key


@pytest.mark.parametrize("key", sorted(k for k in OWNED_OPERATIONS if k.method != "GET"))
def test_every_owned_write_has_a_64_kib_received_body_bound(key):
    review, _ = load_review(DIRECTORY / "route-policy-review.json")
    assert any(
        b.requirement == "body-limit"
        and b.maximum == 65536
        and b.enforcement.callable == "app.main.PublicBodyCapMiddleware"
        for b in review[key].payload_bounds
    ), key


def test_generator_cannot_retire_debt_by_deleting_an_owned_route():
    from scripts.generate_route_policy import InventoryError, generate
    from tests.shared_inventory import registered_inventory

    observed = tuple(
        row for row in registered_inventory() if row.key != OperationKey("POST", "/auth/logout")
    )
    with pytest.raises(InventoryError, match="missing_owned_operation"):
        generate(observed, budgets=limiter_registry(Settings()))


def test_reviewed_owned_operations_have_exact_bounded_bindings():
    from scripts.generate_route_policy import load_baseline
    from scripts.route_policy import validate_policies
    from tests.shared_inventory import registered_inventory

    review, _ = load_review(DIRECTORY / "route-policy-review.json")
    budgets = limiter_registry(Settings())
    violations = validate_policies(
        registered_inventory(),
        review,
        budgets=budgets,
        baseline=load_baseline(DIRECTORY / "route-policy-baseline.json"),
        debt=load_debt(DIRECTORY / "route-policy-legacy-debt.json"),
    )
    assert not [v for v in violations if v.operation in OWNED_OPERATIONS]
    for key in OWNED_OPERATIONS:
        for id in review[key].limiter_ids:
            budget = budgets[id]
            assert budget.outage_mode == "closed", (key, id)
            assert budget.wait_deadline_seconds == 1, (key, id)
    for path in ("/auth/passkeys/login/complete", "/auth/passkeys/register/complete"):
        policy = review[OperationKey("POST", path)]
        assert {b.maximum for b in policy.payload_bounds if b.requirement == "decoded-limit"} == {
            65536,
            16384,
        }
        assert "auth.work.process" in policy.limiter_ids
    assert budgets["auth.work.process"].maximum_concurrency == 2
    assert budgets["auth.work.family"].maximum_concurrency == 1
    # Invitation proofs moved graduation work from the 202 starter to proof completion.
    for path in ("/auth/opaque/invitations/finish", "/families/{family_id}/leave"):
        assert "auth.work.family" in review[OperationKey("POST", path)].limiter_ids


def test_invitation_completion_keeps_both_starters_expensive_costs():
    debt = load_debt(DIRECTORY / "route-policy-legacy-debt.json")
    review, _ = load_review(DIRECTORY / "route-policy-review.json")
    completion = review[OperationKey("POST", "/auth/opaque/invitations/finish")]
    for path in ("/auth/register-and-accept", "/auth/register-and-graduate"):
        assert set(debt[OperationKey("POST", path)].cost) <= set(completion.cost)
    assert {"kdf.process", "kdf.family", "auth.work.process", "auth.work.family"} <= set(
        completion.limiter_ids
    )


def test_owner_enrollment_continuation_binds_its_global_admission():
    review, _ = load_review(DIRECTORY / "route-policy-review.json")
    policy = review[OperationKey("POST", "/auth/passkeys/register/complete")]
    assert "anonymous.global" in policy.limiter_ids
    budget = limiter_registry(Settings())["anonymous.global"]
    chain = (
        "app.api.passkeys.register_complete",
        "app.services.passkeys.complete_registration",
        "app.services.ratelimit._admit_global",
        "app.services.cost_admission.admit_anonymous",
    )
    assert any(
        ref.call_chain == chain
        and ref.phase == "post-proof"
        and ref.regression_node
        == "tests/test_auth_owner_enrollment.py::test_real_redis_owner_enrollment_continuation[False]"
        for ref in budget.enforcement
    )


@pytest.mark.parametrize(
    "ceremony,route", [("registration", "register"), ("authentication", "login")]
)
def test_passkey_decoded_field_evidence_binds_http_denial(ceremony, route):
    review, _ = load_review(DIRECTORY / "route-policy-review.json")
    policy = review[OperationKey("POST", f"/auth/passkeys/{route}/complete")]
    field_bound = next(
        bound
        for bound in policy.payload_bounds
        if bound.requirement == "decoded-limit" and bound.maximum == 16384
    )
    assert field_bound.enforcement.regression_node == (
        "tests/test_auth_admission_routes.py::test_passkey_wire_fields_deny_before_verifier"
        f"[field-size-overwritten-{ceremony}]"
    )
