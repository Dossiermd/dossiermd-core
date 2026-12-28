"""Disconnect and keep their people: the names of the copies, the family links that can't come
along, and a household larger than the daily new-person allowance."""

from __future__ import annotations

import datetime
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

import app.db as db
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family import Family, FamilyMember
from app.models.family_key import VaultBatch
from app.models.member_link import LinkStatus, MemberLink
from app.models.quota import PersonCreationDaily
from app.models.relationship import MemberRelationship, RelationType
from app.security.boundary import open_public_family_cipher
from app.security.grant_context import with_vault_bundle
from app.security.tno_metadata import hydrate_member_display_names
from tests.test_disconnect_consequences import _auth, _ctx
from tests.test_tno_v3_plaintext_paths import _self_id, _statements, _vault

pytestmark = pytest.mark.asyncio

P, S = RelationType.parent, RelationType.sibling


async def _family(client, tag: str, *, sealed: bool = False) -> SimpleNamespace:
    """A household with its owner. ``sealed``: ``_person`` seals the names it adds, as a device
    does; otherwise they are readable, which tells the tests who was copied."""
    if sealed:
        v = await _vault(client, f"{tag}@example.com")
        return SimpleNamespace(
            token=v.access, id=v.fid, me=await _self_id(v), user=v.uid, vault=v, sealed=True
        )
    token, unit, me = await _ctx(client, f"{tag}@example.com")
    user = (await client.get("/me", headers=_auth(token))).json()["id"]
    return SimpleNamespace(
        token=token,
        id=uuid.UUID(unit),
        me=uuid.UUID(me),
        user=uuid.UUID(user),
        vault=client._transport._device_with(user),
        sealed=False,
    )


async def _person(session, fam, name: str) -> uuid.UUID:
    person = FamilyMember(family_id=fam.id, display_name="" if fam.sealed else name)
    session.add(person)
    await session.flush()
    if fam.sealed:
        async with open_public_family_cipher(session, fam.id) as cipher:
            person.display_name_ciphertext = cipher.encrypt_str(
                name, context=person.aad_context("display_name_ciphertext")
            )
    return person.id


def _edge(session, fam, frm, to, kind=P, **flags) -> None:
    session.add(
        MemberRelationship(
            family_id=fam.id, from_member_id=frm, to_member_id=to, relation_type=kind, **flags
        )
    )


def _confirm(session, conn_id, a, a_person, b, b_person) -> None:
    session.add(
        MemberLink(
            connection_id=conn_id,
            a_family_id=a.id,
            a_member_id=a_person,
            b_family_id=b.id,
            b_member_id=b_person,
            status=LinkStatus.confirmed,
        )
    )


async def _link(session, a, a_person, b, b_person) -> uuid.UUID:
    conn = UnitConnection(
        requester_family_id=a.id,
        addressee_family_id=b.id,
        requested_by_user_id=a.user,
        status=ConnectionStatus.accepted,
    )
    session.add(conn)
    await session.flush()
    _confirm(session, conn.id, a, a_person, b, b_person)
    return conn.id


async def _keep(client, fam, conn_id):
    return await client.post(
        f"/connections/{conn_id}/revoke?family_id={fam.id}&mode=preserve", headers=_auth(fam.token)
    )


async def _people(fam) -> dict[uuid.UUID, FamilyMember]:
    async with db.SessionLocal() as s:
        rows = list(await s.scalars(select(FamilyMember).where(FamilyMember.family_id == fam.id)))
        if not fam.sealed:
            with with_vault_bundle(fam.vault.bundle(fam.id)):
                await hydrate_member_display_names(s, fam.id, rows)
            s.expunge_all()
        return {m.id: m for m in rows}


async def _edges(fam) -> set[tuple[str, str]]:
    people = await _people(fam)
    async with db.SessionLocal() as s:
        rels = await s.scalars(
            select(MemberRelationship).where(MemberRelationship.family_id == fam.id)
        )
        return {
            (people[e.from_member_id].display_name, people[e.to_member_id].display_name)
            for e in rels
        }


async def _spent(fam) -> int:
    async with db.SessionLocal() as s:
        return (
            await s.scalar(
                select(func.sum(PersonCreationDaily.created_count)).where(
                    PersonCreationDaily.actor_user_id == fam.user
                )
            )
            or 0
        )


