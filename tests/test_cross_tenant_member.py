"""Cross-tenant IDOR sweep over the member-scoped write endpoints.

Security invariant #2 (CLAUDE.md): "Member-scoped resources check the path family_id — never
key a query on a caller-supplied member_id alone." Every one of these endpoints takes a body
`member_id` under a `/families/{family_id}/...` path. This sweep posts family-A's member_id
under family-B's path (as B) and asserts it's rejected — a regression on any single endpoint
(dropping the `member.family_id == family_id` guard) would otherwise pass CI and leak/attach
data across tenants.

Each endpoint is checked two ways: a POSITIVE control with B's OWN member (proving the body is
valid, so a rejection can't be a false pass from a 422), then the cross-tenant attempt.
"""

from __future__ import annotations

import datetime

import pytest

from tests.account_acceptance import valid_acceptance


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
    return token, unit_id, self_id


@pytest.mark.asyncio
async def test_member_scoped_writes_reject_cross_tenant_member_id(client):
    a_token, a_unit, a_self = await _ctx(client, "tenant-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "tenant-b@example.com")
    today = datetime.date.today().isoformat()

    # phq9 answers for the assessments endpoint (Tier-0 catalog is identical per family).
    cat = (
        await client.get(f"/families/{b_unit}/questionnaire-catalog", headers=_auth(b_token))
    ).json()["questionnaires"]
    phq9 = next(q for q in cat if q["key"] == "phq9")
    answers = {q["id"]: 0 for q in phq9["questions"]}

    # (endpoint, http method, body-builder taking the member_id to attach to).
    endpoints = [
        (
            "measurements",
            "post",
            lambda mid: {"member_id": mid, "metric_type": "weight", "unit": "kg", "value": 80},
        ),
        (
            "doses",
            "post",
            lambda mid: {
                "member_id": mid,
                "name": "Ibuprofen",
                "amount": 400,
                "unit": "mg",
                "kind": "medication",
            },
        ),
        (
            "lab-panels",
            "post",
            lambda mid: {
                "member_id": mid,
                "panel_type": "hba1c",
                "panel_name": "HbA1c",
                "collected_on": today,
                "results": [{"analyte": "hba1c", "value": 6.1, "unit": "%", "ref_high": 5.7}],
            },
        ),
        (
            "supplements",
            "post",
            lambda mid: {
                "member_id": mid,
                "kind": "supplement",
                "name": "Vitamin D",
                "dose": 1000,
                "dose_unit": "iu",
                "frequency": "daily",
            },
        ),
        (
            "food-entries",
            "post",
            lambda mid: {
                "member_id": mid,
                "logged_on": today,
                "meal": "breakfast",
                "name": "Cereal",
                "nutrients": {"calories": 200},
            },
        ),
        (
            "measurement-annotations",
            "post",
            lambda mid: {
                "member_id": mid,
                "metric_type": "blood_glucose",
                "at": "2026-06-01T09:00:00Z",
                "note": "x",
            },
        ),
        (
            "metric-ranges",
            "put",
            lambda mid: {
                "member_id": mid,
                "metric_type": "blood_glucose",
                "unit": "mmol/L",
                "low": 4.0,
                "high": 7.0,
                "target": 5.5,
            },
        ),
        (
            "assessments",
            "post",
            lambda mid: {
                "member_id": mid,
                "questionnaire_key": "phq9",
                "taken_on": "2026-06-01",
                "answers": answers,
            },
        ),
    ]

    for name, method, build in endpoints:
        call = client.post if method == "post" else client.put
        url = f"/families/{b_unit}/{name}"

        # Positive control: B writing to B's own member with a valid body must succeed.
        ok = await call(url, json=build(b_self), headers=_auth(b_token))
        assert 200 <= ok.status_code < 300, (
            f"{name}: sanity body rejected ({ok.status_code}) {ok.text}"
        )

        # IDOR: B attaching the write to family-A's member under B's path must be rejected.
        bad = await call(url, json=build(a_self), headers=_auth(b_token))
        assert bad.status_code in (403, 404), (
            f"{name}: accepted a cross-tenant member_id (got {bad.status_code}) — IDOR"
        )
