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
        f"/families/{a_unit}/connections/{conn_id}/links",
        json={"member_id": brother},
        headers=_auth(a_token),
    )
    assert proposal.status_code == 201, proposal.text
    link = proposal.json()
    assert link["status"] == "pending"
    assert link["b_member_id"] is None

    confirmed = await client.post(
        f"/families/{b_unit}/links/{link['id']}/confirm",
        json={"member_id": b_self},
        headers=_auth(b_token),
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    assert confirmed.json()["b_member_id"] == b_self
    # Both members' display names are resolved for the UI.
    assert confirmed.json()["a_member_name"] == "Brother"
    assert confirmed.json()["b_member_name"] == "bob"  # Bob's self person

    listed = (
        await client.get(f"/families/{a_unit}/connections/{conn_id}/links", headers=_auth(a_token))
    ).json()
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
        f"/families/{a_unit}/connections/{conn['id']}/links",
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
            f"/families/{a_unit}/connections/{conn_id}/links",
            json={"member_id": brother},
            headers=_auth(a_token),
        )
    ).json()
    # The proposer (Eli) cannot confirm; only the other unit can.
    resp = await client.post(
        f"/families/{a_unit}/links/{link['id']}/confirm",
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
            f"/families/{a_unit}/connections/{conn_id}/links",
            json={"member_id": brother},
            headers=_auth(a_token),
        )
    ).json()
    # Bob tries to confirm using a member id that isn't in his unit.
    resp = await client.post(
        f"/families/{b_unit}/links/{link['id']}/confirm",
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
            f"/families/{a_unit}/connections/{conn_id}/links",
            json={"member_id": brother},
            headers=_auth(a_token),
        )
    ).json()

    # A second proposal for the same member is blocked while active.
    dup = await client.post(
        f"/families/{a_unit}/connections/{conn_id}/links",
        json={"member_id": brother},
        headers=_auth(a_token),
    )
    assert dup.status_code == 409

    removed = await client.post(
        f"/families/{b_unit}/links/{link['id']}/remove", headers=_auth(b_token)
    )
    assert removed.status_code == 200
    assert removed.json()["status"] == "removed"

    # After removal the member can be proposed again.
    again = await client.post(
        f"/families/{a_unit}/connections/{conn_id}/links",
        json={"member_id": brother},
        headers=_auth(a_token),
    )
    assert again.status_code == 201


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["propose", "confirm"])
async def test_foreign_bridge_mutations_do_not_reveal_ceremony_state(client, action):
    a, af, am = await _ctx(client, "foreign-bridge-a@example.com")
    b, bf, bm = await _ctx(client, "foreign-bridge-b@example.com")
    foreign, ff, own = await _ctx(client, "foreign-bridge-outsider@example.com")
    created = await client.post(
        f"/units/{af}/connections", headers=_auth(a), json={"target_family_id": bf}
    )
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    if action == "propose":
        response = await client.post(
            f"/families/{ff}/connections/{cid}/links",
            headers=_auth(foreign),
            json={"member_id": own},
        )
    else:
        assert (
            await client.post(f"/connections/{cid}/accept", headers=_auth(b))
        ).status_code == 200
        proposal = await client.post(
            f"/families/{af}/connections/{cid}/links", headers=_auth(a), json={"member_id": am}
        )
        lid = proposal.json()["id"]
        assert (
            await client.post(f"/families/{af}/links/{lid}/remove", headers=_auth(a))
        ).status_code == 200
        response = await client.post(
            f"/families/{ff}/links/{lid}/confirm", headers=_auth(foreign), json={"member_id": bm}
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
            f"/families/{a_unit}/connections/{conn_id}/links",
            json={"member_id": a_self},
            headers=_auth(a_token),
        )

    answers = await asyncio.wait_for(asyncio.gather(propose(), propose()), timeout=20)
    assert sorted(r.status_code for r in answers) == [201, 409], [r.text for r in answers]
    listed = (
        await pg_client.get(
            f"/families/{a_unit}/connections/{conn_id}/links", headers=_auth(a_token)
        )
    ).json()
    assert [link["status"] for link in listed] == ["pending"]