async def _reset_spent(fam, count: int = 0) -> None:
    async with db.SessionLocal() as s:
        await s.execute(
            PersonCreationDaily.__table__.delete().where(
                PersonCreationDaily.actor_user_id == fam.user
            )
        )
        if count:
            today = datetime.datetime.now(datetime.UTC).date()
            s.add(PersonCreationDaily(actor_user_id=fam.user, utc_day=today, created_count=count))
        await s.commit()


# --- names -------------------------------------------------------------------------------


@pytest.mark.parametrize("theirs_sealed", [False, True])
async def test_kept_people_have_a_name_and_a_sealing_family_never_stores_it_in_clear(
    client, theirs_sealed
):
    tag = f"keep-names-{theirs_sealed}".lower()
    a = await _family(client, f"{tag}-a", sealed=True)
    b = await _family(client, f"{tag}-b", sealed=theirs_sealed)
    async with db.SessionLocal() as s:
        kids = [await _person(s, b, f"Zebedee {i}") for i in range(3)]
        for kid in kids:
            _edge(s, b, b.me, kid)
        conn = await _link(s, a, a.me, b, b.me)
        family_name = (await s.get(Family, b.id)).name
        await s.commit()
    before = await _people(a)

    with _statements() as written:
        r = await _keep(client, a, conn)
    assert r.status_code == 200, r.text
    copies = [m for mid, m in (await _people(a)).items() if mid not in before]
    assert len(copies) == 3

    expected = [f"Relative from {family_name}"[:200]] * 3
    if not theirs_sealed:
        expected = [f"Zebedee {i}" for i in range(3)]
    assert all(m.display_name == "" and m.display_name_ciphertext for m in copies)
    assert not [row for row in written if "Zebedee" in row or "Relative from" in row]
    async with db.SessionLocal() as s:
        batches = await s.scalars(select(VaultBatch).where(VaultBatch.family_id == a.id))
        used = {bytes(m.display_name_ciphertext)[:17] for m in copies}
        assert len(used) == 1 and list(batches)  # one batch, however many people
        with with_vault_bundle(a.vault.bundle()):
            await hydrate_member_display_names(s, a.id, copies)
    assert sorted(m.display_name for m in copies) == sorted(expected)


# --- links that can't be kept ------------------------------------------------------------


async def _uncle_in_two_households(client, tag: str, *, shown: bool = True):
    """Ann's father is linked with Bob's and Carl's households. Both record the uncle; only
    Bob's records the uncle's adopted child. Not ``shown``: Carl's household doesn't know the uncle."""
    a, b, c = [await _family(client, f"{tag}-{n}") for n in "abc"]
    async with db.SessionLocal() as s:
        dad = await _person(s, a, "Dad")
        _edge(s, a, dad, a.me)
        uncle_b, child = await _person(s, b, "Uncle"), await _person(s, b, "Cousin")
        _edge(s, b, b.me, uncle_b, S)
        _edge(s, b, uncle_b, child, biological=False)
        partner = await _person(s, b, "Partner")
        _edge(s, b, partner, child, biological=False)
        ab = await _link(s, a, dad, b, b.me)
        await _link(s, a, dad, c, c.me)
        if shown:
            uncle_c = await _person(s, c, "Uncle")
            _edge(s, c, c.me, uncle_c, S)
            await _link(s, b, uncle_b, c, uncle_c)
        await s.commit()
    return a, ab


async def test_a_link_to_someone_another_household_still_shows_is_reported(client):
    a, ab = await _uncle_in_two_households(client, "lost-link")
    r = await _keep(client, a, ab)
    assert r.status_code == 200, r.text
    # The uncle stays through Carl's household; the child was shown only because Bob's was
    # connected, so only the child and the partner are copied, without his link.
    names = [m.display_name for m in (await _people(a)).values()]
    assert "Cousin" in names and "Uncle" not in names
    assert r.json()["relationships_not_kept"] == 1
    assert ("Partner", "Cousin") in await _edges(a)


async def test_nothing_is_reported_when_every_link_comes_along(client):
    a, ab = await _uncle_in_two_households(client, "whole", shown=False)
    r = await _keep(client, a, ab)
    assert r.json()["relationships_not_kept"] == 0
    edges = await _edges(a)
    assert ("Uncle", "Cousin") in edges and {("Dad", "Uncle"), ("Uncle", "Dad")} & edges


