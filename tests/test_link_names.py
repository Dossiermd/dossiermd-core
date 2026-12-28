"""Linking a person between two families that hold their own keys: each sees who it is about.

The other family's names open only on its own devices, so the name travels on the link, sealed
once to the family that has to read it (``app/services/link_names.py``).
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import func, select

from app import db
from app.api import links as links_api
from app.api.members import _merge_demographics
from app.models.connection import UnitConnection
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.family_key import VaultBatch
from app.models.member_link import LinkStatus, MemberLink
from app.security import boundary
from app.services.link_names import shown_name
from tests.key_change_helpers import ChangedDevice, change_keys, new_keys
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_tno_outward_reports import Keyed, _member

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]


class Pair:
    """Amy's family, which records her brother Bob, connected with Bob's own family."""

    amy: Keyed
    bob: Keyed
    amy_self: str
    bob_self: str
    brother: str
    cid: str

    async def propose(self):
        return await self.amy.post(
            f"/families/{self.amy.fid}/connections/{self.cid}/links", {"member_id": self.brother}
        )

    async def confirm(self, link_id: str):
        return await self.bob.post(
            f"/families/{self.bob.fid}/links/{link_id}/confirm", {"member_id": self.bob_self}
        )

    async def links(self, who: Keyed | ChangedDevice) -> list[dict]:
        answer = await who.get(f"/families/{who.fid}/connections/{self.cid}/links")
        assert answer.status_code == 200, answer.text
        return answer.json()


@pytest.fixture
async def pair(client) -> Pair:
    p = Pair()
    p.amy, p.amy_self = await _member(client, "links-amy")
    p.bob, p.bob_self = await _member(client, "links-bob")
    added = await p.amy.post(
        f"/families/{p.amy.fid}/members", {"display_name": "Bob (brother)", "birth_year": 1980}
    )
    assert added.status_code == 201, added.text
    p.brother = added.json()["id"]
    asked = await p.amy.post(
        f"/units/{p.amy.fid}/connections", {"target_family_id": str(p.bob.fid)}
    )
    assert asked.status_code == 201, asked.text
    p.cid = asked.json()["id"]
    accepted = await p.bob.post(f"/connections/{p.cid}/accept")
    assert accepted.status_code == 200, accepted.text
    return p


async def _row(link_id: str) -> MemberLink:
    async with db.SessionLocal() as session:
        row = await session.get(MemberLink, uuid.UUID(link_id))
        assert row is not None
        return row


async def _own_name(who: Keyed, member_id: str) -> str:
    members = (await who.get(f"/families/{who.fid}/members")).json()
    return next(m["display_name"] for m in members if m["id"] == member_id)


async def test_both_families_see_who_is_linked(pair: Pair):
    proposed = await pair.propose()
    assert proposed.status_code == 201, proposed.text
    assert proposed.json()["a_member_name"] == "Bob (brother)"
    link_id = proposed.json()["id"]

    # Bob's family is asked about someone it can name before it answers.
    [asked] = await pair.links(pair.bob)
    assert (asked["a_member_name"], asked["a_member_birth_year"]) == ("Bob (brother)", 1980)
    assert asked["b_member_name"] is None
    stored = await _row(link_id)
    assert stored.a_name_ciphertext and b"Bob" not in stored.a_name_ciphertext

    bob_name = await _own_name(pair.bob, pair.bob_self)
    confirmed = await pair.confirm(link_id)
    assert confirmed.status_code == 200, confirmed.text
    for body in (confirmed.json(), *await pair.links(pair.bob), *await pair.links(pair.amy)):
        assert body["status"] == "confirmed"
        assert (body["a_member_name"], body["b_member_name"]) == ("Bob (brother)", bob_name)


async def test_a_request_without_keys_is_asked_for_them(client, pair: Pair):
    await pair.propose()
    answer = await client.get(
        f"/families/{pair.bob.fid}/connections/{pair.cid}/links",
        headers={"Authorization": f"Bearer {pair.bob.access}"},
    )
    assert answer.status_code == 428, answer.text
    assert answer.json()["detail"]["code"] == "vault_locked"


async def test_the_name_survives_the_fold(pair: Pair):
    link_id = (await pair.propose()).json()["id"]
    before = (await _row(link_id)).a_name_ciphertext
    written = await pair.bob.post(f"/families/{pair.bob.fid}/members", {"display_name": "Cleo"})
    assert written.status_code == 201, written.text
    async with db.SessionLocal() as session:
        left = await session.scalar(
            select(func.count())
            .select_from(VaultBatch)
            .where(VaultBatch.family_id == uuid.UUID(str(pair.bob.fid)))
        )
    assert left == 0
    assert (await _row(link_id)).a_name_ciphertext != before
    assert (await pair.links(pair.bob))[0]["a_member_name"] == "Bob (brother)"


@pytest.mark.parametrize("side", ["amy", "bob"])
async def test_each_familys_names_survive_its_key_change(client, pair: Pair, side: str):
    link_id = (await pair.propose()).json()["id"]
    bob_name = await _own_name(pair.bob, pair.bob_self)
    assert (await pair.confirm(link_id)).status_code == 200
    who = getattr(pair, side)
    fresh, args = new_keys(who.reg)
    assert await change_keys(who.reg, args) == 2
    [seen] = await pair.links(ChangedDevice(client, fresh, who.access))
    assert (seen["a_member_name"], seen["b_member_name"]) == ("Bob (brother)", bob_name)


async def test_a_rename_never_changes_the_name_that_was_offered(pair: Pair):
    await pair.propose()
    renamed = await pair.amy.client.patch(
        path := f"/families/{pair.amy.fid}/members/{pair.brother}",
        json={"display_name": "Someone else"},
        headers=pair.amy.headers("PATCH", path),
    )
    assert renamed.status_code == 200, renamed.text
    assert (await pair.links(pair.bob))[0]["a_member_name"] == "Bob (brother)"


async def test_nobody_confirms_a_person_they_cannot_name(pair: Pair):
    link_id = (await pair.propose()).json()["id"]
    async with db.SessionLocal() as session:
        (await session.get(MemberLink, uuid.UUID(link_id))).a_name_ciphertext = None
        await session.commit()
    refused = await pair.confirm(link_id)
    assert refused.status_code == 409, refused.text
    assert "can't show who this is" in refused.json()["detail"]
    assert (await _row(link_id)).status == LinkStatus.pending
    # A name moved here from another link does not open either.
    async with db.SessionLocal() as session:
        row = await session.get(MemberLink, uuid.UUID(link_id))
        row.a_name_ciphertext = b"\x02\x00" + b"\x01" * 60
        await session.commit()
    assert (await pair.confirm(link_id)).status_code == 409


async def test_a_full_allowance_stops_an_offer_but_not_an_answer(pair: Pair, monkeypatch):
    link_id = (await pair.propose()).json()["id"]
    monkeypatch.setattr(boundary, "MAX_OUTSIDER_PENDING_VAULT_BATCHES", 0)
    # The 428 for the other family's backlog would name a family the caller has no keys for.
    other = await pair.amy.post(
        f"/families/{pair.amy.fid}/connections/{pair.cid}/links", {"member_id": pair.amy_self}
    )
    assert other.status_code == 409, other.text
    assert "needs to open DossierMD" in other.json()["detail"]
    assert len(await pair.links(pair.amy)) == 1

    confirmed = await pair.confirm(link_id)
    assert confirmed.status_code == 200, confirmed.text
    [seen] = await pair.links(pair.amy)
    assert (seen["status"], seen["b_member_name"]) == ("confirmed", None)


@pytest.mark.parametrize("how", ["remove", "disconnect", "erase"])
async def test_a_name_goes_when_the_link_or_the_person_does(pair: Pair, how: str):
    from app.services.erasure.sweep import sweep_person

    link_id = (await pair.propose()).json()["id"]
    assert (await pair.confirm(link_id)).status_code == 200
    row = await _row(link_id)
    assert row.a_name_ciphertext and row.b_name_ciphertext
    if how == "remove":
        ended = await pair.amy.post(f"/families/{pair.amy.fid}/links/{link_id}/remove")
        assert ended.status_code == 200, ended.text
    elif how == "disconnect":
        path = f"/connections/{pair.cid}/revoke"
        ended = await pair.amy.client.post(
            path, params={"family_id": str(pair.amy.fid)}, headers=pair.amy.headers("POST", path)
        )
        assert ended.status_code == 200, ended.text
    else:
        async with db.SessionLocal() as session:
            await sweep_person(
                session,
                uuid.UUID(str(pair.amy.fid)),
                uuid.UUID(pair.brother),
                stays="placeholder",
            )
            # Bob's family holds the key of that name: its key change must wait for this.
            assert {uuid.UUID(str(f)) for f in (pair.amy.fid, pair.bob.fid)} <= set(
                session.info["family_crypto_locks"]
            )
            await session.commit()
    row = await _row(link_id)
    assert row.a_name_ciphertext is None
    # Erasing Amy's record of Bob takes that name only, not the one Bob's family gave.
    assert (row.b_name_ciphertext is None) == (how != "erase")


async def test_someone_who_runs_both_families_acts_for_the_one_they_name(client, pair: Pair):
    async with db.SessionLocal() as session:
        conn = await session.get(UnitConnection, uuid.UUID(pair.cid))
        session.add(
            Membership(
                user_id=conn.requested_by_user_id,
                family_id=uuid.UUID(str(pair.bob.fid)),
                role=Role.owner,
            )
        )
        await session.commit()
    link_id = (await pair.propose()).json()["id"]
    auth = {"Authorization": f"Bearer {pair.amy.access}"}
    # The offering family can't answer its own offer, even through someone who runs both.
    own = await pair.amy.post(
        f"/families/{pair.amy.fid}/links/{link_id}/confirm", {"member_id": pair.brother}
    )
    assert own.status_code == 404, own.text
    # A person of the other family is never offered from this one.
    swapped = await pair.amy.post(
        f"/families/{pair.amy.fid}/connections/{pair.cid}/links", {"member_id": pair.bob_self}
    )
    assert swapped.status_code == 404, swapped.text
    removed = await client.post(f"/families/{pair.bob.fid}/links/{link_id}/remove", headers=auth)
    assert removed.status_code == 200, removed.text


async def test_strangers_and_other_connections_get_one_answer(client, pair: Pair):
    link_id = (await pair.propose()).json()["id"]
    eve, eve_self = await _member(client, "links-eve")
    for path, body in (
        (f"/families/{eve.fid}/connections/{pair.cid}/links", {"member_id": eve_self}),
        (f"/families/{pair.bob.fid}/connections/{pair.cid}/links", {"member_id": pair.bob_self}),
        (f"/families/{eve.fid}/links/{link_id}/confirm", {"member_id": eve_self}),
        (f"/families/{pair.bob.fid}/links/{link_id}/confirm", {"member_id": pair.bob_self}),
        (f"/families/{eve.fid}/links/{link_id}/remove", None),
        (f"/families/{pair.bob.fid}/links/{link_id}/remove", None),
    ):
        answer = await eve.post(path, body)
        assert answer.status_code == 404, (path, answer.text)
    assert (await eve.get(f"/families/{eve.fid}/connections/{pair.cid}/links")).status_code == 404


async def test_a_link_offered_by_a_move_can_be_confirmed(pair: Pair):
    from app.services.connection_authority import (
        lock_connection_families,
        request_bridge,
        sever_connection_links,
    )

    amy, bob = uuid.UUID(str(pair.amy.fid)), uuid.UUID(str(pair.bob.fid))
    async with db.SessionLocal() as session:
        old = await session.get(UnitConnection, uuid.UUID(pair.cid))
        actor = old.requested_by_user_id
        old.status = "revoked"
        await sever_connection_links(session, old)
        await session.commit()
        await lock_connection_families(session, (amy, bob))
        conn, link = await request_bridge(
            session,
            requester_family_id=amy,
            addressee_family_id=bob,
            proposer_user_id=actor,
            proposer_member_id=uuid.UUID(pair.brother),
            suggested_member_id=uuid.UUID(pair.bob_self),
            proposer_member_name="Bob (brother)",
        )
        await session.commit()
        pair.cid, link_id = str(conn.id), str(link.id)
    assert (await pair.bob.post(f"/connections/{pair.cid}/accept")).status_code == 200
    [asked] = await pair.links(pair.bob)
    assert asked["a_member_name"] == "Bob (brother)"
    assert asked["suggested_member_id"] == pair.bob_self
    assert (await pair.links(pair.amy))[0]["suggested_member_id"] is None
    assert (await pair.confirm(link_id)).status_code == 200


async def test_the_connected_tree_never_sends_a_blank_name(pair: Pair):
    link_id = (await pair.propose()).json()["id"]
    assert (await pair.confirm(link_id)).status_code == 200
    child = await pair.bob.post(f"/families/{pair.bob.fid}/members", {"display_name": "Cleo"})
    assert child.status_code == 201, child.text
    tree = await pair.amy.get(f"/families/{pair.amy.fid}/tree/connected")
    assert tree.status_code == 200, tree.text
    names = {
        rep["member_id"]: node["display_name"]
        for node in tree.json()["nodes"]
        for rep in node["representations"]
    }
    assert names[pair.bob_self] == names[pair.brother] == "Bob (brother)"
    assert names[pair.amy_self]
    assert names[child.json()["id"]] is None


async def test_names_are_stripped_of_marks_that_disguise_them():
    assert shown_name("Ann\u202egnihton\u202c\n B\x00ob ") == "Anngnihton Bob"
    assert shown_name("\u2067\n") == ""
    assert shown_name("\u200b\u2060\u00ad \u200e") == ""
    assert shown_name("\u3164\u115f\u1160 \uffa0") == shown_name("\u2800") == ""
    assert shown_name("\u034f\ufe0f") == shown_name("\U0001d159") == ""
    # Joiners belong to names in several scripts.
    assert shown_name("نیک\u200cنام") == "نیک\u200cنام"


async def test_a_name_sealed_again_meanwhile_is_still_shown(pair: Pair, monkeypatch):
    """Another device of the family folds the one-way write while this one asks for the links."""
    await pair.propose()
    real = links_api.acquire_family_crypto_read_lock
    pending = select(func.count(VaultBatch.id)).where(
        VaultBatch.family_id == uuid.UUID(str(pair.bob.fid))
    )

    async def after_a_fold(session, family_id):
        async with db.SessionLocal() as other:
            assert await other.scalar(pending)
        renamed = await pair.bob.client.patch(
            f"/families/{pair.bob.fid}/members/{pair.bob_self}",
            json={"display_name": "Robert"},
            headers=pair.bob.headers("PATCH", f"/families/{pair.bob.fid}/members/{pair.bob_self}"),
        )
        assert renamed.status_code == 200, renamed.text
        async with db.SessionLocal() as other:
            assert not await other.scalar(pending)
        return await real(session, family_id)

    monkeypatch.setattr(links_api, "acquire_family_crypto_read_lock", after_a_fold)
    [asked] = await pair.links(pair.bob)
    assert asked["a_member_name"] == "Bob (brother)"


@pytest.mark.parametrize("deleting", ["person", "family"])
async def test_a_person_being_deleted_is_not_named(pair: Pair, deleting):
    await pair.propose()
    async with db.SessionLocal() as session:
        row = await (
            session.get(FamilyMember, uuid.UUID(pair.brother))
            if deleting == "person"
            else session.get(Family, uuid.UUID(str(pair.amy.fid)))
        )
        row.erasure_requested_at = datetime.datetime.now(tz=datetime.UTC)
        await session.commit()
    [asked] = await pair.links(pair.bob)
    assert (asked["a_member_name"], asked["a_member_birth_year"]) == (None, None)


async def test_a_farther_family_does_not_name_someone_a_linked_family_records():
    mine, linked, farther = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    def person(family_id: uuid.UUID, **name) -> FamilyMember:
        return FamilyMember(id=uuid.uuid4(), family_id=family_id, is_deceased=False, **name)

    sealed = person(linked, display_name="", display_name_ciphertext=b"sealed")
    clear = person(farther, display_name="Private name")
    direct = {mine, linked}
    assert _merge_demographics([sealed, clear], mine, direct).display_name is None
    # A blood relative whom only the farther family records keeps the name.
    assert _merge_demographics([clear], mine, direct).display_name == "Private name"
