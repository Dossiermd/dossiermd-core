"""End-to-end tests: non-user relatives, relationships, hereditary records, tree."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _context(client, email: str):
    body = await _register(client, email)
    token = body["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_member = next(m for m in members if m["is_self"])
    return token, unit_id, self_member["id"]


async def _member_for_patch(client):
    token, unit_id, _ = await _context(client, "member-patch@example.com")
    response = await client.post(
        f"/families/{unit_id}/members",
        json={
            "display_name": "Synthetic person",
            "relationship_label": "Relative",
            "sex": "female",
            "birth_year": 1990,
            "birth_date": "1990-01-01",
            "is_deceased": True,
            "deceased_on": "2025-01-01",
            "deceased_on_approximate": True,
            "blood_type": "O+",
        },
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return token, unit_id, response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["display_name", "is_deceased", "deceased_on_approximate"])
async def test_member_patch_rejects_required_null_without_writing(client, field):
    import uuid

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select

    from app import db
    from app.main import app
    from app.models.family import FamilyMember

    token, unit_id, member = await _member_for_patch(client)
    url = f"/families/{unit_id}/members/{member['id']}"
    query = select(FamilyMember.__table__).where(FamilyMember.id == uuid.UUID(member["id"]))
    async with db.SessionLocal() as session:
        before = (await session.execute(query)).mappings().one()
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as requests:
        response = await requests.patch(
            url, json={"relationship_label": "Must not be saved", field: None}, headers=_auth(token)
        )
    assert response.status_code == 422, response.text
    assert any(
        error["loc"] == ["body", field]
        and "This field cannot be null. Omit it to leave it unchanged." in error["msg"]
        for error in response.json()["detail"]
    )
    async with db.SessionLocal() as session:
        assert (await session.execute(query)).mappings().one() == before
    assert (await client.get(url, headers=_auth(token))).json() == member
    omitted = await client.patch(url, json={}, headers=_auth(token))
    assert omitted.status_code == 200, omitted.text
    assert omitted.json() == member
    async with db.SessionLocal() as session:
        assert (await session.execute(query)).mappings().one() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field",
    [
        "relationship_label",
        "sex",
        "birth_year",
        "birth_date",
        "deceased_on",
        "blood_type",
        "cause_of_death",
    ],
)
async def test_member_patch_preserves_nullable_field_behavior(client, field):
    token, unit_id, member = await _member_for_patch(client)
    url = f"/families/{unit_id}/members/{member['id']}"
    response = await client.patch(url, json={field: None}, headers=_auth(token))
    assert response.status_code == 200, response.text
    expected = member if field == "cause_of_death" else {**member, field: None}
    assert response.json() == expected
    assert (await client.get(url, headers=_auth(token))).json() == expected


@pytest.mark.asyncio
async def test_record_non_login_relative_with_hereditary_condition(client):
    token, unit_id, me = await _context(client, "alex@example.com")

    # Record a parent who is not a user of the system.
    dad = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Dad", "relationship_label": "Father", "sex": "male"},
        headers=_auth(token),
    )
    assert dad.status_code == 201, dad.text
    dad_id = dad.json()["id"]
    assert dad.json()["is_self"] is False

    # "My father has diabetes" — a hereditary condition recorded against him.
    rec = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": dad_id,
            "record_type": "condition",
            "title": "Type 2 Diabetes",
            "is_hereditary": True,
            "inheritance_pattern": "multifactorial",
        },
        headers=_auth(token),
    )
    assert rec.status_code == 201, rec.text
    assert rec.json()["is_hereditary"] is True
    assert rec.json()["inheritance_pattern"] == "multifactorial"
    assert rec.json()["title"] == "Type 2 Diabetes"


@pytest.mark.asyncio
async def test_build_local_tree_with_degrees(client):
    token, unit_id, me = await _context(client, "bea@example.com")

    async def add_member(name: str) -> str:
        r = await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": name},
            headers=_auth(token),
        )
        return r.json()["id"]

    dad = await add_member("Dad")
    mom = await add_member("Mom")
    grandpa = await add_member("Grandpa")

    async def relate(frm: str, to: str, t: str) -> None:
        r = await client.post(
            f"/families/{unit_id}/relationships",
            json={"from_member_id": frm, "to_member_id": to, "relation_type": t},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    await relate(dad, me, "parent")
    await relate(mom, me, "parent")
    await relate(grandpa, dad, "parent")

    tree = (await client.get(f"/families/{unit_id}/tree", headers=_auth(token))).json()
    degree = {n["id"]: n["degree"] for n in tree["nodes"]}
    assert tree["root_member_id"] == me
    assert degree[me] == 0
    assert degree[dad] == 1
    assert degree[mom] == 1
    assert degree[grandpa] == 2
    assert len(tree["edges"]) == 3


@pytest.mark.asyncio
async def test_duplicate_symmetric_relationship_rejected(client):
    token, unit_id, me = await _context(client, "cleo@example.com")
    sib = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Sib"},
            headers=_auth(token),
        )
    ).json()["id"]
    first = await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": me, "to_member_id": sib, "relation_type": "sibling"},
        headers=_auth(token),
    )
    assert first.status_code == 201
    # Reverse direction of a symmetric edge is the same relationship.
    dup = await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": sib, "to_member_id": me, "relation_type": "sibling"},
        headers=_auth(token),
    )
    assert dup.status_code == 409


@pytest.mark.asyncio
async def test_cannot_relate_member_to_itself(client):
    token, unit_id, me = await _context(client, "dan@example.com")
    resp = await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": me, "to_member_id": me, "relation_type": "sibling"},
        headers=_auth(token),
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_update_member_and_cannot_delete_self(client):
    token, unit_id, me = await _context(client, "evan@example.com")
    patched = await client.patch(
        f"/families/{unit_id}/members/{me}",
        json={"birth_year": 1990, "is_deceased": False},
        headers=_auth(token),
    )
    assert patched.status_code == 200
    assert patched.json()["birth_year"] == 1990

    # deceased_on round-trips (the "1941–2025" lifespan datum).
    patched = await client.patch(
        f"/families/{unit_id}/members/{me}",
        json={"is_deceased": True, "deceased_on": "2025-03-01"},
        headers=_auth(token),
    )
    assert patched.status_code == 200
    assert patched.json()["deceased_on"] == "2025-03-01"

    resp = await client.request(
        "DELETE",
        f"/families/{unit_id}/members/{me}",
        json={"password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert resp.status_code == 409  # the owner's self record is protected


@pytest.mark.asyncio
async def test_members_isolated_between_units(client):
    a_token, a_unit, _ = await _context(client, "fin@example.com")
    b_token, b_unit, _ = await _context(client, "gail@example.com")
    # Fin cannot list Gail's members.
    resp = await client.get(f"/families/{b_unit}/members", headers=_auth(a_token))
    assert resp.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("target_role", ["member", "admin", "owner"])
@pytest.mark.parametrize(
    "operation", ["delete", "full_copy", "placeholder", "placeholder_hereditary"]
)
async def test_admin_cannot_destroy_another_logins_nonroot_person(
    client, mail, monkeypatch, target_role, operation
):
    from app.api import members, units
    from tests.claim_helpers import claim_case, issue_grant, person_url
    from tests.erasure_helpers import _add_record, committed_rows
    from tests.test_journal_visibility import _write

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    claimed = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    if target_role != "member":
        elevated = await client.patch(
            f"/families/{case['fid']}/memberships/{case['uid']}",
            headers=_auth(case["owner"]),
            json={"role": target_role},
        )
        assert elevated.status_code == 200, elevated.text
    await _write(client, case["claimant"], case["fid"], case["mid"])
    await _add_record(client, case["claimant"], case["fid"], case["mid"], "Private history")
    await mail.flush()
    before_mail = list(mail.sent)
    before = await committed_rows()

    def forbidden(*args, **kwargs):
        pytest.fail("refusal must precede archive/key preparation, decryption and erasure")

    monkeypatch.setattr(units, "prepare_move_out", forbidden)
    monkeypatch.setattr(members, "cut_person", forbidden)
    if operation == "delete":
        response = await client.request(
            "DELETE",
            person_url(case),
            json={"password": "correct horse battery staple"},
            headers=_auth(case["owner"]),
        )
    else:
        response = await client.post(
            person_url(case) + "/move-out",
            headers=_auth(case["owner"]),
            json={
                "retention": operation,
                "create_connection": False,
                "password": "correct horse battery staple",
            },
        )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "code": "person_has_login",
        "message": "This person has their own login. They can leave this family from "
        "Settings → Families and choose what stays.",
    }
    assert await committed_rows() == before
    await mail.flush()
    assert mail.sent == before_mail
    assert (await client.get("/me", headers=_auth(case["claimant"]))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["delete", "move"])
async def test_destructive_person_lookup_keeps_foreign_login_absent(client, operation):
    token, fid, _ = await _context(client, "foreign-person-actor@example.com")
    _, _, foreign = await _context(client, "foreign-person-subject@example.com")
    path = f"/families/{fid}/members/{foreign}"
    response = (
        (
            await client.request(
                "DELETE",
                path,
                json={"password": "correct horse battery staple"},
                headers=_auth(token),
            )
        )
        if operation == "delete"
        else (
            await client.post(
                path + "/move-out",
                headers=_auth(token),
                json={"password": "correct horse battery staple"},
            )
        )
    )
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_admin_can_still_delete_a_managed_person(client):
    token, fid, _ = await _context(client, "managed-delete@example.com")
    person = await client.post(
        f"/families/{fid}/members", headers=_auth(token), json={"display_name": "Managed"}
    )
    assert person.status_code == 201, person.text
    response = await client.request(
        "DELETE",
        f"/families/{fid}/members/{person.json()['id']}",
        json={"password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert response.status_code == 202, response.text


@pytest.mark.asyncio
async def test_sleep_target_roundtrip(client):
    token, unit_id, self_id = await _context(client, "sleep-target@example.com")
    url = f"/families/{unit_id}/members/{self_id}"

    async def stored() -> int | None:
        members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
        return next(m for m in members if m["id"] == self_id)["sleep_target_min"]

    assert await stored() is None
    r = await client.patch(url, json={"sleep_target_min": 420}, headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["sleep_target_min"] == 420
    assert await stored() == 420
    # An unrelated edit leaves it alone.
    await client.patch(url, json={"relationship_label": "Me"}, headers=_auth(token))
    assert await stored() == 420
    # 0 clears to the default (Android's Gson omits nulls, so 0 is the clear signal).
    r = await client.patch(url, json={"sleep_target_min": 0}, headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["sleep_target_min"] is None
    assert await stored() is None
    for bad in (100, 239, 841, 900, -5):
        r = await client.patch(url, json={"sleep_target_min": bad}, headers=_auth(token))
        assert r.status_code == 422, (bad, r.text)
    assert await stored() is None


@pytest.mark.asyncio
async def test_sleep_target_viewer_cannot_edit(client, *, mail):
    from tests.test_roles import _add_co_member

    token, unit_id, self_id = await _context(client, "sleep-target-own@example.com")
    viewer = await _add_co_member(
        client, token, unit_id, "sleep-target-viewer@example.com", "viewer", mail=mail
    )
    r = await client.patch(
        f"/families/{unit_id}/members/{self_id}",
        json={"sleep_target_min": 420},
        headers=_auth(viewer),
    )
    assert r.status_code == 403