async def test_a_link_between_my_own_people_only_they_recorded_is_kept(client):
    """Nobody needs copying, but the other household alone says two of mine are siblings."""
    a, b = [await _family(client, f"mine-{n}") for n in "ab"]
    async with db.SessionLocal() as s:
        aunt = await _person(s, a, "Aunt")
        aunt_b = await _person(s, b, "Aunt")
        _edge(s, b, b.me, aunt_b, S)
        conn = await _link(s, a, a.me, b, b.me)
        _confirm(s, conn, a, aunt, b, aunt_b)
        await s.commit()
    r = await _keep(client, a, conn)
    assert r.json()["relationships_not_kept"] == 0
    async with db.SessionLocal() as s:
        [rel] = await s.scalars(
            select(MemberRelationship).where(MemberRelationship.family_id == a.id)
        )
    assert {rel.from_member_id, rel.to_member_id} == {a.me, aunt}


async def test_a_link_that_contradicts_mine_is_reported(client):
    """They call two of my people siblings; I have one as the other's parent."""
    a, b = [await _family(client, f"clash-{n}") for n in "ab"]
    async with db.SessionLocal() as s:
        dad, dad_b = await _person(s, a, "Dad"), await _person(s, b, "Dad")
        _edge(s, a, dad, a.me)
        _edge(s, b, b.me, dad_b, S)
        conn = await _link(s, a, a.me, b, b.me)
        _confirm(s, conn, a, dad, b, dad_b)
        await s.commit()
    assert (await _keep(client, a, conn)).json()["relationships_not_kept"] == 1


async def test_two_of_my_people_joined_to_the_others_only_through_the_ended_link(client):
    """Carl alone records my Dad and Aunt as siblings, and only Bob's household joins his
    records of them to mine. Carl's household stays connected through someone else."""
    a, b, c = [await _family(client, f"joined-{n}") for n in "abc"]
    async with db.SessionLocal() as s:
        dad, aunt = [await _person(s, a, n) for n in ("Dad", "Aunt")]
        dad_b, aunt_b = [await _person(s, b, n) for n in ("Dad", "Aunt")]
        dad_c, aunt_c = [await _person(s, c, n) for n in ("Dad", "Aunt")]
        _edge(s, a, dad, a.me)
        _edge(s, c, dad_c, aunt_c, S)
        ab = await _link(s, a, dad, b, dad_b)
        _confirm(s, ab, a, aunt, b, aunt_b)
        bc = await _link(s, b, dad_b, c, dad_c)
        _confirm(s, bc, b, aunt_b, c, aunt_c)
        await _link(s, a, a.me, c, c.me)
        await s.commit()
    r = await _keep(client, a, ab)
    assert r.json()["relationships_not_kept"] == 0
    assert {("Dad", "Aunt"), ("Aunt", "Dad")} & await _edges(a)


async def test_a_weaker_version_of_a_link_that_stays_is_not_stored(client):
    a, b, c = [await _family(client, f"weak-{n}") for n in "abc"]
    async with db.SessionLocal() as s:
        dad = await _person(s, a, "Dad")
        for other, blood in ((b, False), (c, True)):
            theirs = await _person(s, other, "Dad")
            _edge(s, other, theirs, other.me, biological=blood)
            conn = await _link(s, a, a.me, other, other.me)
            _confirm(s, conn, a, dad, other, theirs)
            if other is b:
                ab = conn
        await s.commit()
    r = await _keep(client, a, ab)
    assert r.json()["relationships_not_kept"] == 0
    assert await _edges(a) == set()  # Carl's household still shows the blood link


@pytest.mark.parametrize("mine", [True, False])
async def test_a_link_left_in_a_weaker_version_is_reported(client, mine):
    """Bob records the uncle as the cousin's blood parent. What stays, my own record or
    Carl's, calls him adoptive."""
    tag = f"weaker-{mine}".lower()
    a, b, c = [await _family(client, f"{tag}-{n}") for n in "abc"]
    async with db.SessionLocal() as s:
        keeper = a if mine else c
        uncle, cousin = [await _person(s, keeper, n) for n in ("Uncle", "Cousin")]
        uncle_b, cousin_b = [await _person(s, b, n) for n in ("Uncle", "Cousin")]
        _edge(s, keeper, uncle, cousin, biological=False)
        _edge(s, b, uncle_b, cousin_b)
        ab = await _link(s, a, a.me, b, b.me)
        if mine:
            _confirm(s, ab, a, uncle, b, uncle_b)
            _confirm(s, ab, a, cousin, b, cousin_b)
        else:
            # Carl's records join Bob's only through mine, so Bob's version really goes.
            ac = await _link(s, a, a.me, c, c.me)
            uncle_a = await _person(s, a, "Uncle")
            _confirm(s, ab, a, uncle_a, b, uncle_b)
            _confirm(s, ac, a, uncle_a, c, uncle)
            cousin_a = await _person(s, a, "Cousin")
            _confirm(s, ab, a, cousin_a, b, cousin_b)
            _confirm(s, ac, a, cousin_a, c, cousin)
        await s.commit()
    r = await _keep(client, a, ab)
    # With both people mine and no record of my own, Bob's version is simply stored.
    assert r.json()["relationships_not_kept"] == (1 if mine else 0)
    async with db.SessionLocal() as s:
        [rel] = await s.scalars(
            select(MemberRelationship).where(MemberRelationship.family_id == a.id)
        )
    assert rel.biological is not mine


