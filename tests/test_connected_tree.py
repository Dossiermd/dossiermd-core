"""End-to-end test for the multi-family (cross-unit) tree assembly."""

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


async def _member(client, token, unit_id, name) -> str:
    r = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    return r.json()["id"]


async def _relate(client, token, unit_id, frm, to, t) -> None:
    r = await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": frm, "to_member_id": to, "relation_type": t},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text


async def _connect_and_link(client, a_token, a_unit, a_member, b_token, b_unit, b_member) -> None:
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))
    link = (
        await client.post(
            f"/families/{a_unit}/connections/{conn['id']}/links",
            json={"member_id": a_member},
            headers=_auth(a_token),
        )
    ).json()
    confirm = await client.post(
        f"/families/{b_unit}/links/{link['id']}/confirm",
        json={"member_id": b_member},
        headers=_auth(b_token),
    )
    assert confirm.status_code == 200, confirm.text


@pytest.mark.asyncio
async def test_degree_propagates_across_linked_units(client):
    # Me (Ann) -> Dad. Dad has his own unit (Bob), where his father (Grandpa) lives.
    a_token, a_unit, ann = await _ctx(client, "ann@example.com")
    b_token, b_unit, bob_self = await _ctx(client, "bob@example.com")

    dad_in_a = await _member(client, a_token, a_unit, "Dad")
    await _relate(client, a_token, a_unit, dad_in_a, ann, "parent")

    grandpa = await _member(client, b_token, b_unit, "Grandpa")
    await _relate(client, b_token, b_unit, grandpa, bob_self, "parent")

    # Link: Ann's "Dad" IS Bob (Bob's self record).
    await _connect_and_link(client, a_token, a_unit, dad_in_a, b_token, b_unit, bob_self)

    tree = (await client.get(f"/families/{a_unit}/tree/connected", headers=_auth(a_token))).json()

    by_degree = {}
    dad_node = None
    grandpa_logical = None
    for n in tree["nodes"]:
        by_degree.setdefault(n["degree"], []).append(n)
        reps = {(r["family_id"], r["member_id"]) for r in n["representations"]}
        if (a_unit, dad_in_a) in reps:
            dad_node = n
        if (b_unit, grandpa) in reps:
            grandpa_logical = n

    # Two units pulled into the tree.
    assert {u["family_id"] for u in tree["units"]} == {a_unit, b_unit}
    # Ann is the root (degree 0).
    assert any(n["degree"] == 0 for n in tree["nodes"])
    # Dad is first-degree and now has TWO representations (Ann's unit + Bob's self).
    assert dad_node is not None and dad_node["degree"] == 1
    assert len(dad_node["representations"]) == 2
    # Grandpa, who lives only in Bob's unit, is reachable at second degree from Ann.
    assert grandpa_logical is not None and grandpa_logical["degree"] == 2


@pytest.mark.asyncio
async def test_connected_tree_populates_generation(client):
    """The connected tree must carry `generation` per node (and `has_photo` per
    representation) so the cross-unit graph can place relatives on generational rows —
    the same shape the single-unit `/tree` graph uses. Same scenario as the degree
    test: Ann -> Dad(=Bob) -> Grandpa across two linked units."""
    a_token, a_unit, ann = await _ctx(client, "gina@example.com")
    b_token, b_unit, bob_self = await _ctx(client, "hank@example.com")

    dad_in_a = await _member(client, a_token, a_unit, "Dad")
    await _relate(client, a_token, a_unit, dad_in_a, ann, "parent")
    grandpa = await _member(client, b_token, b_unit, "Grandpa")
    await _relate(client, b_token, b_unit, grandpa, bob_self, "parent")
    await _connect_and_link(client, a_token, a_unit, dad_in_a, b_token, b_unit, bob_self)

    tree = (await client.get(f"/families/{a_unit}/tree/connected", headers=_auth(a_token))).json()

    gen_of: dict[str, int | None] = {}
    for n in tree["nodes"]:
        reps = {(r["family_id"], r["member_id"]) for r in n["representations"]}
        if n["logical_id"] == tree["root_logical_id"]:
            gen_of["ann"] = n["generation"]
        if (a_unit, dad_in_a) in reps:
            gen_of["dad"] = n["generation"]
        if (b_unit, grandpa) in reps:
            gen_of["grandpa"] = n["generation"]

    # Generation drives the graph rows: 0 = the root's level, -1 = parents, -2 =
    # grandparents — so a cross-unit relative (Grandpa lives only in Bob's unit) lands
    # on the right generational row, not a degree-less "Other" bucket.
    assert gen_of == {"ann": 0, "dad": -1, "grandpa": -2}

    # has_photo rides every representation (Tier-0; default False until a photo is set),
    # so the graph can show a real avatar for a person in the viewer's own unit.
    reps = [r for n in tree["nodes"] for r in n["representations"]]
    assert reps and all(r["has_photo"] is False for r in reps)


@pytest.mark.asyncio
async def test_unlinked_units_are_not_traversed(client):
    a_token, a_unit, ann = await _ctx(client, "cara@example.com")
    b_token, b_unit, bob_self = await _ctx(client, "drew@example.com")
    # Connect but do NOT link any members.
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))

    tree = (await client.get(f"/families/{a_unit}/tree/connected", headers=_auth(a_token))).json()
    # Without a confirmed member link there is no identity bridge, so Bob's unit
    # is not pulled in.
    assert {u["family_id"] for u in tree["units"]} == {a_unit}


@pytest.mark.asyncio
async def test_outsider_cannot_view_connected_tree(client):
    a_token, a_unit, _ = await _ctx(client, "eve@example.com")
    b_token, b_unit, _ = await _ctx(client, "fred@example.com")
    resp = await client.get(f"/families/{a_unit}/tree/connected", headers=_auth(b_token))
    assert resp.status_code == 403
