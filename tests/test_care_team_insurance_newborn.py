"""Care team directory (specialty is Tier-1, never a column), insurance
policies (renewal date is the only Tier-0 field), newborn care log (PregnancyLog
tiering), the data-quality console (ZERO boundary opens), and
the portable-archive round-trip for all three new domains."""

from __future__ import annotations

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select

from app import db
from app.models.care_provider import CareProvider
from app.models.feature_flag import FeatureFlag
from app.models.insurance import InsurancePolicy
from app.models.newborn import NewbornLog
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


# ---------------------------------------------------------------------------
# Tiering invariants
# ---------------------------------------------------------------------------


def test_provider_identity_is_not_tier0():
    """The privacy point of the care-team design: a provider's specialty (and name)
    is a condition-class discriminator, so neither may exist as a plaintext column."""
    cols = {c.key for c in sa_inspect(CareProvider).columns}
    assert "name" not in cols and "specialty" not in cols
    assert "payload_ciphertext" in cols


def test_insurance_numbers_are_not_tier0():
    cols = {c.key for c in sa_inspect(InsurancePolicy).columns}
    assert "insurer" not in cols and "policy_number" not in cols
    assert {"renewal_date", "payload_ciphertext"} <= cols


def test_newborn_details_are_not_tier0():
    cols = {c.key for c in sa_inspect(NewbornLog).columns}
    assert "side" not in cols and "volume_ml" not in cols
    assert {"kind", "started_at", "ended_at", "payload_ciphertext"} <= cols


