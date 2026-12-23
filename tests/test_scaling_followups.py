"""Scaling regression tests.

Covers: (1) the threaded per-row decrypt in the records / assessments / lab-panel list
handlers still returns correct decrypted data; (2) the humanized member/user seat 403
copy (no dead "upgrade this unit's plan"); (3) the CLI wires the RAG-reindex command.
"""

from __future__ import annotations

import uuid

import pytest

from app.models.admin_user import AdminRole, AdminUser
from app.security.passwords import hash_password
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


# nosemgrep: python.lang.security.audit.hardcoded-password-default-argument.hardcoded-password-default-argument -- test fixture password, not shipped.
async def _seed_admin(email="ops-scale@example.com", password="supersecretpw123") -> None:
    import app.db as _appdb

    async with _appdb.SessionLocal() as session:
        session.add(
            AdminUser(
                email=email,
                password_hash=hash_password(password),
                display_name="ops",
                role=AdminRole.super_admin,
            )
        )
        await session.commit()


# nosemgrep: python.lang.security.audit.hardcoded-password-default-argument.hardcoded-password-default-argument -- test fixture password, not shipped.
async def _admin_login(client, email="ops-scale@example.com", password="supersecretpw123") -> str:
    from tests.operator_cases import operator_bearer

    return await operator_bearer(client, email=email, password=password)


# --- (1) threaded per-row decrypt still returns correct data --------------------------


@pytest.mark.asyncio
async def test_records_list_decrypts_correctly(client):
    token, unit_id, self_id = await _ctx(client, "rec-scale@example.com")
    titles = {f"Condition {i}": f"body {i}" for i in range(5)}
    for title, body in titles.items():
        r = await client.post(
            f"/families/{unit_id}/records",
            json={"member_id": self_id, "record_type": "note", "title": title, "body": body},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    listed = await client.get(f"/families/{unit_id}/records", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    got = {row["title"]: row["body"] for row in listed.json()}
    assert got == titles


@pytest.mark.asyncio
async def test_assessments_list_decrypts_correctly(client):
    token, unit_id, self_id = await _ctx(client, "asmt-scale@example.com")
    phq9 = (
        await client.get(f"/families/{unit_id}/questionnaire-catalog", headers=_auth(token))
    ).json()["questionnaires"]
    phq9 = next(q for q in phq9 if q["key"] == "phq9")
    answers = {q["id"]: 1 for q in phq9["questions"]}  # all "several days" → score 9

    created = await client.post(
        f"/families/{unit_id}/assessments",
        json={
            "member_id": self_id,
            "questionnaire_key": "phq9",
            "taken_on": "2026-01-02",
            "answers": answers,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text

    listed = await client.get(
        f"/families/{unit_id}/assessments", params={"member_id": self_id}, headers=_auth(token)
    )
    assert listed.status_code == 200, listed.text
    rows = listed.json()
    assert len(rows) == 1
    assert rows[0]["score"] == 9 and rows[0]["max_score"] == 27
    assert rows[0]["answers"] == answers


@pytest.mark.asyncio
async def test_lab_panels_list_decrypts_correctly(client):
    token, unit_id, self_id = await _ctx(client, "lab-scale@example.com")
    created = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "hba1c",
            "collected_on": "2026-01-03",
            "panel_name": "HbA1c",
            "results": [{"analyte": "hba1c", "value": 6.1, "unit": "%", "ref_high": 5.7}],
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text

    listed = await client.get(f"/families/{unit_id}/lab-panels", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    panels = listed.json()
    assert len(panels) == 1
    assert panels[0]["panel_name"] == "HbA1c"
    result = panels[0]["results"][0]
    assert result["analyte"] == "hba1c" and result["value"] == 6.1 and result["flag"] == "high"


# --- (2) humanized seat-limit 403 copy ------------------------------------------------


@pytest.mark.asyncio
async def test_member_seat_limit_message_is_humanized(client):
    from app.models.family import Family

    token, unit_id, _ = await _ctx(client, "seatcopy@example.com")
    import app.db as _appdb

    async with _appdb.SessionLocal() as session:
        family = await session.get(Family, uuid.UUID(unit_id))
        family.member_seats = 1  # already 1 member (self) → at the limit
        await session.commit()

    blocked = await client.post(
        f"/families/{unit_id}/members", json={"display_name": "Mum"}, headers=_auth(token)
    )
    # A typed capacity refusal (never a 403 a client reads as "no access").
    assert blocked.status_code == 409
    detail = blocked.json()["detail"]
    assert detail["code"] == "member_limit_reached"
    assert "upgrade" not in detail["message"].lower()
    assert "operator" in detail["message"]


# --- (3) RAG-reindex CLI -------------------------------------------------


def test_cli_reindex_command_parses():
    from app.cli import _reindex, build_parser, main  # noqa: F401 — import must succeed

    fam = str(uuid.uuid4())
    args = build_parser().parse_args(["reindex", "--family", fam, "--full"])
    assert args.command == "reindex"
    assert args.family == fam
    assert args.full is True

    default = build_parser().parse_args(["reindex", "--family", fam])
    assert default.full is False
