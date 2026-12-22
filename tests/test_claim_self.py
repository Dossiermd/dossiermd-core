"""Claim-self: "that imported person is me".

Seeding a fresh account from a portable archive imports everyone as a *managed* person, so
the new login is still attached to the empty placeholder its registration created. Claiming
points the login at the imported person and retires the placeholder — but only ever when the
placeholder is genuinely empty, so no history can be lost to it.
"""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.claim_helpers import authorize_claim, verify_current_login
from tests.invitation_helpers import complete_invite_signup
from tests.recent_auth_cases import proof_headers


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]} unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _add_co_member(client, owner_token, unit_id, email, role, *, mail) -> str:
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": email, "role": role},
        headers=_auth(owner_token),
    )
    assert inv.status_code == 201, inv.text
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": inv.json()["token"],
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _seeded_archive(client, email: str) -> bytes:
    """An archive from a unit whose owner exported themselves + a relative."""
    token, unit_id, self_id = await _ctx(client, email)
    h = _auth(token)
    await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Mum", "relationship_label": "Mother"},
        headers=h,
    )
    await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "condition", "title": "Asthma"},
        headers=h,
    )
    return (
        await client.get(
            f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
        )
    ).content


@pytest.mark.asyncio
async def test_import_suggests_a_self_and_claiming_it_retires_the_placeholder(client, mail):
    archive = await _seeded_archive(client, "claim-src@example.com")

    token, unit_id, placeholder_id = await _ctx(client, "claim-dst@example.com")
    h = _auth(token)
    imp = await client.post(
        f"/families/{unit_id}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h,
    )
    assert imp.status_code == 200, imp.text
    result = imp.json()
    assert result["counts"]["members"] == 2
    assert len(result["created_member_ids"]) == 2
    suggested = result["suggested_self_member_id"]
    assert suggested in result["created_member_ids"]
    # Imported people are managed — nothing is claimed automatically.
    before = (await client.get(f"/families/{unit_id}/members", headers=h)).json()
    assert len(before) == 3
    assert next(m for m in before if m["id"] == suggested)["user_id"] is None

    await verify_current_login(client, mail, token)
    adult = await client.patch(
        f"/families/{unit_id}/members/{suggested}", headers=h, json={"birth_year": 1990}
    )
    assert adult.status_code == 200, adult.text
    legacy = await client.post(f"/families/{unit_id}/members/{suggested}/claim-self", headers=h)
    assert legacy.status_code == 409 and legacy.json()["detail"]["code"] == "claim_unavailable"
    # A remembered connector deletion is not data the placeholder has.
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.integration import ConnectorDeletion

    async with db.SessionLocal() as session:
        session.add(
            ConnectorDeletion(
                family_id=uuid.UUID(unit_id),
                member_id=uuid.UUID(placeholder_id),
                provider="oura",
                item_key="oura:1",
            )
        )
        await session.commit()
    grant = await authorize_claim(client, mail, token, unit_id, suggested, adult_year=1990)
    claimed = await client.post(
        f"/families/{unit_id}/members/{suggested}/claim-self",
        headers=h,
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["id"] == suggested
    assert claimed.json()["is_self"] is True
    # It follows the login to the claimed person, so a reconnect does not bring the item back.
    async with db.SessionLocal() as session:
        kept = (await session.scalars(select(ConnectorDeletion))).all()
    assert [(str(k.member_id), k.item_key) for k in kept] == [(suggested, "oura:1")]

    after = (await client.get(f"/families/{unit_id}/members", headers=h)).json()
    assert {m["id"] for m in after} == {m["id"] for m in before} - {placeholder_id}
    me = next(m for m in after if m["id"] == suggested)
    assert me["is_self"] is True and me["user_id"] is not None
    assert [m["id"] for m in after if m["is_self"]] == [suggested]

    # The tree roots on the claimed person now that the placeholder is gone.
    tree = (await client.get(f"/families/{unit_id}/tree", headers=h)).json()
    assert tree["root_member_id"] == suggested
    assert placeholder_id not in {n["id"] for n in tree["nodes"]}

    # The imported history is readable under the claimed identity.
    records = (await client.get(f"/families/{unit_id}/records", headers=h)).json()
    assert [r["title"] for r in records] == ["Asthma"]
    assert records[0]["member_id"] == suggested


@pytest.mark.asyncio
async def test_claiming_is_refused_when_the_placeholder_already_has_data(client, mail):
    """Claiming deletes the placeholder, so it must be empty. A placeholder with history is a
    person-merge, which this deliberately refuses instead of guessing at."""
    archive = await _seeded_archive(client, "claim-busy-src@example.com")

    token, unit_id, placeholder_id = await _ctx(client, "claim-busy-dst@example.com")
    h = _auth(token)
    logged = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": placeholder_id, "metric_type": "weight", "unit": "kg", "value": 80.4},
        headers=h,
    )
    assert logged.status_code == 201, logged.text

    imp = await client.post(
        f"/families/{unit_id}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=h,
    )
    suggested = imp.json()["suggested_self_member_id"]
    grant = await authorize_claim(client, mail, token, unit_id, suggested, adult_year=1990)
    blocked = await client.post(
        f"/families/{unit_id}/members/{suggested}/claim-self",
        headers=h,
        json={"grant_token": grant["token"]},
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"].startswith("self_not_empty")
    # Nothing moved: the placeholder is still the caller's person, keeping its measurement.
    members = (await client.get(f"/families/{unit_id}/members", headers=h)).json()
    assert next(m for m in members if m["id"] == placeholder_id)["user_id"] is not None
    assert next(m for m in members if m["id"] == suggested)["user_id"] is None


@pytest.mark.asyncio
async def test_claiming_a_person_who_already_has_a_login_is_refused(client):
    token, unit_id, self_id = await _ctx(client, "claim-taken@example.com")
    taken = await client.post(
        f"/families/{unit_id}/members/{self_id}/claim-self", headers=_auth(token)
    )
    assert taken.status_code == 409, taken.text
    assert taken.json()["detail"]["code"] == "person_has_login"


@pytest.mark.asyncio
async def test_claiming_an_identity_linked_person_is_refused(client, *, mail):
    """A person bridged to a connected unit isn't ours to claim — their record lives there.

    The realistic way to get one: someone GRADUATES out of this family (taking their record
    to their own account) with the auto-connect on, which leaves a placeholder here that is
    identity-linked to their new self. Claiming that placeholder would silently point a
    second login at a person who now belongs to another unit. Mirrors the same refusal in
    delete_member and the graduation invite."""
    token, unit_id, _self_id = await _ctx(client, "claim-linked-owner@example.com")
    h = _auth(token)
    kid = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Grown Kid", "relationship_label": "Son"},
        headers=h,
    )
    assert kid.status_code == 201, kid.text
    invite = await client.post(
        f"/families/{unit_id}/members/{kid.json()['id']}/graduation-invite",
        json={"email": "grown-kid@example.com", "create_connection": True},
        headers=h,
    )
    assert invite.status_code == 201, invite.text
    graduated = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": "correct horse battery staple",
            "country": "GB",
        },
    )
    assert graduated.status_code == 201, graduated.text

    # The placeholder they left behind is unclaimed, but linked — so it can't be claimed.
    resp = await client.post(
        f"/families/{unit_id}/members/{kid.json()['id']}/claim-self", headers=h
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "claim_unavailable"


@pytest.mark.asyncio
async def test_claiming_a_member_of_another_family_is_a_404(client):
    """The path family_id is authoritative — a member id from elsewhere must not resolve."""
    _other_token, _other_unit, other_member = await _ctx(client, "claim-other@example.com")
    token, unit_id, _ = await _ctx(client, "claim-mine@example.com")

    resp = await client.post(
        f"/families/{unit_id}/members/{other_member}/claim-self", headers=_auth(token)
    )
    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_co_member_claim_does_not_promote_a_second_root(client, *, mail):
    """A co-member's own placeholder (added via a plain invite, no member_id) is never the
    stored root — so claiming a person through it must NOT set the stored is_self column,
    or the claimed person becomes a second permanent root: undeletable (member.is_self
    hard-409s DELETE .../members/{id}) and confusing to every is_self.desc() heuristic. The
    per-caller is_self in the response must still read True for the claimer."""
    owner, unit_id, _owner_self_id = await _ctx(client, "claim-comember-owner@example.com")
    member_token = await _add_co_member(
        client, owner, unit_id, "claim-comember@example.com", "member", mail=mail
    )
    person = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Uncle Bob"},
            headers=_auth(owner),
        )
    ).json()

    grant = await authorize_claim(
        client, mail, member_token, unit_id, person["id"], issuer=owner, adult_year=1990
    )
    claimed = await client.post(
        f"/families/{unit_id}/members/{person['id']}/claim-self",
        headers=_auth(member_token),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    # Per-caller: the claimer sees themself as "you" even though the stored root is untouched.
    assert claimed.json()["is_self"] is True

    # Stored root identity is independent of the caller-relative response.
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.family import FamilyMember

    async with db.SessionLocal() as session:
        rows = (
            await session.scalars(
                select(FamilyMember).where(FamilyMember.family_id == uuid.UUID(unit_id))
            )
        ).all()
        assert sum(row.is_self for row in rows) == 1
        assert not next(row for row in rows if str(row.id) == person["id"]).is_self
    refused = await client.request(
        "DELETE",
        f"/families/{unit_id}/members/{person['id']}",
        json={"password": "correct horse battery staple"},
        headers=_auth(owner),
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "person_has_login"


@pytest.mark.asyncio
async def test_viewers_cannot_claim(client, *, mail):
    owner, unit_id, _ = await _ctx(client, "claim-owner@example.com")
    person = (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": "Mum"},
            headers=_auth(owner),
        )
    ).json()
    viewer = await _add_co_member(
        client, owner, unit_id, "claim-viewer@example.com", "viewer", mail=mail
    )

    blocked = await client.post(
        f"/families/{unit_id}/members/{person['id']}/claim-self", headers=_auth(viewer)
    )
    assert blocked.status_code == 403, blocked.text
