"""Insurance hub — enhanced policies, claims, expenses (tiering, IDOR, portable round-trip)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.feature_flag import FeatureFlag
from app.models.insurance import InsuranceClaim, MedicalExpense
from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    async with db.SessionLocal() as session:
        # These CRUD/archive controls exercise an explicitly enabled insurance feature.
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "insurance"))
        if flag is None:
            flag = FeatureFlag(key="insurance")
            session.add(flag)
        flag.default_enabled, flag.rules = True, {}
        await session.commit()
    return token, unit_id, self_id


async def _policy(client, token, unit, **extra):
    body = {"insurer": "Aegis Health", **extra}
    r = await client.post(f"/families/{unit}/insurance-policies", json=body, headers=_auth(token))
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_policy_carries_enhanced_financial_fields(client):
    token, unit, _ = await _ctx(client, "pol@example.com")
    p = await _policy(
        client,
        token,
        unit,
        coverage_type="medical",
        premium=350,
        deductible=1500,
        out_of_pocket_max=6000,
        currency="USD",
    )
    assert p["deductible"] == 1500 and p["out_of_pocket_max"] == 6000
    assert p["coverage_type"] == "medical" and p["currency"] == "USD"
    # Round-trips through list (decrypted from Tier-1).
    listed = (await client.get(f"/families/{unit}/insurance-policies", headers=_auth(token))).json()
    assert listed[0]["premium"] == 350 and listed[0]["deductible"] == 1500


@pytest.mark.asyncio
async def test_claim_crud_and_amounts_are_tier1(client):
    token, unit, me = await _ctx(client, "claim@example.com")
    pol = await _policy(client, token, unit)
    created = await client.post(
        f"/families/{unit}/insurance-claims",
        json={
            "member_id": me,
            "policy_id": pol["id"],
            "service_date": "2026-06-01",
            "status": "submitted",
            "provider": "Dr Confidential",
            "billed_amount": 1234.56,
            "insurer_paid": 900,
            "patient_owes": 334.56,
            "currency": "USD",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    claim = created.json()
    assert claim["provider"] == "Dr Confidential" and claim["billed_amount"] == 1234.56

    # Tier-1: the stored ciphertext must NOT contain the provider name or amount in plaintext.
    async with db.SessionLocal() as s:
        row = await s.get(InsuranceClaim, uuid.UUID(claim["id"]))
        assert b"Dr Confidential" not in row.payload_ciphertext
        assert b"1234.56" not in row.payload_ciphertext
        assert row.status == "submitted"  # Tier-0, plaintext

    # Update the status (Tier-0) + a Tier-1 amount.
    upd = await client.patch(
        f"/families/{unit}/insurance-claims/{claim['id']}",
        json={"status": "paid", "patient_owes": 0},
        headers=_auth(token),
    )
    assert upd.status_code == 200 and upd.json()["status"] == "paid"
    assert upd.json()["patient_owes"] == 0

    listed = (await client.get(f"/families/{unit}/insurance-claims", headers=_auth(token))).json()
    assert len(listed) == 1 and listed[0]["status"] == "paid"
    # Filter by policy.
    by_pol = (
        await client.get(
            f"/families/{unit}/insurance-claims",
            params={"policy_id": pol["id"]},
            headers=_auth(token),
        )
    ).json()
    assert len(by_pol) == 1

    d = await client.delete(
        f"/families/{unit}/insurance-claims/{claim['id']}", headers=_auth(token)
    )
    assert d.status_code == 204
    assert (
        await client.get(f"/families/{unit}/insurance-claims", headers=_auth(token))
    ).json() == []


@pytest.mark.asyncio
async def test_expense_crud_and_reimbursable(client):
    token, unit, me = await _ctx(client, "exp@example.com")
    created = await client.post(
        f"/families/{unit}/medical-expenses",
        json={
            "member_id": me,
            "expense_date": "2026-06-02",
            "category": "prescription",
            "reimbursable": True,
            "amount": 42.5,
            "currency": "USD",
            "paid_to": "Corner Pharmacy",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    exp = created.json()
    assert (
        exp["amount"] == 42.5 and exp["reimbursable"] is True and exp["category"] == "prescription"
    )

    async with db.SessionLocal() as s:
        row = await s.get(MedicalExpense, uuid.UUID(exp["id"]))
        assert b"Corner Pharmacy" not in row.payload_ciphertext  # Tier-1
        assert row.category == "prescription" and row.reimbursable is True  # Tier-0

    listed = (await client.get(f"/families/{unit}/medical-expenses", headers=_auth(token))).json()
    assert len(listed) == 1 and listed[0]["paid_to"] == "Corner Pharmacy"


@pytest.mark.asyncio
async def test_claim_rejects_foreign_policy_id(client):
    """IDOR: a claim can't reference another family's policy."""
    a_token, a_unit, _ = await _ctx(client, "idor-a@example.com")
    b_token, b_unit, b_me = await _ctx(client, "idor-b@example.com")
    a_policy = await _policy(client, a_token, a_unit)  # policy in family A

    bad = await client.post(
        f"/families/{b_unit}/insurance-claims",
        json={"member_id": b_me, "policy_id": a_policy["id"], "status": "submitted"},
        headers=_auth(b_token),
    )
    assert bad.status_code == 404, bad.text  # A's policy is not found in B


@pytest.mark.asyncio
async def test_insurance_round_trips_through_portable_archive(client):
    token, unit, me = await _ctx(client, "arch-a@example.com")
    pol = await _policy(client, token, unit, deductible=2000, currency="USD")
    claim = (
        await client.post(
            f"/families/{unit}/insurance-claims",
            json={
                "member_id": me,
                "policy_id": pol["id"],
                "provider": "Dr Roundtrip",
                "billed_amount": 500,
                "status": "approved",
            },
            headers=_auth(token),
        )
    ).json()
    await client.post(
        f"/families/{unit}/medical-expenses",
        json={
            "member_id": me,
            "claim_id": claim["id"],
            "policy_id": pol["id"],
            "expense_date": "2026-06-03",
            "category": "copay",
            "amount": 25,
            "paid_to": "Clinic",
        },
        headers=_auth(token),
    )

    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
    ).content
    token2, unit2, _ = await _ctx(client, "arch-b@example.com")
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 200, imp.text
    counts = imp.json()["counts"]
    assert counts["insurance_policies"] == 1
    assert counts["insurance_claims"] == 1
    assert counts["medical_expenses"] == 1

    # Everything decrypts in the new unit, and the links were REMAPPED to the new ids.
    new_pol = (
        await client.get(f"/families/{unit2}/insurance-policies", headers=_auth(token2))
    ).json()[0]
    assert new_pol["deductible"] == 2000
    new_claim = (
        await client.get(f"/families/{unit2}/insurance-claims", headers=_auth(token2))
    ).json()[0]
    assert new_claim["provider"] == "Dr Roundtrip" and new_claim["billed_amount"] == 500
    assert new_claim["policy_id"] == new_pol["id"]  # remapped to the imported policy
    new_exp = (
        await client.get(f"/families/{unit2}/medical-expenses", headers=_auth(token2))
    ).json()[0]
    assert new_exp["amount"] == 25 and new_exp["paid_to"] == "Clinic"
    assert new_exp["claim_id"] == new_claim["id"]  # remapped to the imported claim


@pytest.mark.asyncio
async def test_claim_and_expense_updates_go_through_the_service(client):
    # The PATCH routes delegate to app.services.insurance.update_claim/update_expense, which the
    # Inbox reuses. Behaviour is unchanged: set keys, drop blanked ones.
    from app.services import insurance as svc

    token, unit, _ = await _ctx(client, "ins-svc@example.com")
    calls: list[str] = []
    real_claim, real_expense = svc.update_claim, svc.update_expense

    async def spy_claim(*a, **k):
        calls.append("claim")
        return await real_claim(*a, **k)

    async def spy_expense(*a, **k):
        calls.append("expense")
        return await real_expense(*a, **k)

    import app.api.insurance as api_mod

    api_mod.update_claim, api_mod.update_expense = spy_claim, spy_expense
    try:
        claim = (
            await client.post(
                f"/families/{unit}/insurance-claims",
                json={"provider": "City Hospital", "billed_amount": 240},
                headers=_auth(token),
            )
        ).json()
        patched = await client.patch(
            f"/families/{unit}/insurance-claims/{claim['id']}",
            json={"status": "paid", "provider": ""},
            headers=_auth(token),
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["status"] == "paid"
        assert patched.json()["provider"] is None and patched.json()["billed_amount"] == 240
        expense = (
            await client.post(
                f"/families/{unit}/medical-expenses",
                json={"expense_date": "2026-10-01", "amount": 12.5},
                headers=_auth(token),
            )
        ).json()
        patched = await client.patch(
            f"/families/{unit}/medical-expenses/{expense['id']}",
            json={"amount": 15, "category": "prescription"},
            headers=_auth(token),
        )
        assert patched.status_code == 200, patched.text
        assert (patched.json()["amount"], patched.json()["category"]) == (15, "prescription")
    finally:
        api_mod.update_claim, api_mod.update_expense = real_claim, real_expense
    assert calls == ["claim", "expense"]


async def _document(client, token, unit, member) -> str:
    resp = await client.post(
        f"/families/{unit}/documents",
        files={"file": ("eob.txt", b"Explanation of benefits", "text/plain")},
        data={"member_id": member},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()[0]["id"]


@pytest.mark.asyncio
async def test_patch_links_this_familys_policy_claim_and_document_only(client):
    # The PATCH routes check each reference through the shared family_* lookups: this
    # family's policy / claim / document links and round-trips, another family's is the route's
    # own 404 that changes nothing, and each accepted change audits one update as the user.
    token, unit, me = await _ctx(client, "ins-patch-a@example.com")
    b_token, b_unit, b_me = await _ctx(client, "ins-patch-b@example.com")
    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]

    async def created(token_, unit_, kind: str, body: dict) -> str:
        resp = await client.post(f"/families/{unit_}/{kind}", json=body, headers=_auth(token_))
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]

    policy = (await _policy(client, token, unit))["id"]
    document = await _document(client, token, unit, me)
    claim = await created(token, unit, "insurance-claims", {"provider": "City Hospital"})
    expense = await created(
        token, unit, "medical-expenses", {"expense_date": "2026-10-01", "amount": 5}
    )
    foreign = {
        "policy_id": (await _policy(client, b_token, b_unit))["id"],
        "claim_id": await created(b_token, b_unit, "insurance-claims", {"provider": "Elsewhere"}),
        "document_id": await _document(client, b_token, b_unit, b_me),
    }
    not_found = {
        "policy_id": "insurance policy not found",
        "claim_id": "insurance claim not found",
        "document_id": "document not found",
    }
    links = {
        ("insurance-claims", claim): {"policy_id": policy, "document_id": document},
        ("medical-expenses", expense): {
            "policy_id": policy,
            "claim_id": claim,
            "document_id": document,
        },
    }
    for (kind, row_id), body in links.items():
        url = f"/families/{unit}/{kind}/{row_id}"
        patched = await client.patch(url, json=body, headers=_auth(token))
        assert patched.status_code == 200, patched.text
        assert {k: patched.json()[k] for k in body} == body
        for key in body:
            refused = await client.patch(url, json={key: foreign[key]}, headers=_auth(token))
            assert (refused.status_code, refused.json().get("detail")) == (404, not_found[key])
        listed = (await client.get(f"/families/{unit}/{kind}", headers=_auth(token))).json()
        [stored] = [row for row in listed if row["id"] == row_id]
        assert {k: stored[k] for k in body} == body

    async with db.SessionLocal() as s:
        audits = (
            await s.execute(
                select(AuditLog).where(
                    AuditLog.family_id == uuid.UUID(unit),
                    AuditLog.action.in_(
                        [AuditAction.insurance_claim_update, AuditAction.medical_expense_update]
                    ),
                )
            )
        ).scalars()
        assert sorted((a.action.value, a.resource, a.actor_type, a.actor_id) for a in audits) == [
            ("insurance_claim_update", claim, ActorType.user, user_id),
            ("medical_expense_update", expense, ActorType.user, user_id),
        ]
