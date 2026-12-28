"""Connected-tree scope and load budget.

- ``max_units`` is a HARD budget on how many households are loaded: a level-by-level walk,
  nearest households first (ties by family id), the budget spent BEFORE the next level is
  read, and ``truncated`` set when a reachable household was left out.
- The response is trimmed to what the root household may be shown: every person in the
  root household or a household it is ITSELF identity-linked with, plus blood relatives
  (degree <= 4) from farther households. A farther household is never named and its family
  id — which doubles as its connection code — never leaves the server.
- Disconnect-with-keep copies only the people the tree shows.
"""

from __future__ import annotations

import contextlib
import datetime
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import event

import app.db as db
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family import Family, FamilyMember
from app.models.member_link import LinkStatus, MemberLink
from app.models.user import User
from app.services.family_tree import assemble_connected_tree
from tests.account_acceptance import valid_acceptance

# --- service level: the load budget -------------------------------------------------------


async def _user(session) -> User:
    user = User(email=f"{uuid.uuid4().hex}@example.com", password_hash="x", display_name="U")
    session.add(user)
    await session.flush()
    return user


async def _household(session, name: str) -> tuple[uuid.UUID, uuid.UUID]:
    """A household with one person; returns (family id, that person's id)."""
    family = Family(name=name)
    session.add(family)
    await session.flush()
    person = FamilyMember(family_id=family.id, display_name=f"{name} person", is_self=True)
    session.add(person)
    await session.flush()
    return family.id, person.id


async def _person(session, family_id: uuid.UUID, name: str) -> uuid.UUID:
    person = FamilyMember(family_id=family_id, display_name=name)
    session.add(person)
    await session.flush()
    return person.id


async def _seed_link(
    session,
    user_id: uuid.UUID,
    a: tuple[uuid.UUID, uuid.UUID],
    b: tuple[uuid.UUID, uuid.UUID],
    connection_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """A confirmed identity link a.person == b.person over an accepted connection (a new
    one unless ``connection_id`` is given). Returns the connection id."""
    if connection_id is None:
        conn = UnitConnection(
            requester_family_id=a[0],
            addressee_family_id=b[0],
            requested_by_user_id=user_id,
            status=ConnectionStatus.accepted,
        )
        session.add(conn)
        await session.flush()
        connection_id = conn.id
    session.add(
        MemberLink(
            connection_id=connection_id,
            a_family_id=a[0],
            a_member_id=a[1],
            b_family_id=b[0],
            b_member_id=b[1],
            status=LinkStatus.confirmed,
        )
    )
    await session.flush()
    return connection_id


@contextlib.contextmanager
def _statements(session):
    """Collect every SQL statement the session's engine sends while the block runs."""
    seen: list[str] = []

    def _record(_conn, _cursor, statement, _params, _context, _executemany):
        seen.append(statement)

    engine = session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", _record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", _record)


async def _walk(session, root: tuple[uuid.UUID, uuid.UUID], **kwargs):
    """Assemble from ``root`` with a cold identity map (every load is a real round-trip);
    returns (tree, statements, households whose people were loaded)."""
    session.expunge_all()
    with _statements(session) as seen:
        tree = await assemble_connected_tree(session, root[0], root[1], **kwargs)
    member_loads = [s for s in seen if s.startswith("SELECT family_members.")]
    return tree, seen, member_loads


@pytest.mark.parametrize("limit", [1, 2, 50, 101, 200])
async def test_max_units_is_a_hard_load_budget_on_a_star(db_session, limit):
    """A root with 100 directly linked households: before the fix every one of them was
    loaded whatever max_units said (2 and 50 both loaded 101). 101 is the exact fit: every
    reachable household loads and the tree must NOT say it is partial."""
    user = await _user(db_session)
    root = await _household(db_session, "Root")
    leaves = [await _household(db_session, f"Leaf {i}") for i in range(100)]
    for leaf in leaves:
        await _seed_link(db_session, user.id, root, leaf)

    tree, seen, member_loads = await _walk(db_session, root, max_units=limit)

    loaded = min(limit, 101)
    assert len(tree.units) == len(member_loads) == loaded
    assert len(seen) <= 5 * loaded
    assert tree.truncated is (limit < 101)
    # Deterministic: the root, then the nearest households in family-id order.
    assert set(tree.units) == {root[0], *sorted(fid for fid, _ in leaves)[: loaded - 1]}


