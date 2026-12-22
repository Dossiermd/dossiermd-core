"""End-to-end tests for cross-unit member identity links."""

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


async def _ctx(client, email: str):
    token = (await _register(client, email))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _member(client, token: str, unit_id: str, name: str) -> str:
    r = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    return r.json()["id"]


async def _connect(client, a_token, a_unit, b_token, b_unit) -> str:
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))
    return conn["id"]


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_propose_and_confirm_link(client):
    a_token, a_unit, a_self = await _ctx(client, "ada@example.com")
    b_token, b_unit, b_self = await _ctx(client, "bob@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)

    # Ada tracks "Brother" locally; that person is Bob's own self record.
    brother = await _member(client, a_token, a_unit, "Brother")

    proposal = await client.post(
        f"/connections/{conn_id}/links",
        json={"member_id": brother},
        headers=_auth(a_token),
    )
    assert proposal.status_code == 201, proposal.text
    link = proposal.json()
    assert link["status"] == "pending"
    assert link["b_member_id"] is None

    confirmed = await client.post(
        f"/links/{link['id']}/confirm",
        json={"member_id": b_self},
        headers=_auth(b_token),
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    assert confirmed.json()["b_member_id"] == b_self
    # Both members' display names are resolved for the UI.
    assert confirmed.json()["a_member_name"] == "Brother"
    assert confirmed.json()["b_member_name"] == "bob"  # Bob's self person

    listed = (await client.get(f"/connections/{conn_id}/links", headers=_auth(a_token))).json()
    assert listed[0]["a_member_name"] == "Brother" and listed[0]["b_member_name"] == "bob"


@pytest.mark.asyncio
async def test_link_requires_accepted_connection(client):
    a_token, a_unit, _ = await _ctx(client, "cas@example.com")
    b_token, b_unit, _ = await _ctx(client, "dot@example.com")
    # Pending (not accepted) connection.
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    brother = await _member(client, a_token, a_unit, "Brother")
    resp = await client.post(
        f"/connections/{conn['id']}/links",
        json={"member_id": brother},
        headers=_auth(a_token),
    )
    assert resp.status_code == 409


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_only_other_unit_can_confirm(client):
    a_token, a_unit, _ = await _ctx(client, "eli@example.com")
    b_token, b_unit, b_self = await _ctx(client, "fay@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    brother = await _member(client, a_token, a_unit, "Brother")
    link = (
        await client.post(
            f"/connections/{conn_id}/links",
            json={"member_id": brother},
            headers=_auth(a_token),
        )
    ).json()
    # The proposer (Eli) cannot confirm; only the other unit can.
    resp = await client.post(
        f"/links/{link['id']}/confirm",
        json={"member_id": brother},
        headers=_auth(a_token),
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_confirm_member_must_belong_to_other_unit(client):
    a_token, a_unit, a_self = await _ctx(client, "gus@example.com")
    b_token, b_unit, b_self = await _ctx(client, "hil@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    brother = await _member(client, a_token, a_unit, "Brother")
    link = (
        await client.post(
            f"/connections/{conn_id}/links",
            json={"member_id": brother},
            headers=_auth(a_token),
        )
    ).json()
    # Bob tries to confirm using a member id that isn't in his unit.
    resp = await client.post(
        f"/links/{link['id']}/confirm",
        json={"member_id": a_self},
        headers=_auth(b_token),
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_remove_link_frees_member_to_relink(client):
    a_token, a_unit, _ = await _ctx(client, "ida@example.com")
    b_token, b_unit, b_self = await _ctx(client, "jon@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    brother = await _member(client, a_token, a_unit, "Brother")
    link = (
        await client.post(
            f"/connections/{conn_id}/links",
            json={"member_id": brother},
            headers=_auth(a_token),
        )
    ).json()

    # A second proposal for the same member is blocked while active.
    dup = await client.post(
        f"/connections/{conn_id}/links",
        json={"member_id": brother},
        headers=_auth(a_token),
    )
    assert dup.status_code == 409

    removed = await client.post(f"/links/{link['id']}/remove", headers=_auth(b_token))
    assert removed.status_code == 200
    assert removed.json()["status"] == "removed"

    # After removal the member can be proposed again.
    again = await client.post(
        f"/connections/{conn_id}/links",
        json={"member_id": brother},
        headers=_auth(a_token),
    )
    assert again.status_code == 201


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["propose", "confirm"])
async def test_foreign_bridge_mutations_do_not_reveal_ceremony_state(client, action):
    a, af, am = await _ctx(client, "foreign-bridge-a@example.com")
    b, bf, bm = await _ctx(client, "foreign-bridge-b@example.com")
    foreign, _, own = await _ctx(client, "foreign-bridge-outsider@example.com")
    created = await client.post(
        f"/units/{af}/connections", headers=_auth(a), json={"target_family_id": bf}
    )
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    if action == "propose":
        response = await client.post(
            f"/connections/{cid}/links", headers=_auth(foreign), json={"member_id": own}
        )
    else:
        assert (
            await client.post(f"/connections/{cid}/accept", headers=_auth(b))
        ).status_code == 200
        proposal = await client.post(
            f"/connections/{cid}/links", headers=_auth(a), json={"member_id": am}
        )
        lid = proposal.json()["id"]
        assert (await client.post(f"/links/{lid}/remove", headers=_auth(a))).status_code == 200
        response = await client.post(
            f"/links/{lid}/confirm", headers=_auth(foreign), json={"member_id": bm}
        )
    assert response.status_code == 404, response.text


async def _refuses_a_second_active_link(client, tag: str) -> None:
    import uuid

    from sqlalchemy.exc import IntegrityError

    import app.db as db
    from app.models.member_link import LinkStatus, MemberLink

    a_token, a_unit, a_self = await _ctx(client, f"one-a-{tag}@example.com")
    b_token, b_unit, b_self = await _ctx(client, f"one-b-{tag}@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    a_other = await _member(client, a_token, a_unit, "Brother")
    b_other = await _member(client, b_token, b_unit, "Sister")

    async def insert(a_member: str, b_member: str | None, status: LinkStatus) -> None:
        async with db.SessionLocal() as session:
            session.add(
                MemberLink(
                    connection_id=uuid.UUID(conn_id),
                    a_family_id=uuid.UUID(a_unit),
                    a_member_id=uuid.UUID(a_member),
                    b_family_id=uuid.UUID(b_unit),
                    b_member_id=uuid.UUID(b_member) if b_member else None,
                    status=status,
                )
            )
            await session.commit()

    # Removed links are history and never count.
    for _ in range(2):
        await insert(a_self, b_self, LinkStatus.removed)
    await insert(a_self, b_self, LinkStatus.confirmed)
    with pytest.raises(IntegrityError):
        await insert(a_self, None, LinkStatus.pending)  # the proposer's person again
    with pytest.raises(IntegrityError):
        await insert(a_other, b_self, LinkStatus.confirmed)  # the confirmer's person again
    await insert(a_other, b_other, LinkStatus.confirmed)


@pytest.mark.asyncio
async def test_the_database_refuses_a_second_active_link_for_a_person(client):
    await _refuses_a_second_active_link(client, "lite")


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_postgres_refuses_a_second_active_link_for_a_person(pg_client):
    import uuid

    await _refuses_a_second_active_link(pg_client, uuid.uuid4().hex)


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_two_concurrent_proposals_for_one_person_make_one_link(pg_client):
    import asyncio
    import uuid

    tag = uuid.uuid4().hex
    a_token, a_unit, a_self = await _ctx(pg_client, f"race-a-{tag}@example.com")
    b_token, b_unit, _ = await _ctx(pg_client, f"race-b-{tag}@example.com")
    conn_id = await _connect(pg_client, a_token, a_unit, b_token, b_unit)

    async def propose():
        return await pg_client.post(
            f"/connections/{conn_id}/links", json={"member_id": a_self}, headers=_auth(a_token)
        )

    answers = await asyncio.wait_for(asyncio.gather(propose(), propose()), timeout=20)
    assert sorted(r.status_code for r in answers) == [201, 409], [r.text for r in answers]
    listed = (await pg_client.get(f"/connections/{conn_id}/links", headers=_auth(a_token))).json()
    assert [link["status"] for link in listed] == ["pending"]