@pytest.mark.asyncio
async def test_only_admins_see_who_an_unanswered_offer_is_about(client):
    import uuid

    from app import db
    from app.models.family import Membership, Role

    a_token, a_unit, _ = await _ctx(client, "offer-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "offer-b@example.com")
    viewer, _, _ = await _ctx(client, "offer-viewer@example.com")
    viewer_id = (await client.get("/me", headers=_auth(viewer))).json()["id"]
    async with db.SessionLocal() as session:
        session.add(
            Membership(user_id=uuid.UUID(viewer_id), family_id=uuid.UUID(b_unit), role=Role.viewer)
        )
        await session.commit()
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    brother = await _member(client, a_token, a_unit, "Brother")
    link = await client.post(
        f"/families/{a_unit}/connections/{conn_id}/links",
        json={"member_id": brother},
        headers=_auth(a_token),
    )

    async def seen() -> tuple:
        [row] = (
            await client.get(
                f"/families/{b_unit}/connections/{conn_id}/links", headers=_auth(viewer)
            )
        ).json()
        return row["status"], row["a_member_name"], row["a_member_birth_year"]

    assert await seen() == ("pending", None, None)
    confirmed = await client.post(
        f"/families/{b_unit}/links/{link.json()['id']}/confirm",
        json={"member_id": b_self},
        headers=_auth(b_token),
    )
    assert confirmed.status_code == 200, confirmed.text
    assert await seen() == ("confirmed", "Brother", None)


@pytest.mark.asyncio
async def test_a_dismissed_offer_shows_nobody_who_it_was_about(client):
    a_token, a_unit, _ = await _ctx(client, "gone-a@example.com")
    b_token, b_unit, _ = await _ctx(client, "gone-b@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    person = await client.post(
        f"/families/{a_unit}/members",
        json={"display_name": "Brother", "birth_year": 1980},
        headers=_auth(a_token),
    )
    link = await client.post(
        f"/families/{a_unit}/connections/{conn_id}/links",
        json={"member_id": person.json()["id"]},
        headers=_auth(a_token),
    )
    listed = f"/families/{b_unit}/connections/{conn_id}/links"
    [row] = (await client.get(listed, headers=_auth(b_token))).json()
    assert (row["a_member_name"], row["a_member_birth_year"]) == ("Brother", 1980)
    gone = await client.post(
        f"/families/{b_unit}/links/{link.json()['id']}/remove", headers=_auth(b_token)
    )
    assert gone.status_code == 200, gone.text
    for row in (gone.json(), *(await client.get(listed, headers=_auth(b_token))).json()):
        assert row["status"] == "removed"
        assert (row["a_member_name"], row["a_member_birth_year"]) == (None, None)


@pytest.mark.asyncio
async def test_a_sealed_name_reaches_a_family_whose_key_the_server_holds(client):
    from tests.test_tno_outward_reports import _member as keyed_member

    amy, amy_self = await keyed_member(client, "mixed-amy")
    b_token, b_unit, b_self = await _ctx(client, "mixed-b@example.com")
    asked = await amy.post(f"/units/{amy.fid}/connections", {"target_family_id": b_unit})
    conn_id = asked.json()["id"]
    await client.post(f"/connections/{conn_id}/accept", headers=_auth(b_token))
    link = await amy.post(
        f"/families/{amy.fid}/connections/{conn_id}/links", {"member_id": amy_self}
    )
    assert link.status_code == 201, link.text
    confirmed = await client.post(
        f"/families/{b_unit}/links/{link.json()['id']}/confirm",
        json={"member_id": b_self},
        headers=_auth(b_token),
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["a_member_name"] == link.json()["a_member_name"]
    assert confirmed.json()["a_member_name"]


@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_link_routes_have_their_own_budgets(client, real_auth_redis):
    from uuid import UUID

    from sqlalchemy import select

    from app import db
    from app.deps import get_redis
    from app.main import app
    from app.models.family import Membership
    from app.services.ratelimit import CONNECTION_POLICIES, auth_key

    app.dependency_overrides[get_redis] = lambda: real_auth_redis
    a_token, a_unit, a_self = await _ctx(client, "limit-a@example.com")
    b_token, b_unit, b_self = await _ctx(client, "limit-b@example.com")
    conn_id = await _connect(client, a_token, a_unit, b_token, b_unit)
    path = f"/families/{a_unit}/connections/{conn_id}/links"
    async with db.SessionLocal() as session:
        users = {
            unit: await session.scalar(
                select(Membership.user_id).where(Membership.family_id == UUID(unit))
            )
            for unit in (a_unit, b_unit)
        }

    def counter(purpose: str, unit: str) -> tuple[str, int]:
        [(id, source, cap, _)] = CONNECTION_POLICIES[purpose]
        owner = users[unit] if source == "user" else unit
        return "auth:v1:connection:" + auth_key(id, str(owner)), cap

    link_id = (await client.post(path, json={"member_id": a_self}, headers=_auth(a_token))).json()[
        "id"
    ]
    confirm = f"/families/{b_unit}/links/{link_id}/confirm"
    remove = f"/families/{a_unit}/links/{link_id}/remove"

    # Someone outside the family never spends its budget, nor reaches their own.
    offered, _ = counter("link_offer", a_unit)
    before = await real_auth_redis.get(offered)
    for method, url, body in (
        ("POST", path, {"member_id": a_self}),
        ("GET", path, None),
        ("POST", remove, None),
    ):
        foreign = await client.request(method, url, json=body, headers=_auth(b_token))
        assert foreign.status_code in (403, 404)
    assert await real_auth_redis.get(offered) == before
    for purpose in ("links_read", "link_answer"):
        assert await real_auth_redis.get(counter(purpose, b_unit)[0]) is None

    for purpose, unit, token, method, url, body in (
        ("link_offer", a_unit, a_token, "POST", path, {"member_id": a_self}),
        ("links_read", a_unit, a_token, "GET", path, None),
        ("link_answer", b_unit, b_token, "POST", confirm, {"member_id": b_self}),
        ("link_answer", a_unit, a_token, "POST", remove, None),
    ):
        key, cap = counter(purpose, unit)
        await real_auth_redis.set(key, cap, ex=60)
        refused = await client.request(method, url, json=body, headers=_auth(token))
        assert refused.status_code == 429, refused.text
        assert int(await real_auth_redis.get(key)) == cap
        await real_auth_redis.delete(key)
    [link] = (await client.get(path, headers=_auth(a_token))).json()
    assert link["status"] == "pending"