async def test_budget_holds_on_cycles_branching_and_duplicate_paths(db_session):
    user = await _user(db_session)

    # Triangle A–B–C at max_units=2: exactly two households, and the walk says it stopped.
    a, b, c = [await _household(db_session, n) for n in ("TriA", "TriB", "TriC")]
    await _seed_link(db_session, user.id, a, b)
    await _seed_link(db_session, user.id, b, c)
    await _seed_link(db_session, user.id, a, c)
    tree, _, member_loads = await _walk(db_session, a, max_units=2)
    assert len(tree.units) == len(member_loads) == 2
    assert tree.truncated is True

    # Branching root→{B, C}, B→{D, E} at max_units=3: the nearer level fills the budget.
    root, nb, nc, nd, ne = [
        await _household(db_session, n) for n in ("BrRoot", "BrB", "BrC", "BrD", "BrE")
    ]
    await _seed_link(db_session, user.id, root, nb)
    await _seed_link(db_session, user.id, root, nc)
    await _seed_link(db_session, user.id, nb, nd)
    await _seed_link(db_session, user.id, nb, ne)
    tree, _, member_loads = await _walk(db_session, root, max_units=3)
    assert set(tree.units) == {root[0], nb[0], nc[0]}
    assert len(member_loads) == 3
    assert tree.truncated is True

    # Two confirmed links between the same pair: the other household loads once.
    d_root = await _household(db_session, "DupRoot")
    d_other = await _household(db_session, "DupOther")
    conn_id = await _seed_link(db_session, user.id, d_root, d_other)
    second_here = await _person(db_session, d_root[0], "Second here")
    second_there = await _person(db_session, d_other[0], "Second there")
    await _seed_link(
        db_session,
        user.id,
        (d_root[0], second_here),
        (d_other[0], second_there),
        connection_id=conn_id,
    )
    tree, _, member_loads = await _walk(db_session, d_root, max_units=50)
    assert set(tree.units) == {d_root[0], d_other[0]}
    assert len(member_loads) == 2
    assert tree.truncated is False


# --- HTTP: the transitive trim ------------------------------------------------------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    reg = await client.post(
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
    assert reg.status_code == 201, reg.text
    token = reg.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    await _name_in_clear(self_id, email.split("@")[0])
    return token, unit_id, self_id


async def _name_in_clear(member_id: str, name: str) -> None:
    """Another household's sealed names never show. A readable one tells these tests exactly
    who reached the answer, so that a person who must not show can't hide behind a blank."""
    async with db.SessionLocal() as session:
        person = await session.get(FamilyMember, uuid.UUID(member_id))
        person.display_name, person.display_name_ciphertext = name, None
        await session.commit()


async def _member(client, token, unit_id, name) -> str:
    r = await client.post(
        f"/families/{unit_id}/members", json={"display_name": name}, headers=_auth(token)
    )
    assert r.status_code == 201, r.text
    await _name_in_clear(r.json()["id"], name)
    return r.json()["id"]


async def _relate(client, token, unit_id, frm, to, t) -> None:
    r = await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": frm, "to_member_id": to, "relation_type": t},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text


async def _connect(client, a_token, a_unit, b_token, b_unit) -> str:
    conn = await client.post(
        f"/units/{a_unit}/connections", json={"target_family_id": b_unit}, headers=_auth(a_token)
    )
    assert conn.status_code == 201, conn.text
    accepted = await client.post(f"/connections/{conn.json()['id']}/accept", headers=_auth(b_token))
    assert accepted.status_code == 200, accepted.text
    return conn.json()["id"]


async def _own_family(client, token) -> str:
    return (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]