async def test_someone_their_family_is_deleting_is_not_copied(client):
    a, b = [await _family(client, f"erasing-{n}") for n in "ab"]
    async with db.SessionLocal() as s:
        for name in ("Going", "Staying"):
            person = await _person(s, b, name)
            _edge(s, b, b.me, person)
            if name == "Going":
                (await s.get(FamilyMember, person)).erasure_requested_at = datetime.datetime.now(
                    datetime.UTC
                )
        conn = await _link(s, a, a.me, b, b.me)
        await s.commit()
    r = await _keep(client, a, conn)
    assert r.status_code == 200 and r.json()["relationships_not_kept"] == 0
    names = {m.display_name for m in (await _people(a)).values()}
    assert "Staying" in names and "Going" not in names


async def test_a_link_to_someone_who_leaves_the_tree_is_not_reported(client):
    """Dan's household reaches mine only through Bob's; its people go and are not copied."""
    a, b, d = [await _family(client, f"gone-{n}") for n in "abd"]
    async with db.SessionLocal() as s:
        dad = await _person(s, a, "Dad")
        _edge(s, a, dad, a.me)
        ab = await _link(s, a, dad, b, b.me)
        await _link(s, b, b.me, d, d.me)
        _edge(s, d, d.me, await _person(s, d, "Half sibling"))
        await s.commit()
    r = await _keep(client, a, ab)
    assert r.json()["relationships_not_kept"] == 0
    assert "Half sibling" not in {m.display_name for m in (await _people(a)).values()}


async def test_a_plain_disconnect_reports_nothing(client):
    a, ab = await _uncle_in_two_households(client, "plain")
    r = await client.post(f"/connections/{ab}/revoke?family_id={a.id}", headers=_auth(a.token))
    assert r.status_code == 200 and r.json()["relationships_not_kept"] == 0


# --- the daily new-person allowance --------------------------------------------------------


async def _household_of(client, tag: str, size: int):
    a, b = await _family(client, f"{tag}-a"), await _family(client, f"{tag}-b")
    async with db.SessionLocal() as s:
        for i in range(size):
            _edge(s, b, b.me, await _person(s, b, f"Child {i}"))
        conn = await _link(s, a, a.me, b, b.me)
        await s.commit()
    await _reset_spent(a)
    return a, conn


async def test_a_household_larger_than_the_daily_allowance_takes_the_whole_day(client):
    a, conn = await _household_of(client, "large", 25)
    r = await _keep(client, a, conn)
    assert r.status_code == 200, r.text
    assert len(await _people(a)) == 26
    assert await _spent(a) == 20
    one_more = await client.post(
        f"/families/{a.id}/members", json={"display_name": "Later"}, headers=_auth(a.token)
    )
    assert one_more.status_code == 429


async def test_a_large_household_waits_for_an_unused_day(client):
    a, conn = await _household_of(client, "used", 25)
    await _reset_spent(a, 1)
    r = await _keep(client, a, conn)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "person_creation_limit"
    assert int(r.headers["retry-after"]) > 0
    # Nothing happened: nobody was copied and the connection still stands.
    assert len(await _people(a)) == 1
    async with db.SessionLocal() as s:
        assert (await s.get(UnitConnection, conn)).status == ConnectionStatus.accepted


async def test_a_small_household_spends_only_its_own_size(client):
    a, conn = await _household_of(client, "small", 5)
    assert (await _keep(client, a, conn)).status_code == 200
    assert await _spent(a) == 5


async def test_a_large_household_still_needs_seats(client):
    a, conn = await _household_of(client, "seats", 25)
    async with db.SessionLocal() as s:
        (await s.get(Family, a.id)).member_seats = 25
        await s.commit()
    r = await _keep(client, a, conn)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "member_limit_reached"
    assert await _spent(a) == 0
