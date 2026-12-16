"""Member integrity: impossible life dates, ancestry cycles, atomic
person + relationship create, and the kinship correction the relationship-removal
dialog relies on.

Every non-guard test here failed before the fix: the API stored future births and deaths
before birth, accepted A->B then B->A (and cycles closed by an implied shared-parent edge),
and ignored ``FamilyMemberCreate.relationship`` so a person could be created unlinked.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import func, select

import app.api.members as members_api
from app.deps import get_dispatcher
from app.main import app
from app.models.family import FamilyMember
from app.models.relationship import MemberRelationship, RelationType
from app.tasks import InlineDispatcher
from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers

CYCLE_MSG = (
    "That would make someone their own ancestor — check which person is the parent and "
    "which is the child."
)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _context(client, email: str) -> tuple[str, str, str]:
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
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    me = next(m for m in members if m["is_self"])
    return token, unit_id, me["id"]


async def _add(client, token: str, unit_id: str, **fields) -> str:
    body = {"display_name": "Relative", **fields}
    resp = await client.post(f"/families/{unit_id}/members", json=body, headers=_auth(token))
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _members(client, token: str, unit_id: str) -> list[dict]:
    resp = await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _rels(client, token: str, unit_id: str) -> list[dict]:
    resp = await client.get(f"/families/{unit_id}/relationships", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _relate(client, token: str, unit_id: str, frm: str, to: str, kind: str, **extra):
    return await client.post(
        f"/families/{unit_id}/relationships",
        json={"from_member_id": frm, "to_member_id": to, "relation_type": kind, **extra},
        headers=_auth(token),
    )


def _edges(rels: list[dict]) -> set[tuple[str, str, str]]:
    return {(r["from_member_id"], r["to_member_id"], r["relation_type"]) for r in rels}


def _utc_today() -> datetime.date:
    return datetime.datetime.now(datetime.UTC).date()


def _assert_422(resp, field: str, msg: str) -> None:
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert isinstance(detail, list), detail
    assert {"type": "value_error", "loc": ["body", field], "msg": msg} in detail, detail


# --- life dates -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_rejects_future_birth_year(client):
    token, unit, _ = await _context(client, "h1a@example.com")
    before = len(await _members(client, token, unit))
    resp = await client.post(
        f"/families/{unit}/members",
        json={"display_name": "Future", "birth_year": _utc_today().year + 2},
        headers=_auth(token),
    )
    _assert_422(resp, "birth_year", "Birth year can't be in the future.")
    assert len(await _members(client, token, unit)) == before


@pytest.mark.asyncio
async def test_create_rejects_future_birth_date(client):
    token, unit, _ = await _context(client, "h1b@example.com")
    before = len(await _members(client, token, unit))
    born = (_utc_today() + datetime.timedelta(days=30)).isoformat()
    resp = await client.post(
        f"/families/{unit}/members",
        json={"display_name": "Future", "birth_date": born},
        headers=_auth(token),
    )
    _assert_422(resp, "birth_date", "Date of birth can't be in the future.")
    assert len(await _members(client, token, unit)) == before


@pytest.mark.asyncio
async def test_create_rejects_death_before_birth(client):
    token, unit, _ = await _context(client, "h1c@example.com")
    before = len(await _members(client, token, unit))
    resp = await client.post(
        f"/families/{unit}/members",
        json={
            "display_name": "Impossible",
            "birth_date": "2000-01-01",
            "is_deceased": True,
            "deceased_on": "1990-01-01",
        },
        headers=_auth(token),
    )
    _assert_422(resp, "deceased_on", "Date of passing can't be before the date of birth.")
    assert len(await _members(client, token, unit)) == before


@pytest.mark.asyncio
async def test_create_rejects_future_death(client):
    token, unit, _ = await _context(client, "h1d@example.com")
    before = len(await _members(client, token, unit))
    died = (_utc_today() + datetime.timedelta(days=30)).isoformat()
    resp = await client.post(
        f"/families/{unit}/members",
        json={"display_name": "Later", "is_deceased": True, "deceased_on": died},
        headers=_auth(token),
    )
    _assert_422(resp, "deceased_on", "Date of passing can't be in the future.")
    assert len(await _members(client, token, unit)) == before


@pytest.mark.asyncio
async def test_create_rejects_year_only_birth_after_death(client):
    token, unit, _ = await _context(client, "h1e@example.com")
    before = len(await _members(client, token, unit))
    resp = await client.post(
        f"/families/{unit}/members",
        json={
            "display_name": "Year only",
            "birth_year": 1960,
            "is_deceased": True,
            "deceased_on": "1959-12-31",
            "deceased_on_approximate": True,
        },
        headers=_auth(token),
    )
    _assert_422(resp, "deceased_on", "Date of passing can't be before the date of birth.")
    assert len(await _members(client, token, unit)) == before


@pytest.mark.asyncio
async def test_rejected_create_records_no_cause_of_death(client):
    token, unit, _ = await _context(client, "h1f@example.com")
    resp = await client.post(
        f"/families/{unit}/members",
        json={
            "display_name": "Impossible",
            "birth_date": "2000-01-01",
            "is_deceased": True,
            "deceased_on": "1990-01-01",
            "cause_of_death": "Stroke",
        },
        headers=_auth(token),
    )
    assert resp.status_code == 422, resp.text
    records = await client.get(f"/families/{unit}/records", headers=_auth(token))
    assert records.status_code == 200, records.text
    assert records.json() == []


@pytest.mark.asyncio
async def test_patch_death_before_stored_birth_rejected(client):
    token, unit, _ = await _context(client, "h1g@example.com")
    mid = await _add(client, token, unit, birth_date="2000-01-01")
    resp = await client.patch(
        f"/families/{unit}/members/{mid}",
        json={"is_deceased": True, "deceased_on": "1990-01-01"},
        headers=_auth(token),
    )
    _assert_422(resp, "deceased_on", "Date of passing can't be before the date of birth.")
    got = (await client.get(f"/families/{unit}/members/{mid}", headers=_auth(token))).json()
    assert got["is_deceased"] is False
    assert got["deceased_on"] is None


@pytest.mark.asyncio
async def test_patch_birth_after_stored_death_rejected(client):
    token, unit, _ = await _context(client, "h1h@example.com")
    mid = await _add(
        client, token, unit, birth_year=1940, is_deceased=True, deceased_on="1990-01-01"
    )
    resp = await client.patch(
        f"/families/{unit}/members/{mid}", json={"birth_year": 2000}, headers=_auth(token)
    )
    # Only the birth year was sent, so the error points at it — not at a field the user
    # didn't touch.
    _assert_422(resp, "birth_year", "Date of passing can't be before the date of birth.")
    got = (await client.get(f"/families/{unit}/members/{mid}", headers=_auth(token))).json()
    assert got["birth_year"] == 1940


@pytest.mark.asyncio
async def test_patch_future_birth_year_rejected(client):
    token, unit, _ = await _context(client, "h1i@example.com")
    mid = await _add(client, token, unit, birth_year=1980)
    resp = await client.patch(
        f"/families/{unit}/members/{mid}",
        json={"birth_year": _utc_today().year + 2},
        headers=_auth(token),
    )
    _assert_422(resp, "birth_year", "Birth year can't be in the future.")
    got = (await client.get(f"/families/{unit}/members/{mid}", headers=_auth(token))).json()
    assert got["birth_year"] == 1980


@pytest.mark.asyncio
async def test_patch_future_birth_date_rejected(client):
    token, unit, _ = await _context(client, "h1l@example.com")
    mid = await _add(client, token, unit, birth_date="1980-05-01")
    born = (_utc_today() + datetime.timedelta(days=30)).isoformat()
    resp = await client.patch(
        f"/families/{unit}/members/{mid}", json={"birth_date": born}, headers=_auth(token)
    )
    _assert_422(resp, "birth_date", "Date of birth can't be in the future.")
    got = (await client.get(f"/families/{unit}/members/{mid}", headers=_auth(token))).json()
    assert got["birth_date"] == "1980-05-01"


@pytest.mark.asyncio
async def test_patch_birth_date_after_stored_death_rejected(client):
    token, unit, _ = await _context(client, "h1m@example.com")
    mid = await _add(
        client, token, unit, birth_date="1940-01-01", is_deceased=True, deceased_on="1990-01-01"
    )
    # Only the exact birth date is sent; the stored date of passing makes the MERGED row
    # impossible, and the error points at the field the caller changed.
    resp = await client.patch(
        f"/families/{unit}/members/{mid}", json={"birth_date": "2000-01-01"}, headers=_auth(token)
    )
    _assert_422(resp, "birth_date", "Date of passing can't be before the date of birth.")
    got = (await client.get(f"/families/{unit}/members/{mid}", headers=_auth(token))).json()
    assert got["birth_date"] == "1940-01-01"


@pytest.mark.asyncio
async def test_plausible_uncertain_dates_accepted(client):
    """Guard (passes before the fix): uncertain but possible dates must never be refused."""
    token, unit, _ = await _context(client, "h1j@example.com")
    # Year-only birth, approximate death in the same year.
    await _add(
        client,
        token,
        unit,
        birth_year=1950,
        is_deceased=True,
        deceased_on="1950-06-01",
        deceased_on_approximate=True,
    )
    # Exact birth, APPROXIMATE death earlier in the same year: only the year is known.
    await _add(
        client,
        token,
        unit,
        birth_date="1950-06-01",
        is_deceased=True,
        deceased_on="1950-03-01",
        deceased_on_approximate=True,
    )
    # Born and died on the same (exact) day: a death ON the birth date is not before it.
    await _add(
        client,
        token,
        unit,
        birth_date="1990-04-12",
        is_deceased=True,
        deceased_on="1990-04-12",
        deceased_on_approximate=False,
    )
    # Born today (UTC), and tomorrow (the one-day slack for callers ahead of UTC).
    await _add(client, token, unit, birth_date=_utc_today().isoformat())
    await _add(
        client, token, unit, birth_date=(_utc_today() + datetime.timedelta(days=1)).isoformat()
    )
    # Marked alive again with a stale date of passing left behind (Android can't clear it):
    # neither that PATCH nor a later birth-date edit may be refused over the stale field.
    mid = await _add(
        client, token, unit, birth_date="1950-01-01", is_deceased=True, deceased_on="2000-01-01"
    )
    resp = await client.patch(
        f"/families/{unit}/members/{mid}", json={"is_deceased": False}, headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    resp = await client.patch(
        f"/families/{unit}/members/{mid}", json={"birth_date": "2001-01-01"}, headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_unrelated_patch_on_legacy_invalid_row_succeeds(client):
    """Guard: a row stored before validation existed must stay editable (renameable)."""
    import app.db as _db
    from app.models.family import FamilyMember

    token, unit, _ = await _context(client, "h1k@example.com")
    mid = await _add(client, token, unit, display_name="Legacy")
    async with _db.SessionLocal() as session:
        row = await session.get(FamilyMember, uuid.UUID(mid))
        row.birth_year = 2200
        await session.commit()
    resp = await client.patch(
        f"/families/{unit}/members/{mid}", json={"display_name": "Renamed"}, headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["display_name"] == "Renamed"


# --- ancestry cycles --------------------------------------------------------------


@pytest.mark.asyncio
async def test_reciprocal_parent_edge_rejected(client):
    token, unit, _ = await _context(client, "h2a@example.com")
    a = await _add(client, token, unit, display_name="A")
    b = await _add(client, token, unit, display_name="B")
    assert (await _relate(client, token, unit, a, b, "parent")).status_code == 201
    resp = await _relate(client, token, unit, b, a, "parent")
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == CYCLE_MSG
    assert _edges(await _rels(client, token, unit)) == {(a, b, "parent")}


@pytest.mark.asyncio
async def test_longer_parent_cycle_rejected(client):
    token, unit, _ = await _context(client, "h2b@example.com")
    a = await _add(client, token, unit, display_name="A")
    b = await _add(client, token, unit, display_name="B")
    c = await _add(client, token, unit, display_name="C")
    assert (await _relate(client, token, unit, a, b, "parent")).status_code == 201
    assert (await _relate(client, token, unit, b, c, "parent")).status_code == 201
    resp = await _relate(client, token, unit, c, a, "parent")
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == CYCLE_MSG
    assert (c, a, "parent") not in _edges(await _rels(client, token, unit))


@pytest.mark.asyncio
async def test_cycle_through_adoptive_edge_rejected(client):
    token, unit, _ = await _context(client, "h2c@example.com")
    a = await _add(client, token, unit, display_name="A")
    b = await _add(client, token, unit, display_name="B")
    resp = await _relate(client, token, unit, a, b, "parent", biological=False)
    assert resp.status_code == 201, resp.text
    resp = await _relate(client, token, unit, b, a, "parent")
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == CYCLE_MSG
    assert len(await _rels(client, token, unit)) == 1


@pytest.mark.asyncio
async def test_implied_shared_parent_cycle_rejected(client):
    """P is X's parent and B is P's parent. Recording X and B as full siblings would imply
    P -> B (B shares X's parents), closing P -> B -> P — refused with nothing stored."""
    token, unit, _ = await _context(client, "h2d@example.com")
    p = await _add(client, token, unit, display_name="P")
    x = await _add(client, token, unit, display_name="X")
    b = await _add(client, token, unit, display_name="B")
    assert (await _relate(client, token, unit, p, x, "parent")).status_code == 201
    assert (await _relate(client, token, unit, b, p, "parent")).status_code == 201
    resp = await _relate(client, token, unit, x, b, "sibling")
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == CYCLE_MSG
    assert _edges(await _rels(client, token, unit)) == {(p, x, "parent"), (b, p, "parent")}
    # Without shared parentage no parent edge is implied, so there's no cycle to refuse.
    resp = await _relate(client, token, unit, x, b, "sibling", link_shared_parents=False)
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
async def test_pedigree_collapse_accepted(client):
    """Guard: two paths to one ancestor (cousins with a child together) is not a cycle."""
    token, unit, _ = await _context(client, "h2e@example.com")
    ids = {n: await _add(client, token, unit, display_name=n) for n in "G A B C1 C2 K".split()}
    for frm, to in [("G", "A"), ("G", "B"), ("A", "C1"), ("B", "C2"), ("C1", "K"), ("C2", "K")]:
        resp = await _relate(client, token, unit, ids[frm], ids[to], "parent")
        assert resp.status_code == 201, (frm, to, resp.text)


def test_creates_ancestry_cycle_pure():
    from app.services.tree import creates_ancestry_cycle

    a, b, c, p, x, g, c1, c2, k, y = (uuid.uuid4() for _ in range(10))

    def parent(frm, to, *, biological=True):
        return MemberRelationship(
            from_member_id=frm,
            to_member_id=to,
            relation_type=RelationType.parent,
            biological=biological,
        )

    def sym(frm, to, kind):
        return MemberRelationship(from_member_id=frm, to_member_id=to, relation_type=kind)

    assert creates_ancestry_cycle([parent(a, b)], [(b, a)])
    assert creates_ancestry_cycle([parent(a, b), parent(b, c)], [(c, a)])
    assert creates_ancestry_cycle([parent(a, b, biological=False)], [(b, a)])
    # The implied shared-parent edge closes the loop.
    assert creates_ancestry_cycle([parent(p, x), parent(b, p)], [(p, b)])
    # Two new edges that only form a cycle together.
    assert creates_ancestry_cycle([], [(a, b), (b, a)])
    # Pedigree collapse is a DAG, not a cycle.
    collapse = [parent(g, a), parent(g, b), parent(a, c1), parent(b, c2), parent(c1, k)]
    assert not creates_ancestry_cycle(collapse, [(c2, k)])
    # Sibling/partner edges carry no ancestry.
    assert not creates_ancestry_cycle(
        [sym(a, b, RelationType.sibling), sym(a, b, RelationType.partner)], [(a, b)]
    )
    # A unit with a LEGACY cycle can still add edges that don't pass through a new cycle.
    legacy = [parent(a, b), parent(b, a)]
    assert not creates_ancestry_cycle(legacy, [(x, y)])
    assert not creates_ancestry_cycle(legacy, [(x, a)])


@pytest.mark.asyncio
async def test_rejected_cycle_leaves_tree_risk_and_export_unchanged(client):
    token, unit, me = await _context(client, "h2f@example.com")
    child = await _add(client, token, unit, display_name="Kid")
    assert (await _relate(client, token, unit, me, child, "parent")).status_code == 201
    rec = await client.post(
        f"/families/{unit}/records",
        json={
            "member_id": child,
            "record_type": "condition",
            "title": "Hemophilia",
            "is_hereditary": True,
        },
        headers=_auth(token),
    )
    assert rec.status_code == 201, rec.text

    async def snapshot() -> dict:
        tree = await client.get(f"/families/{unit}/tree", headers=_auth(token))
        risk = await client.get(
            f"/families/{unit}/members/{me}/hereditary-risk", headers=_auth(token)
        )
        export = await client.get(
            f"/families/{unit}/export?fmt=json",
            headers=await proof_headers(client, _auth(token), unit),
        )
        for r in (tree, risk, export):
            assert r.status_code == 200, r.text
        return {
            "tree": tree.json(),
            "risk": risk.json(),
            "rels": _edges(await _rels(client, token, unit)),
            "export": export.json()["relationships"],
        }

    before = await snapshot()
    assert [i["title"] for i in before["risk"]] == ["Hemophilia"]
    resp = await _relate(client, token, unit, child, me, "parent")
    assert resp.status_code == 409, resp.text
    after = await snapshot()
    assert after == before
    assert (child, me, "parent") not in after["rels"]
    assert not any((r["from_member_id"], r["to_member_id"]) == (child, me) for r in after["export"])


# --- the full correction really changes kinship (guard) ---------------------------


@pytest.mark.asyncio
async def test_removing_sibling_and_shared_parent_links_corrects_kinship(client):
    """Guard (passes before): deleting a sibling edge alone leaves the pair siblings while a
    shared parent is recorded — which is why the web dialog offers the parent links too —
    and deleting the shared parent link as well really corrects the tree and hereditary
    risk."""
    token, unit, me = await _context(client, "c3@example.com")
    p = await _add(client, token, unit, display_name="Parent")
    b = await _add(client, token, unit, display_name="Not my sibling")
    assert (await _relate(client, token, unit, p, me, "parent")).status_code == 201
    assert (await _relate(client, token, unit, me, b, "sibling")).status_code == 201
    rels = await _rels(client, token, unit)
    sibling_id = next(r["id"] for r in rels if r["relation_type"] == "sibling")
    implied_id = next(r["id"] for r in rels if (r["from_member_id"], r["to_member_id"]) == (p, b))
    rec = await client.post(
        f"/families/{unit}/records",
        json={"member_id": b, "record_type": "condition", "title": "BRCA1", "is_hereditary": True},
        headers=_auth(token),
    )
    assert rec.status_code == 201, rec.text

    async def b_relation() -> str | None:
        tree = (await client.get(f"/families/{unit}/tree", headers=_auth(token))).json()
        return next(n["relation"] for n in tree["nodes"] if n["id"] == b)

    async def risk() -> list[tuple[str, int]]:
        items = (
            await client.get(f"/families/{unit}/members/{me}/hereditary-risk", headers=_auth(token))
        ).json()
        return [(i["title"], i["degree"]) for i in items]

    assert await b_relation() == "Sibling"
    assert await risk() == [("BRCA1", 1)]

    resp = await client.delete(f"/families/{unit}/relationships/{sibling_id}", headers=_auth(token))
    assert resp.status_code == 204
    assert await b_relation() == "Sibling"  # still: both are children of Parent
    assert await risk() == [("BRCA1", 1)]

    resp = await client.delete(f"/families/{unit}/relationships/{implied_id}", headers=_auth(token))
    assert resp.status_code == 204
    assert await b_relation() is None
    assert await risk() == []


# --- atomic person + relationship -------------------------------------------------


@pytest.mark.asyncio
async def test_create_member_with_parent_relationship(client, monkeypatch):
    token, unit, me = await _context(client, "c1a@example.com")
    published: list[str] = []
    real_publish = members_api.publish_change

    async def _capture(redis, family_id, resource):
        published.append(resource)
        await real_publish(redis, family_id, resource)

    monkeypatch.setattr(members_api, "publish_change", _capture)
    new = await _add(
        client,
        token,
        unit,
        display_name="Dad",
        relationship={"other_member_id": me, "relation_type": "parent", "new_is_parent": True},
    )
    assert _edges(await _rels(client, token, unit)) == {(new, me, "parent")}
    # Other devices refresh their relationship list too, not only the people list and tree.
    assert published == ["members", "tree", "relationships"]
    published.clear()
    await _add(client, token, unit, display_name="Friend")
    assert published == ["members", "tree"]


@pytest.mark.asyncio
async def test_create_member_with_relationship_locks_unit_before_insert(client, monkeypatch):
    """The unit lock must come BEFORE the new person's INSERT. On Postgres that INSERT's
    foreign-key check holds KEY SHARE on the family row, so taking FOR UPDATE only afterwards
    (inside _add_relationship) is a lock upgrade: two concurrent adds in one unit deadlock and
    one returns 500. SQLite has no row locks, so this pins the ORDER instead (the spy's count
    query autoflushes, so a person merely added to the session would be counted too)."""
    token, unit, me = await _context(client, "c1g@example.com")
    real_lock = members_api.lock_family
    seen: list[int] = []

    async def _spy(session, family_id):
        seen.append(
            (
                await session.execute(
                    select(func.count())
                    .select_from(FamilyMember)
                    .where(
                        FamilyMember.family_id == family_id,
                        FamilyMember.display_name == "Locked in order",
                    )
                )
            ).scalar_one()
        )
        await real_lock(session, family_id)

    monkeypatch.setattr(members_api, "lock_family", _spy)
    new = await _add(
        client,
        token,
        unit,
        display_name="Locked in order",
        relationship={"other_member_id": me, "relation_type": "parent", "new_is_parent": True},
    )
    assert seen and seen[0] == 0, seen
    assert _edges(await _rels(client, token, unit)) == {(new, me, "parent")}


@pytest.mark.asyncio
async def test_create_member_as_child(client):
    token, unit, me = await _context(client, "c1b@example.com")
    new = await _add(
        client,
        token,
        unit,
        display_name="Kid",
        relationship={"other_member_id": me, "relation_type": "parent", "new_is_parent": False},
    )
    assert _edges(await _rels(client, token, unit)) == {(me, new, "parent")}


@pytest.mark.asyncio
async def test_create_member_as_full_sibling_links_shared_parents(client):
    token, unit, me = await _context(client, "c1c@example.com")
    p = await _add(client, token, unit, display_name="Mum")
    assert (await _relate(client, token, unit, p, me, "parent")).status_code == 201
    new = await _add(
        client,
        token,
        unit,
        display_name="Sis",
        relationship={"other_member_id": me, "relation_type": "sibling"},
    )
    edges = _edges(await _rels(client, token, unit))
    assert (p, new, "parent") in edges
    assert (new, me, "sibling") in edges
    assert len(edges) == 3


@pytest.mark.asyncio
async def test_create_member_with_foreign_target_creates_nothing(client):
    token, unit, _ = await _context(client, "c1d@example.com")
    other_token, other_unit, other_me = await _context(client, "c1d-other@example.com")
    mine_before = (await _members(client, token, unit), await _rels(client, token, unit))
    theirs_before = (
        await _members(client, other_token, other_unit),
        await _rels(client, other_token, other_unit),
    )
    resp = await client.post(
        f"/families/{unit}/members",
        json={
            "display_name": "Sneaky",
            "relationship": {"other_member_id": other_me, "relation_type": "parent"},
        },
        headers=_auth(token),
    )
    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "family member not found"
    assert (await _members(client, token, unit), await _rels(client, token, unit)) == mine_before
    assert (
        await _members(client, other_token, other_unit),
        await _rels(client, other_token, other_unit),
    ) == theirs_before


@pytest.mark.asyncio
async def test_create_member_with_unknown_target_creates_nothing(client):
    token, unit, me = await _context(client, "c1e@example.com")
    before = len(await _members(client, token, unit))
    resp = await client.post(
        f"/families/{unit}/members",
        json={
            "display_name": "Grandad",
            "relationship": {"other_member_id": str(uuid.uuid4()), "relation_type": "parent"},
        },
        headers=_auth(token),
    )
    # The same answer as for another family's person: no existence oracle.
    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "family member not found"
    assert len(await _members(client, token, unit)) == before
    assert await _rels(client, token, unit) == []
    # A retry with a valid target lands exactly one person and one edge.
    new = await _add(
        client,
        token,
        unit,
        display_name="Grandad",
        relationship={"other_member_id": me, "relation_type": "parent"},
    )
    assert len(await _members(client, token, unit)) == before + 1
    assert _edges(await _rels(client, token, unit)) == {(new, me, "parent")}


class _RecordingDispatcher(InlineDispatcher):
    """Notes which parent edges existed when a record was handed to propagation."""

    def __init__(self) -> None:
        self.edges_seen: list[set[tuple[uuid.UUID, uuid.UUID]]] = []

    async def propagate(self, session, record, shared_by_user_id) -> None:
        rels = (
            await session.execute(
                select(MemberRelationship).where(MemberRelationship.family_id == record.family_id)
            )
        ).scalars()
        self.edges_seen.append({(r.from_member_id, r.to_member_id) for r in rels})
        await super().propagate(session, record, shared_by_user_id)


@pytest.mark.asyncio
async def test_deceased_parent_cause_of_death_created_after_edge(client):
    token, unit, me = await _context(client, "c1f@example.com")
    recorder = _RecordingDispatcher()
    app.dependency_overrides[get_dispatcher] = lambda: recorder
    mum = await _add(
        client,
        token,
        unit,
        display_name="Mum",
        sex="female",
        is_deceased=True,
        deceased_on="2010-05-01",
        cause_of_death="Breast cancer",
        cause_of_death_hereditary=True,
        relationship={"other_member_id": me, "relation_type": "parent", "new_is_parent": True},
    )
    # Propagation (auto-share + first-degree nudges) saw the new edge.
    assert recorder.edges_seen == [{(uuid.UUID(mum), uuid.UUID(me))}]
    records = (await client.get(f"/families/{unit}/records", headers=_auth(token))).json()
    assert [(r["member_id"], r["title"]) for r in records] == [(mum, "Breast cancer")]
    risk = (
        await client.get(f"/families/{unit}/members/{me}/hereditary-risk", headers=_auth(token))
    ).json()
    assert [(i["title"], i["relative_id"], i["degree"]) for i in risk] == [
        ("Breast cancer", mum, 1)
    ]