async def _propose(client, conn_id, a_token, a_member) -> str:
    fid = await _own_family(client, a_token)
    link = await client.post(
        f"/families/{fid}/connections/{conn_id}/links",
        json={"member_id": a_member},
        headers=_auth(a_token),
    )
    assert link.status_code == 201, link.text
    return link.json()["id"]


async def _confirm(client, link_id, b_token, b_member) -> None:
    fid = await _own_family(client, b_token)
    confirm = await client.post(
        f"/families/{fid}/links/{link_id}/confirm",
        json={"member_id": b_member},
        headers=_auth(b_token),
    )
    assert confirm.status_code == 200, confirm.text


async def _three_households(client, tag: str, *, confirm_bc: bool = True) -> SimpleNamespace:
    """A–B–C. A: Ann (self), AnnDad (Ann's parent), AnnsPartner. B: Bob (self), BobBrother
    (Bob's sibling), BobStepmum (Bob's partner). C: Carl (self), CarlCousin (Carl's child),
    CarlWife (Carl's partner), Lodger (no relationships). Identity links A.AnnDad = B.Bob and
    B.BobBrother = C.Carl (the second only proposed unless ``confirm_bc``). A and C are not
    linked, so C is a FARTHER household from A."""
    s = SimpleNamespace()
    s.a_token, s.a_unit, s.ann = await _ctx(client, f"ann-{tag}@example.com")
    s.b_token, s.b_unit, s.bob = await _ctx(client, f"bob-{tag}@example.com")
    s.c_token, s.c_unit, s.carl = await _ctx(client, f"carl-{tag}@example.com")
    s.a_name, s.c_name = f"ann-{tag}'s unit", f"carl-{tag}'s unit"
    s.ann_name, s.carl_name = f"ann-{tag}", f"carl-{tag}"

    s.dad = await _member(client, s.a_token, s.a_unit, "AnnDad")
    s.partner = await _member(client, s.a_token, s.a_unit, "AnnsPartner")
    await _relate(client, s.a_token, s.a_unit, s.dad, s.ann, "parent")
    await _relate(client, s.a_token, s.a_unit, s.ann, s.partner, "partner")

    s.brother = await _member(client, s.b_token, s.b_unit, "BobBrother")
    s.stepmum = await _member(client, s.b_token, s.b_unit, "BobStepmum")
    await _relate(client, s.b_token, s.b_unit, s.bob, s.brother, "sibling")
    await _relate(client, s.b_token, s.b_unit, s.bob, s.stepmum, "partner")

    s.cousin = await _member(client, s.c_token, s.c_unit, "CarlCousin")
    s.wife = await _member(client, s.c_token, s.c_unit, "CarlWife")
    s.lodger = await _member(client, s.c_token, s.c_unit, "Lodger")
    await _relate(client, s.c_token, s.c_unit, s.carl, s.cousin, "parent")
    await _relate(client, s.c_token, s.c_unit, s.carl, s.wife, "partner")

    s.ab = await _connect(client, s.a_token, s.a_unit, s.b_token, s.b_unit)
    await _confirm(client, await _propose(client, s.ab, s.a_token, s.dad), s.b_token, s.bob)
    s.bc = await _connect(client, s.b_token, s.b_unit, s.c_token, s.c_unit)
    s.bc_link = await _propose(client, s.bc, s.b_token, s.brother)
    if confirm_bc:
        await _confirm(client, s.bc_link, s.c_token, s.carl)
    return s