# ---------------------------------------------------------------------------
# Care team
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_care_provider_crud_round_trip(client):
    token, unit_id, self_id = await _ctx(client, "careteam@example.com")

    r = await client.post(
        f"/families/{unit_id}/care-providers",
        json={
            "name": "Dr Elena Marsh",
            "specialty": "General practice",
            "phone": "020 7946 0810",
            "notes": "Family GP",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    provider = r.json()
    assert provider["name"] == "Dr Elena Marsh" and provider["member_id"] is None

    # Personal specialist tied to a member.
    r = await client.post(
        f"/families/{unit_id}/care-providers",
        json={"member_id": self_id, "name": "Dr Kwame Mensah", "specialty": "Endocrinology"},
        headers=_auth(token),
    )
    assert r.status_code == 201
    specialist = r.json()

    listed = (await client.get(f"/families/{unit_id}/care-providers", headers=_auth(token))).json()
    assert len(listed) == 2
    assert {p["name"] for p in listed} == {"Dr Elena Marsh", "Dr Kwame Mensah"}

    # Member filter.
    mine = (
        await client.get(
            f"/families/{unit_id}/care-providers?member_id={self_id}", headers=_auth(token)
        )
    ).json()
    assert len(mine) == 1 and mine[0]["name"] == "Dr Kwame Mensah"

    # Regression: an EDIT back to "whole family" sends member_id="" (Android's Gson drops a
    # null, so "" is the only way it can clear a typed id) — the server normalises it to NULL.
    r = await client.patch(
        f"/families/{unit_id}/care-providers/{specialist['id']}",
        json={"member_id": ""},
        headers=_auth(token),
    )
    assert r.status_code == 200 and r.json()["member_id"] is None

    # Patch: change specialty, clear notes.
    r = await client.patch(
        f"/families/{unit_id}/care-providers/{provider['id']}",
        json={"specialty": "Family medicine", "notes": ""},
        headers=_auth(token),
    )
    assert r.status_code == 200
    assert r.json()["specialty"] == "Family medicine" and r.json()["notes"] is None

    r = await client.delete(
        f"/families/{unit_id}/care-providers/{provider['id']}", headers=_auth(token)
    )
    assert r.status_code == 204
    listed = (await client.get(f"/families/{unit_id}/care-providers", headers=_auth(token))).json()
    assert len(listed) == 1


@pytest.mark.asyncio
async def test_care_provider_rejects_foreign_member(client):
    """IDOR guard: a member_id from another family is a 404, not a cross-tenant link."""
    token, unit_id, _ = await _ctx(client, "careteam-a@example.com")
    _, _, other_member = await _ctx(client, "careteam-b@example.com")
    r = await client.post(
        f"/families/{unit_id}/care-providers",
        json={"member_id": other_member, "name": "Dr X"},
        headers=_auth(token),
    )
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Insurance
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_insurance_crud_round_trip(client):
    token, unit_id, self_id = await _ctx(client, "insurance@example.com")

    r = await client.post(
        f"/families/{unit_id}/insurance-policies",
        json={
            "insurer": "Aegis Health",
            "policy_number": "FAM-482913",
            "member_number": "AH-2201-7",
            "renewal_date": "2027-03-01",
            "coverage_notes": "Dental excluded",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    policy = r.json()
    assert policy["insurer"] == "Aegis Health" and policy["renewal_date"] == "2027-03-01"

    # Patch: move renewal, clear the member number.
    r = await client.patch(
        f"/families/{unit_id}/insurance-policies/{policy['id']}",
        json={"renewal_date": "2027-04-01", "member_number": "", "member_id": self_id},
        headers=_auth(token),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["renewal_date"] == "2027-04-01"
    assert body["member_number"] is None
    assert body["member_id"] == self_id

    # Regression: the renewal date and the "covers" member both CLEAR when the edit sends "".
    # (Android's Gson omits a null, so "" is the only clear signal it can send on PATCH; the
    # server's before-validator turns a blank string into NULL for these typed fields.)
    r = await client.patch(
        f"/families/{unit_id}/insurance-policies/{policy['id']}",
        json={"renewal_date": "", "member_id": ""},
        headers=_auth(token),
    )
    assert r.status_code == 200
    assert r.json()["renewal_date"] is None
    assert r.json()["member_id"] is None

    listed = (
        await client.get(f"/families/{unit_id}/insurance-policies", headers=_auth(token))
    ).json()
    assert len(listed) == 1 and listed[0]["policy_number"] == "FAM-482913"

    r = await client.delete(
        f"/families/{unit_id}/insurance-policies/{policy['id']}", headers=_auth(token)
    )
    assert r.status_code == 204


# ---------------------------------------------------------------------------
# Newborn log
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_newborn_log_round_trip(client):
    token, unit_id, self_id = await _ctx(client, "newborn@example.com")

    # A running nursing timer (no end yet).
    r = await client.post(
        f"/families/{unit_id}/newborn-logs",
        json={
            "member_id": self_id,
            "kind": "nursing",
            "started_at": "2026-07-01T03:10:00Z",
            "side": "left",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    log = r.json()
    assert log["kind"] == "nursing" and log["side"] == "left" and log["ended_at"] is None

    # End the timer + switch sides.
    r = await client.patch(
        f"/families/{unit_id}/newborn-logs/{log['id']}",
        json={"ended_at": "2026-07-01T03:35:00Z", "side": "both"},
        headers=_auth(token),
    )
    assert r.status_code == 200
    assert r.json()["ended_at"].startswith("2026-07-01T03:35") and r.json()["side"] == "both"

    # A bottle with volume; a nappy.
    r = await client.post(
        f"/families/{unit_id}/newborn-logs",
        json={
            "member_id": self_id,
            "kind": "bottle",
            "started_at": "2026-07-01T06:00:00Z",
            "volume_ml": 90,
        },
        headers=_auth(token),
    )
    assert r.status_code == 201 and r.json()["volume_ml"] == 90
    r = await client.post(
        f"/families/{unit_id}/newborn-logs",
        json={
            "member_id": self_id,
            "kind": "diaper",
            "started_at": "2026-07-01T06:20:00Z",
            "diaper": "wet",
        },
        headers=_auth(token),
    )
    assert r.status_code == 201

    listed = (await client.get(f"/families/{unit_id}/newborn-logs", headers=_auth(token))).json()
    assert [entry["kind"] for entry in listed] == ["diaper", "bottle", "nursing"]

    # Unknown kind and inverted interval are rejected.
    r = await client.post(
        f"/families/{unit_id}/newborn-logs",
        json={"member_id": self_id, "kind": "bath", "started_at": "2026-07-01T07:00:00Z"},
        headers=_auth(token),
    )
    assert r.status_code == 422
    r = await client.post(
        f"/families/{unit_id}/newborn-logs",
        json={
            "member_id": self_id,
            "kind": "nursing",
            "started_at": "2026-07-01T08:00:00Z",
            "ended_at": "2026-07-01T07:00:00Z",
        },
        headers=_auth(token),
    )
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Data-quality console
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_data_quality_lists_stored_impossible_dates_and_loops(client):
    """Rows stored before every write path checked for them (or restored from a backup)."""
    import datetime
    import uuid

    import app.db as db
    from app.models.family import FamilyMember
    from app.models.relationship import MemberRelationship, RelationType

    token, unit_id, self_id = await _ctx(client, "quality-problems@example.com")
    fid = uuid.UUID(unit_id)
    async with db.SessionLocal() as session:
        a, b = (FamilyMember(family_id=fid, display_name=n, is_self=False) for n in "AB")
        a.birth_year, a.is_deceased, a.deceased_on = 1950, True, datetime.date(1940, 1, 1)
        session.add_all([a, b])
        await session.flush()
        for frm, to in ((a, b), (b, a)):
            session.add(
                MemberRelationship(
                    family_id=fid,
                    from_member_id=frm.id,
                    to_member_id=to.id,
                    relation_type=RelationType.parent,
                )
            )
        ids = str(a.id), str(b.id)
        await session.commit()
    r = await client.get(f"/families/{unit_id}/data-quality", headers=_auth(token))
    assert r.status_code == 200, r.text
    problems = {m["member_id"]: m["problems"] for m in r.json()["members"]}
    assert problems == {
        ids[0]: ["impossible_dates", "ancestry_loop"],
        ids[1]: ["ancestry_loop"],
        self_id: [],
    }


@pytest.mark.asyncio
async def test_data_quality_is_tier0_only(client):
    """The console must be buildable WITHOUT a boundary open — no key_unwrap may
    be audited by the call — and must report freshness + gaps from Tier-0 columns."""
    token, unit_id, self_id = await _ctx(client, "quality@example.com")
    await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "unit": "kg", "value": 71.2},
        headers=_auth(token),
    )

    before = (
        await client.get(f"/families/{unit_id}/audit?action=key_unwrap", headers=_auth(token))
    ).json()
    r = await client.get(f"/families/{unit_id}/data-quality", headers=_auth(token))
    assert r.status_code == 200, r.text
    after = (
        await client.get(f"/families/{unit_id}/audit?action=key_unwrap", headers=_auth(token))
    ).json()
    assert len(after) == len(before), "data-quality must never open the crypto boundary"

    body = r.json()
    me = next(m for m in body["members"] if m["member_id"] == self_id)
    assert me["domains"]["measurements"]["count"] == 1
    assert me["domains"]["measurements"]["last"] is not None
    # Register creates the self member without demographics.
    assert "sex" in me["missing_demographics"] and "birth_year" in me["missing_demographics"]
    assert body["overdue_events"] == 0


# ---------------------------------------------------------------------------
# Portable archive
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_care_team_insurance_and_newborn_ride_the_portable_archive(client):
    token, unit_id, self_id = await _ctx(client, "care-archive@example.com")
    await client.post(
        f"/families/{unit_id}/care-providers",
        json={"member_id": self_id, "name": "Dr Sofia Reyes", "specialty": "Neurology"},
        headers=_auth(token),
    )
    await client.post(
        f"/families/{unit_id}/insurance-policies",
        json={"insurer": "SilverCare Plus", "renewal_date": "2027-01-15"},
        headers=_auth(token),
    )
    await client.post(
        f"/families/{unit_id}/newborn-logs",
        json={
            "member_id": self_id,
            "kind": "pump",
            "started_at": "2026-07-01T05:00:00Z",
            "ended_at": "2026-07-01T05:20:00Z",
            "side": "right",
            "volume_ml": 60,
        },
        headers=_auth(token),
    )

    archive = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert archive.status_code == 200

    token2, unit2, _ = await _ctx(client, "care-restore@example.com")
    imported = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("a.zip", archive.content, "application/zip")},
        headers=_auth(token2),
    )
    assert imported.status_code == 200, imported.text
    counts = imported.json()["counts"]
    assert counts["care_providers"] == 1
    assert counts["insurance_policies"] == 1
    assert counts["newborn_logs"] == 1

    providers = (
        await client.get(f"/families/{unit2}/care-providers", headers=_auth(token2))
    ).json()
    assert providers[0]["name"] == "Dr Sofia Reyes" and providers[0]["member_id"] is not None
    policies = (
        await client.get(f"/families/{unit2}/insurance-policies", headers=_auth(token2))
    ).json()
    assert policies[0]["insurer"] == "SilverCare Plus"
    logs = (await client.get(f"/families/{unit2}/newborn-logs", headers=_auth(token2))).json()
    assert logs[0]["kind"] == "pump" and logs[0]["volume_ml"] == 60