async def _tree(client, token, unit, query: str = ""):
    resp = await client.get(f"/families/{unit}/tree/connected{query}", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return resp


def _node_with(tree: dict, unit: str, member: str) -> dict | None:
    return next(
        (
            n
            for n in tree["nodes"]
            if any(
                r["family_id"] == unit and r["member_id"] == member for r in n["representations"]
            )
        ),
        None,
    )


def _names(tree: dict) -> set[str]:
    return {n["display_name"] for n in tree["nodes"]}


def _assert_edges_closed(tree: dict) -> None:
    shown = {n["logical_id"] for n in tree["nodes"]}
    for e in tree["edges"]:
        assert e["from_logical_id"] in shown and e["to_logical_id"] in shown, e


async def test_transitive_household_is_trimmed_to_blood_relatives(client):
    s = await _three_households(client, "trim")

    # --- A's view: B is directly linked (whole household); C is farther (blood only).
    resp = await _tree(client, s.a_token, s.a_unit)
    tree = resp.json()
    names = _names(tree)
    assert "BobStepmum" in names  # a non-blood person in a DIRECTLY linked household
    cousin = next(n for n in tree["nodes"] if n["display_name"] == "CarlCousin")
    assert cousin["degree"] == 3
    assert cousin["representations"] == []  # lives only in a farther household
    uncle = _node_with(tree, s.b_unit, s.brother)
    assert uncle is not None and uncle["degree"] == 2
    assert [(r["family_id"], r["member_id"]) for r in uncle["representations"]] == [
        (s.b_unit, s.brother)
    ]
    assert "CarlWife" not in names and "Lodger" not in names
    _assert_edges_closed(tree)
    assert {u["family_id"] for u in tree["units"]} == {s.a_unit, s.b_unit}
    assert tree["truncated"] is False
    # Nothing identifying the farther household (its id is its connection code) or the
    # people trimmed from it leaves the server — anywhere in the body.
    for leaked in (s.c_unit, s.c_name, "CarlWife", "Lodger"):
        assert leaked not in resp.text, leaked

    # --- B's view: both A and C are directly linked, so both households are whole.
    tree = (await _tree(client, s.b_token, s.b_unit)).json()
    assert {"CarlWife", "Lodger", "AnnsPartner"} <= _names(tree)
    assert {u["family_id"] for u in tree["units"]} == {s.a_unit, s.b_unit, s.c_unit}
    _assert_edges_closed(tree)

    # --- C's view: A is the farther household now.
    resp = await _tree(client, s.c_token, s.c_unit)
    tree = resp.json()
    ann = next(n for n in tree["nodes"] if n["display_name"] == s.ann_name)
    assert ann["degree"] == 2 and ann["representations"] == []
    assert "AnnsPartner" not in _names(tree)
    bob = _node_with(tree, s.b_unit, s.bob)
    assert bob is not None
    assert [r["family_id"] for r in bob["representations"]] == [s.b_unit]
    assert {u["family_id"] for u in tree["units"]} == {s.b_unit, s.c_unit}
    _assert_edges_closed(tree)
    for leaked in (s.a_unit, s.a_name, "AnnsPartner"):
        assert leaked not in resp.text, leaked


async def _ask_to_delete(model, row_id: str) -> None:
    async with db.SessionLocal() as session:
        row = await session.get(model, uuid.UUID(row_id))
        row.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()


async def test_another_household_does_not_see_a_person_being_deleted(client):
    s = await _three_households(client, "leaving")
    before = (await _tree(client, s.a_token, s.a_unit)).json()
    assert {"BobStepmum", "CarlCousin"} <= _names(before)
    await _ask_to_delete(FamilyMember, s.stepmum)
    await _ask_to_delete(FamilyMember, s.cousin)

    answer = await _tree(client, s.a_token, s.a_unit)
    assert s.stepmum not in answer.text and s.cousin not in answer.text
    tree = answer.json()
    assert _names(tree) == _names(before) - {"BobStepmum", "CarlCousin"}
    _assert_edges_closed(tree)


async def test_a_linked_person_being_deleted_keeps_their_place(client):
    """Bob may stay as a placeholder, so his household still shows around Ann's own record of
    him, but his household's record of him does not."""
    s = await _three_households(client, "leaving-link")
    before = (await _tree(client, s.a_token, s.a_unit)).json()
    await _ask_to_delete(FamilyMember, s.bob)

    tree = (await _tree(client, s.a_token, s.a_unit)).json()
    assert _names(tree) == _names(before)
    assert _node_with(tree, s.b_unit, s.bob) is None
    dad = _node_with(tree, s.a_unit, s.dad)
    assert [r["family_id"] for r in dad["representations"]] == [s.a_unit]


async def test_a_person_being_deleted_does_not_lend_their_id(client):
    """Bob's household offered the link to Carl, so its row gave the joined person their id."""
    s = await _three_households(client, "leaving-id")
    assert s.brother in (await _tree(client, s.c_token, s.c_unit)).text
    await _ask_to_delete(FamilyMember, s.brother)
    answer = await _tree(client, s.c_token, s.c_unit)
    assert s.brother not in answer.text and s.carl in answer.text


async def test_disconnect_keeps_the_household_of_a_linked_person_being_deleted(client):
    s = await _three_households(client, "leaving-keep")
    await _ask_to_delete(FamilyMember, s.bob)
    names = await _keep(client, s, s.ab)
    assert names.count("BobBrother") == names.count("BobStepmum") == 1


async def test_a_farther_household_does_not_show_whom_a_linked_one_is_deleting(client):
    """Bob's household records his partner, who has her own household C. Once Bob's deletes her,
    only C records her, and C shows Ann blood relatives only."""
    s = await _three_households(client, "leaving-far", confirm_bc=False)
    removed = await client.post(
        f"/families/{s.b_unit}/links/{s.bc_link}/remove", headers=_auth(s.b_token)
    )
    assert removed.status_code == 200, removed.text
    link = await _propose(client, s.bc, s.b_token, s.stepmum)
    await _confirm(client, link, s.c_token, s.carl)
    assert _node_with((await _tree(client, s.a_token, s.a_unit)).json(), s.b_unit, s.stepmum)
    await _ask_to_delete(FamilyMember, s.stepmum)

    names = _names((await _tree(client, s.a_token, s.a_unit)).json())
    assert names == {s.ann_name, "AnnDad", "AnnsPartner", "BobBrother"}


async def test_a_farther_household_never_names_a_relative_being_deleted(client):
    """Bob's brother is Ann's uncle, and Carl's household records him too."""
    s = await _three_households(client, "leaving-uncle")
    await _ask_to_delete(FamilyMember, s.brother)
    names = _names((await _tree(client, s.a_token, s.a_unit)).json())
    assert "BobBrother" not in names and s.carl_name not in names


async def test_a_household_being_deleted_is_gone_for_connected_households(client):
    s = await _three_households(client, "leaving-home")
    shared = await client.post(
        f"/families/{s.b_unit}/workout-routines",
        json={"name": "Bob's routine", "shared": True, "exercises": []},
        headers=_auth(s.b_token),
    )
    assert shared.status_code == 201, shared.text
    lists = [
        f"/families/{s.a_unit}/tree/connected",
        f"/units/{s.a_unit}/connections",
        f"/families/{s.a_unit}/shares/overview",
        f"/families/{s.a_unit}/members",
    ]
    over_connection = [
        f"/connections/{s.ab}/shared-routines?family_id={s.a_unit}",
        f"/families/{s.a_unit}/connections/{s.ab}/links",
    ]
    for url in lists + over_connection:
        seen = await client.get(url, headers=_auth(s.a_token))
        assert seen.status_code == 200 and "bob" in seen.text.lower(), (url, seen.text)
    await _ask_to_delete(Family, s.b_unit)

    for url in lists:
        answer = await client.get(url, headers=_auth(s.a_token))
        assert answer.status_code == 200, (url, answer.text)
        assert "bob-leaving-home" not in answer.text and s.b_unit not in answer.text, url
    for url in over_connection:
        answer = await client.get(url, headers=_auth(s.a_token))
        assert answer.status_code == 404, (url, answer.text)
    tree = (await _tree(client, s.a_token, s.a_unit)).json()
    assert _names(tree) == {s.ann_name, "AnnDad", "AnnsPartner"}

    # Still marked as linked: the server refuses to delete or hand over Ann's father until then.
    async def badge() -> str:
        people = await client.get(f"/families/{s.a_unit}/members", headers=_auth(s.a_token))
        return next(m["linked_unit_name"] for m in people.json() if m["id"] == s.dad)

    assert await badge() == "Connected family"
    ac = await _connect(client, s.a_token, s.a_unit, s.c_token, s.c_unit)
    await _confirm(client, await _propose(client, ac, s.c_token, s.lodger), s.a_token, s.dad)
    assert await badge() == s.c_name


async def test_max_degree_cannot_widen_what_a_farther_household_shows(client):
    """A client-chosen max_degree widens the degree walk, never the privacy boundary: from a
    farther household only blood relatives up to degree 4 are shown."""
    s = await _three_households(client, "cap")
    kid = await _member(client, s.c_token, s.c_unit, "CousinKid")  # degree 4 from Ann
    grandkid = await _member(client, s.c_token, s.c_unit, "CousinGrandkid")  # degree 5
    await _relate(client, s.c_token, s.c_unit, s.cousin, kid, "parent")
    await _relate(client, s.c_token, s.c_unit, kid, grandkid, "parent")

    resp = await _tree(client, s.a_token, s.a_unit, "?max_degree=10")
    tree = resp.json()
    assert "CousinKid" in _names(tree)
    assert "CousinGrandkid" not in resp.text
    _assert_edges_closed(tree)


async def test_transitive_scope_follows_link_confirmation_and_removal(client):
    s = await _three_households(client, "follow", confirm_bc=False)

    # B–C link only proposed: nothing of C reaches A.
    resp = await _tree(client, s.a_token, s.a_unit)
    for absent in (s.c_unit, s.c_name, s.carl_name, "CarlCousin", "CarlWife", "Lodger"):
        assert absent not in resp.text, absent

    # C confirms: A now sees C's blood relative of Ann — but not C's in-law.
    await _confirm(client, s.bc_link, s.c_token, s.carl)
    resp = await _tree(client, s.a_token, s.a_unit)
    assert "CarlCousin" in _names(resp.json())
    for absent in (s.c_unit, s.c_name, "CarlWife", "Lodger"):
        assert absent not in resp.text, absent

    # The B–C link is removed: C's people leave A's tree again.
    removed = await client.post(
        f"/families/{s.b_unit}/links/{s.bc_link}/remove", headers=_auth(s.b_token)
    )
    assert removed.status_code == 200, removed.text
    resp = await _tree(client, s.a_token, s.a_unit)
    for absent in (s.c_unit, s.c_name, "CarlCousin", "CarlWife", "Lodger"):
        assert absent not in resp.text, absent


async def test_farther_half_uncles_other_parent_is_not_a_blood_relative(client):
    """From a FARTHER household a half-uncle is blood and shown, but his father (the
    grandmother's second partner) is not. The old walk climbed from the implicit half-sibling
    into his other parent at degree 4 and showed him, name and all."""
    s = await _three_households(client, "half")
    # In C: Carl (Ann's uncle) has a mother; she has a second son by another man.
    gran = await _member(client, s.c_token, s.c_unit, "CarlMum")
    half_uncle = await _member(client, s.c_token, s.c_unit, "HalfUncle")
    second = await _member(client, s.c_token, s.c_unit, "SecondHusband")
    await _relate(client, s.c_token, s.c_unit, gran, s.carl, "parent")
    await _relate(client, s.c_token, s.c_unit, gran, half_uncle, "parent")
    # Recorded only on the half-uncle (no shared-parent propagation onto Carl).
    r = await client.post(
        f"/families/{s.c_unit}/relationships",
        json={
            "from_member_id": second,
            "to_member_id": half_uncle,
            "relation_type": "parent",
            "link_shared_parents": False,
        },
        headers=_auth(s.c_token),
    )
    assert r.status_code == 201, r.text

    resp = await _tree(client, s.a_token, s.a_unit)
    tree = resp.json()
    by_name = {n["display_name"]: n for n in tree["nodes"]}
    assert by_name["CarlMum"]["degree"] == 3
    assert by_name["HalfUncle"]["degree"] == 3
    assert "SecondHusband" not in resp.text
    _assert_edges_closed(tree)


async def test_connected_tree_reports_truncation(client):
    a_token, a_unit, ann = await _ctx(client, "tina@example.com")
    b_token, b_unit, bob = await _ctx(client, "uma@example.com")
    dad = await _member(client, a_token, a_unit, "TinaDad")
    await _relate(client, a_token, a_unit, dad, ann, "parent")
    grandma = await _member(client, b_token, b_unit, "UmaMum")
    await _relate(client, b_token, b_unit, grandma, bob, "parent")
    conn = await _connect(client, a_token, a_unit, b_token, b_unit)
    await _confirm(client, await _propose(client, conn, a_token, dad), b_token, bob)

    partial = (await _tree(client, a_token, a_unit, "?max_units=1")).json()
    assert partial["truncated"] is True
    assert [u["family_id"] for u in partial["units"]] == [a_unit]
    assert all(r["family_id"] == a_unit for n in partial["nodes"] for r in n["representations"])
    assert "UmaMum" not in _names(partial)

    whole = (await _tree(client, a_token, a_unit)).json()
    assert whole["truncated"] is False
    assert "UmaMum" in _names(whole)


async def _keep(client, s, connection_id: str) -> list[str]:
    """Ann disconnects and keeps the people; returns her household's names afterwards."""
    revoked = await client.post(
        f"/connections/{connection_id}/revoke?family_id={s.a_unit}&mode=preserve",
        headers=_auth(s.a_token),
    )
    assert revoked.status_code == 200, revoked.text
    members = await client.get(f"/families/{s.a_unit}/members", headers=_auth(s.a_token))
    return [m["display_name"] for m in members.json()]


async def test_disconnect_keep_copies_only_people_the_tree_shows(client):
    s = await _three_households(client, "keep")
    names = await _keep(client, s, s.ab)
    # Bob is AnnDad, already here. The rest of his household is kept.
    assert names.count("BobBrother") == names.count("BobStepmum") == 1
    # Carl's household is not the one being disconnected: its people aren't copied, whether
    # A's tree showed them (his child) or not (his wife, the lodger).
    assert not {"CarlCousin", "CarlWife", "Lodger"} & set(names)


async def test_disconnect_keep_copies_nobody_when_the_tree_loses_nobody(client):
    s = await _three_households(client, "none")
    # A and C are connected but NOT identity-linked: C's people reach A's tree through B.
    ac = await _connect(client, s.a_token, s.a_unit, s.c_token, s.c_unit)
    assert set(await _keep(client, s, ac)) == {s.ann_name, "AnnDad", "AnnsPartner"}


async def _link_carl(client, s) -> str:
    """Ann's household links Carl directly too (as her uncle). Returns that connection."""
    uncle = await _member(client, s.a_token, s.a_unit, "AnnUncle")
    await _relate(client, s.a_token, s.a_unit, s.dad, uncle, "sibling")
    ac = await _connect(client, s.a_token, s.a_unit, s.c_token, s.c_unit)
    await _confirm(client, await _propose(client, ac, s.a_token, uncle), s.c_token, s.carl)
    return ac


async def test_disconnect_keep_skips_people_still_shown_through_another_household(client):
    s = await _three_households(client, "still")
    ac = await _link_carl(client, s)

    names = await _keep(client, s, ac)
    # Still blood relatives in the tree through Bob's household: a copy would show them twice.
    assert "CarlCousin" not in names and s.carl_name not in names
    # Only the direct link showed these two.
    assert names.count("CarlWife") == names.count("Lodger") == 1
    tree = (await _tree(client, s.a_token, s.a_unit)).json()
    shown = [n["display_name"] for n in tree["nodes"]]
    assert shown.count("CarlCousin") == 1


async def test_disconnect_keep_carries_half_and_adoptive_flags(client):
    s = await _three_households(client, "flags")
    adopted = await _member(client, s.b_token, s.b_unit, "Adopted")
    half = await _member(client, s.b_token, s.b_unit, "HalfBrother")
    for frm, to, kind, flags in (
        (s.stepmum, adopted, "parent", {"biological": False}),
        (s.brother, half, "sibling", {"half": True}),
    ):
        r = await client.post(
            f"/families/{s.b_unit}/relationships",
            json={"from_member_id": frm, "to_member_id": to, "relation_type": kind, **flags},
            headers=_auth(s.b_token),
        )
        assert r.status_code == 201, r.text

    await _keep(client, s, s.ab)
    headers = _auth(s.a_token)
    people = (await client.get(f"/families/{s.a_unit}/members", headers=headers)).json()
    name = {m["id"]: m["display_name"] for m in people}
    rels = (await client.get(f"/families/{s.a_unit}/relationships", headers=headers)).json()
    [adoptive] = [r for r in rels if name[r["to_member_id"]] == "Adopted"]
    assert adoptive["relation_type"] == "parent" and adoptive["biological"] is False
    [sibling] = [
        r for r in rels if "HalfBrother" in {name[r["from_member_id"]], name[r["to_member_id"]]}
    ]
    assert sibling["relation_type"] == "sibling" and sibling["half"] is True


async def test_disconnect_keep_never_mixes_two_households_flags(client):
    """B calls two people adoptive siblings, C calls them blood half-siblings. The tree goes by
    the blood edge; the copy must not become a full blood sibling."""
    s = await _three_households(client, "mix")
    adopted = await _member(client, s.b_token, s.b_unit, "Pair")
    half = await _member(client, s.c_token, s.c_unit, "Pair")
    for token, unit, frm, to, flags in (
        (s.b_token, s.b_unit, s.brother, adopted, {"biological": False}),
        (s.c_token, s.c_unit, s.carl, half, {"half": True}),
    ):
        r = await client.post(
            f"/families/{unit}/relationships",
            json={"from_member_id": frm, "to_member_id": to, "relation_type": "sibling", **flags},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
    await _confirm(client, await _propose(client, s.bc, s.b_token, adopted), s.c_token, half)

    await _keep(client, s, s.ab)
    headers = _auth(s.a_token)
    people = (await client.get(f"/families/{s.a_unit}/members", headers=headers)).json()
    [pair] = [m["id"] for m in people if m["display_name"] == "Pair"]
    rels = (await client.get(f"/families/{s.a_unit}/relationships", headers=headers)).json()
    [sibling] = [r for r in rels if pair in (r["from_member_id"], r["to_member_id"])]
    assert (sibling["half"], sibling["biological"]) == (True, True)


async def test_disconnect_keep_uses_the_callers_own_tree(client):
    """Two people marked as a login's own: what is kept follows the tree the caller sees."""
    s = await _three_households(client, "selves")
    ac = await _link_carl(client, s)
    async with db.SessionLocal() as session:
        ann = await session.get(FamilyMember, uuid.UUID(s.ann))
        partner = await session.get(FamilyMember, uuid.UUID(s.partner))
        partner.user_id, partner.is_self, ann.user_id = ann.user_id, True, None
        await session.commit()

    # Carl's child is a blood relative of Ann, not of her partner: once the direct link is
    # gone the partner's tree no longer shows them, so they are kept.
    names = await _keep(client, s, ac)
    assert names.count("CarlCousin") == 1


async def test_disconnect_keep_reaches_past_the_household_budget(client):
    """60 linked households, more than one tree loads: the one being disconnected is still
    read, so its people are kept."""
    token, unit, ann = await _ctx(client, "many@example.com")
    root = (uuid.UUID(unit), uuid.UUID(ann))
    async with db.SessionLocal() as session:
        user = await _user(session)
        leaves = [await _household(session, f"Leaf {i}") for i in range(60)]
        conns = {leaf[0]: await _seed_link(session, user.id, root, leaf) for leaf in leaves}
        last = max(conns)  # the tie-break cuts the highest family id first
        await _person(session, last, "Kept cousin")
        await session.commit()
    s = SimpleNamespace(a_token=token, a_unit=unit)
    assert "Kept cousin" in await _keep(client, s, str(conns[last]))
