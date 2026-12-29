"""Entries stored without the family's keys, and the graduation link that hands a person over.

The link carries the family's standard key but never the seed that opens every one-way batch. A
reading a phone synced after the link was made therefore blocked the handover until someone in
the family opened the record. Each link now has a key of its own, and the person's new batches
are sealed to it as well."""

from __future__ import annotations

import datetime
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select, update

import app.db as appdb
from app.models.family import Invitation, InvitationStatus
from app.models.family_key import FamilyKey, VaultBatch
from app.models.measurement import Measurement
from app.security.boundary import (
    compute_pub_vault_mac,
    mint_graduation_key,
    open_public_family_cipher,
)
from app.security.capability_wrap import open_graduation_bundle
from app.security.rotation import encrypted_models, flag_active_tno_window_for_rotation
from app.security.vault_grant import VaultKeyBundle
from app.services.moveout import _PRIVATE_KIND_LABELS, graduation_private_refusal
from tests.test_tno_account_invitations import INVITEE_PASSWORD, _person, _sign_up, _users
from tests.test_tno_account_support import bearer, login
from tests.test_tno_one_way_measurements import MARKER
from tests.test_tno_v3_sealed_names import _vault

pytestmark = pytest.mark.asyncio


def _reading(person: str, value: float = 70) -> dict[str, Any]:
    return {
        "member_id": person,
        "metric_type": "weight",
        "value": value,
        "unit": "kg",
        "measured_at": datetime.datetime.now(datetime.UTC).isoformat(),
    }


async def _sync(v, *readings: dict[str, Any]) -> None:
    """A phone's background sync: stored without the family's keys."""
    stored = await v.client.post(
        f"/families/{v.fid}/measurements/batch",
        headers={"Authorization": f"Bearer {v.access}", **MARKER},
        json={"measurements": list(readings)},
    )
    assert stored.status_code == 201, stored.text


async def _invite(v, person: str, email: str) -> tuple[str, str, str]:
    invitation = await v.post(
        f"/families/{v.fid}/members/{person}/graduation-invite", {"email": email}
    )
    return invitation["token"], invitation["link_key"], invitation["id"]


async def _batches(v) -> list[VaultBatch]:
    async with appdb.SessionLocal() as db:
        return list(await db.scalars(select(VaultBatch).where(VaultBatch.family_id == v.fid)))


async def _accept(client, mail, token: str, key: str, email: str):
    _, finished = await _sign_up(client, mail, token, email, kind="graduation", name=None, key=key)
    return finished


def _assert_waiting(finished) -> None:
    assert finished.status_code == 409, finished.text
    assert finished.json()["detail"]["code"] == "graduation_entries_waiting"


async def test_a_link_takes_readings_synced_after_it_was_sent(client, mail):
    v = await _vault(client, "grad-later-owner@example.com")
    person, email = await _person(v, "Grown Kid"), "grad-later-kid@example.com"
    token, key, _ = await _invite(v, person, email)
    await _sync(v, _reading(person, 70))
    await _sync(v, _reading(person, 71))

    # Nobody in the family opens the record in between.
    finished = await _accept(client, mail, token, key, email)
    assert finished.status_code == 201, finished.text
    signed_in, _ = await login(client, email=email, password=INVITEE_PASSWORD)
    me = (await client.get("/me", headers=bearer(signed_in.json()))).json()
    async with appdb.SessionLocal() as db:
        moved = await db.scalar(
            select(func.count())
            .select_from(Measurement)
            .where(Measurement.family_id == uuid.UUID(me["units"][0]["id"]))
        )
    assert moved == 2


async def test_an_invite_first_opens_what_already_waits(client, mail):
    v = await _vault(client, "grad-before-owner@example.com")
    person, email = await _person(v, "Grown Kid"), "grad-before-kid@example.com"
    await _sync(v, _reading(person))
    path = f"/families/{v.fid}/members/{person}/graduation-invite"

    # A device sends its standard key first; the answer makes it send the ingest seed too.
    standard = VaultKeyBundle(family_id=v.fid, key_epoch=1, dk_standard=bytearray(v.reg["dk_std"]))
    refused = await client.post(
        path, headers=v.headers("POST", path, standard), json={"email": email}
    )
    assert refused.status_code == 428, refused.text
    assert refused.json()["detail"]["code"] == "vault_pending_batches"
    async with appdb.SessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(Invitation)) == 0

    token, key, _ = await _invite(v, person, email)
    assert await _batches(v) == []
    finished = await _accept(client, mail, token, key, email)
    assert finished.status_code == 201, finished.text


async def test_no_link_is_made_while_an_entry_cannot_be_opened(client):
    """Unsealing is best effort. A link that could not open what is left would only be refused at
    the invited person's last step, so the inviter is told instead and the older link stays."""
    v = await _vault(client, "grad-stuck-owner@example.com")
    person, other = await _person(v, "Grown Kid"), await _person(v, "Sibling")
    email = "grad-stuck-kid@example.com"
    _, _, first = await _invite(v, person, email)
    await _sync(v, _reading(person))
    async with appdb.SessionLocal() as db:
        await db.execute(update(VaultBatch).values(commit_tag=b"\x00" * 32))
        await db.commit()

    path = f"/families/{v.fid}/members/{person}/graduation-invite"
    refused = await client.post(path, headers=v.headers("POST", path), json={"email": email})
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "graduation_entries_waiting"
    async with appdb.SessionLocal() as db:
        kept = await db.get(Invitation, uuid.UUID(first))
        assert kept.status is InvitationStatus.pending and kept.wrapped_graduation_bundle
    # Another person's stuck entry is no reason to refuse.
    await _invite(v, other, "grad-stuck-sibling@example.com")


async def test_only_the_invited_persons_own_batches_are_sealed_to_the_link(client):
    v = await _vault(client, "grad-scope-owner@example.com")
    person, sibling = await _person(v, "Grown Kid"), await _person(v, "Sibling")
    await _invite(v, person, "grad-scope-kid@example.com")

    # One upload holding both people is split, so the link opens only its own half.
    await _sync(v, _reading(person), _reading(sibling), _reading(person, 71))
    async with appdb.SessionLocal() as db:
        for kwargs in (
            {"member_id": uuid.UUID(person), "outsider": True},
            {"member_id": uuid.UUID(person), "private": True},
            {},
        ):
            async with open_public_family_cipher(db, v.fid, **kwargs):
                pass
        await db.commit()
    batches = await _batches(v)
    assert len(batches) == 5
    [wrapped] = [b for b in batches if b.graduation_wrap is not None]
    assert (str(wrapped.member_id), wrapped.slot, wrapped.outsider) == (person, 1, False)
    async with appdb.SessionLocal() as db:
        rows = await db.scalars(select(Measurement).where(Measurement.family_id == v.fid))
        sealed_in = {
            str(m.member_id): uuid.UUID(bytes=bytes(m.value_ciphertext[2:18])) for m in rows
        }
    assert sealed_in[person] == wrapped.id and sealed_in[sibling] != wrapped.id


async def test_an_entry_the_link_cannot_open_still_makes_the_handover_wait(client, mail):
    """The refusal says what to do, and doing it lets the same link work."""
    v = await _vault(client, "grad-wait-owner@example.com")
    person, email = await _person(v, "Grown Kid"), "grad-wait-kid@example.com"
    token, key, _ = await _invite(v, person, email)
    await _sync(v, _reading(person))
    async with appdb.SessionLocal() as db:
        await db.execute(update(VaultBatch).values(graduation_wrap=None))
        await db.commit()

    _assert_waiting(await _accept(client, mail, token, key, email))
    assert await _users(email) == 0
    [shown] = await v.get(f"/families/{v.fid}/measurements?member_id={person}")
    assert shown["value"] == 70
    assert await _batches(v) == []
    finished = await _accept(client, mail, token, key, email)
    assert finished.status_code == 201, finished.text


async def test_a_copy_moved_from_another_batch_does_not_open(client, mail):
    v = await _vault(client, "grad-moved-owner@example.com")
    person, email = await _person(v, "Grown Kid"), "grad-moved-kid@example.com"
    token, key, _ = await _invite(v, person, email)
    await _sync(v, _reading(person, 70))
    await _sync(v, _reading(person, 71))
    first, second = await _batches(v)
    async with appdb.SessionLocal() as db:
        await db.execute(
            update(VaultBatch)
            .where(VaultBatch.id == first.id)
            .values(graduation_wrap=second.graduation_wrap)
        )
        await db.commit()
    _assert_waiting(await _accept(client, mail, token, key, email))


async def test_a_link_made_without_the_private_key_opens_nothing_private(client, mail):
    """A device that holds no private key leaves private entries out of what it shows. The link it
    makes must neither open them nor hand the person over without them in silence."""
    v = await _vault(client, "grad-nokey-owner@example.com")
    person, email = await _person(v, "Grown Kid"), "grad-nokey-kid@example.com"
    path = f"/families/{v.fid}/members/{person}/graduation-invite"
    device = VaultKeyBundle(
        family_id=v.fid,
        key_epoch=1,
        dk_standard=bytearray(v.reg["dk_std"]),
        priv_vault_seed=bytearray(v.reg["pv_seed"]),
        no_private_key=True,
    )
    made = await client.post(path, headers=v.headers("POST", path, device), json={"email": email})
    assert made.status_code == 201, made.text
    token, key = made.json()["token"], made.json()["link_key"]
    await _private_note(v, person)
    await _sync(v, _reading(person))
    async with appdb.SessionLocal() as db:
        async with open_public_family_cipher(db, v.fid, member_id=uuid.UUID(person), private=True):
            pass
        await db.commit()
        invitation = await db.get(Invitation, uuid.UUID(made.json()["id"]))
        carried = open_graduation_bundle(
            key,
            invitation_id=invitation.id,
            expected_family_id=v.fid,
            wrapped=invitation.wrapped_graduation_bundle,
        )
    assert carried.dk_private is None and carried.priv_vault_private_seed is None
    assert {(b.slot, b.graduation_wrap is not None) for b in await _batches(v)} == {
        (1, True),
        (2, False),
    }

    finished = await _accept(client, mail, token, key, email)
    assert finished.status_code == 409, finished.text
    assert finished.json()["detail"]["code"] == "graduation_private_items"
    assert await _users(email) == 0


async def _private_note(v, person: str) -> str:
    note = await v.post(
        f"/families/{v.fid}/records",
        {
            "member_id": person,
            "record_type": "note",
            "title": "Kept private",
            "exclude_from_processing": True,
        },
    )
    return note["id"]


async def _swap_key(invitation_id: str, stored: bytes) -> None:
    async with appdb.SessionLocal() as db:
        await db.execute(
            update(Invitation)
            .where(Invitation.id == uuid.UUID(invitation_id))
            .values(graduation_key=stored)
        )
        await db.commit()


async def test_a_key_swapped_in_the_database_receives_nothing(client):
    """Someone who can write to the database must not be able to have new entries sealed to a key
    of their own. The entry itself is still stored."""
    v = await _vault(client, "grad-swap-owner@example.com")
    person = await _person(v, "Grown Kid")
    _, _, invitation_id = await _invite(v, person, "grad-swap-kid@example.com")
    async with appdb.SessionLocal() as db:
        family_key = await db.scalar(select(FamilyKey).where(FamilyKey.family_id == v.fid))
        ours = (await db.get(Invitation, uuid.UUID(invitation_id))).graduation_key
    other, _ = await mint_graduation_key(uuid.uuid4(), key_epoch=1)
    wrong_slot = other[:1216] + await compute_pub_vault_mac(
        v.fid, key_epoch=1, slot=1, pub_vault=other[:1216]
    )
    # Another family's key, its key under our MAC, a family key's MAC, the family's own key, none.
    for stored in (
        other,
        other[:1216] + ours[1216:],
        wrong_slot,
        family_key.pub_vault + family_key.pub_vault_sig[-32:],
        ours[:1216],
    ):
        await _swap_key(invitation_id, stored)
        await _sync(v, _reading(person))
    batches = await _batches(v)
    assert len(batches) == 5 and all(b.graduation_wrap is None for b in batches)


@pytest.mark.parametrize("ended", ["superseded", "cancelled", "expired", "incident"])
async def test_a_link_that_ended_gets_no_more_entries(client, ended):
    v = await _vault(client, f"grad-{ended}-owner@example.com")
    person, email = await _person(v, "Grown Kid"), f"grad-{ended}-kid@example.com"
    _, key, invitation_id = await _invite(v, person, email)
    async with appdb.SessionLocal() as db:
        old = await db.get(Invitation, uuid.UUID(invitation_id))
        old_seed = open_graduation_bundle(
            key,
            invitation_id=old.id,
            expected_family_id=v.fid,
            wrapped=old.wrapped_graduation_bundle,
        ).graduation_seed
    assert old_seed is not None
    if ended == "superseded":
        _, new_key, new_id = await _invite(v, person, email)
    elif ended == "cancelled":
        path = f"/units/{v.fid}/invitations/{invitation_id}"
        gone = await client.delete(path, headers=v.headers("DELETE", path))
        assert gone.status_code == 204, gone.text
    elif ended == "incident":
        # The operator's answer to a compromise: a seed copied then must open nothing new.
        now, hour = datetime.datetime.now(datetime.UTC), datetime.timedelta(hours=1)
        async with appdb.SessionLocal() as db:
            assert await flag_active_tno_window_for_rotation(
                db, since=now - hour, until=now + hour
            ) == [v.fid]
            await db.commit()
            gone = await db.get(Invitation, uuid.UUID(invitation_id))
            assert gone.status is InvitationStatus.revoked
            assert gone.wrapped_graduation_bundle is None
    else:
        async with appdb.SessionLocal() as db:
            await db.execute(
                update(Invitation).values(
                    expires_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)
                )
            )
            await db.commit()
    await _sync(v, _reading(person))
    [batch] = await _batches(v)
    if ended != "superseded":
        assert batch.graduation_wrap is None
        return
    async with appdb.SessionLocal() as db:
        old = await db.get(Invitation, uuid.UUID(invitation_id))
        assert old.status is InvitationStatus.revoked
        new = await db.get(Invitation, uuid.UUID(new_id))
        new_seed = open_graduation_bundle(
            new_key,
            invitation_id=new.id,
            expected_family_id=v.fid,
            wrapped=new.wrapped_graduation_bundle,
        ).graduation_seed
    assert _opens(v, batch, new_seed) and not _opens(v, batch, old_seed)


def _opens(v, batch: VaultBatch, seed: bytearray | None) -> bool:
    from cryptography.exceptions import InvalidTag

    from app.security.envelope import open_graduation_batch_dek
    from app.security.xwing import xwing_keygen_derand

    assert seed is not None and batch.graduation_wrap is not None
    try:
        open_graduation_batch_dek(
            graduation_wrap=batch.graduation_wrap,
            commit_tag=batch.commit_tag,
            keypair=xwing_keygen_derand(bytes(seed)),
            family_id=str(v.fid),
            batch_id=batch.id,
        )
    except InvalidTag:
        return False
    return True


async def _resend(v, invitation_id: str, bundle: VaultKeyBundle | None = None):
    path = f"/units/{v.fid}/invitations/{invitation_id}/resend"
    headers = v.headers("POST", path, bundle) if bundle else v.headers("POST", path)
    return await v.client.post(path, headers=headers)


async def test_a_resent_link_works_and_ends_the_one_before(client, mail):
    """The bundle is sealed again under a new key, so the resent link must carry that key, and
    entries sealed to the first link's own key must not be left where no link opens them."""
    v = await _vault(client, "grad-resent-owner@example.com")
    person, email = await _person(v, "Grown Kid"), "grad-resent-kid@example.com"
    first, first_key, invitation_id = await _invite(v, person, email)
    await _sync(v, _reading(person, 70))

    standard = VaultKeyBundle(family_id=v.fid, key_epoch=1, dk_standard=bytearray(v.reg["dk_std"]))
    refused = await _resend(v, invitation_id, standard)
    assert refused.status_code == 428, refused.text
    assert refused.json()["detail"]["code"] == "vault_pending_batches"

    resent = await _resend(v, invitation_id)
    assert resent.status_code == 200, resent.text
    token, key = resent.json()["token"], resent.json()["link_key"]
    assert token != first and key and key != first_key
    assert await _batches(v) == []
    gone = await client.post("/capabilities/open", json={"purpose": "invite", "token": first})
    assert gone.status_code == 404, gone.text
    await _sync(v, _reading(person, 71))

    finished = await _accept(client, mail, token, key, email)
    assert finished.status_code == 201, finished.text
    # The mail that told them to expect the link holds no link.
    assert not [m for m in mail.to(email) if token in m["text"] or first in m["text"]]


@pytest.mark.parametrize("made", ["create", "resend"])
async def test_no_link_is_made_for_a_person_with_private_items(client, made):
    v = await _vault(client, f"grad-private-{made}-owner@example.com")
    person, other = await _person(v, "Grown Kid"), await _person(v, "Sibling")
    email = f"grad-private-{made}-kid@example.com"
    await _private_note(v, other)  # someone else's private item is no reason to refuse
    invitation_id = (await _invite(v, person, email))[2]
    note = await _private_note(v, person)

    async def make():
        if made == "resend":
            return await _resend(v, invitation_id)
        path = f"/families/{v.fid}/members/{person}/graduation-invite"
        return await client.post(path, headers=v.headers("POST", path), json={"email": email})

    refused = await make()
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "graduation_private_items"
    assert "health records" in detail["message"] and "journal" not in detail["message"]
    async with appdb.SessionLocal() as db:
        kept = await db.get(Invitation, uuid.UUID(invitation_id))
        assert kept.status is InvitationStatus.pending  # the earlier link still stands

    path = f"/families/{v.fid}/records/{note}"
    public = await client.patch(
        path, headers=v.headers("PATCH", path), json={"exclude_from_processing": False}
    )
    assert public.status_code == 200, public.text
    assert (await make()).status_code in (200, 201)


async def test_a_private_item_with_nothing_written_in_it_also_refuses_the_link(client):
    v = await _vault(client, "grad-bare-private-owner@example.com")
    person = await _person(v, "Grown Kid")
    due = datetime.date.today() + datetime.timedelta(days=90)
    await v.post(
        f"/families/{v.fid}/pregnancies",
        {"member_id": person, "due_date": due.isoformat(), "exclude_from_processing": True},
    )
    path = f"/families/{v.fid}/members/{person}/graduation-invite"
    refused = await client.post(
        path, headers=v.headers("POST", path), json={"email": "grad-bare-private-kid@example.com"}
    )
    assert refused.status_code == 409, refused.text
    assert "(pregnancies)" in refused.json()["detail"]["message"]


async def test_a_journal_is_named_as_what_a_link_cannot_move(client):
    """Journal entries are always sealed under the private key, so no switch frees them."""
    v = await _vault(client, "grad-journal-owner@example.com")
    person = await _person(v, "Grown Kid")
    diary = f"/families/{v.fid}/journal-entries"
    kept = await client.put(
        diary,
        headers=v.headers("PUT", diary),
        json={"member_id": person, "entry_date": "2026-12-01", "mood": 4},
    )
    assert kept.status_code in (200, 201), kept.text
    path = f"/families/{v.fid}/members/{person}/graduation-invite"
    refused = await client.post(
        path, headers=v.headers("POST", path), json={"email": "grad-journal-kid@example.com"}
    )
    assert refused.status_code == 409, refused.text
    message = refused.json()["detail"]["message"]
    assert "journal entries, which are always private" in message
    assert "Turn off Keep private" not in message


async def test_every_kind_that_can_be_kept_private_has_a_name_for_the_inviter():
    switchable = {
        spec.model.__tablename__
        for spec in encrypted_models()
        if hasattr(spec.model, "exclude_from_processing")
    }
    assert switchable <= set(_PRIVATE_KIND_LABELS)


@pytest.mark.parametrize(
    ("tables", "advised"),
    [
        ({"medical_records"}, True),
        # A part of a named kind, such as a dose, follows it.
        ({"medical_records", "supplements", "a_part_of_one"}, True),
        # Nothing makes a document public again, so the next try would be refused too.
        ({"documents"}, False),
        ({"medical_records", "documents"}, False),
        # A medication's reminders follow it; an appointment private in its own right doesn't.
        ({"supplements", "calendar_events"}, True),
        ({"supplements", "calendar_events", "own_private_events"}, False),
        ({"pregnancy_logs"}, True),
        # Its private item isn't this person's, so "those items" would name nothing.
        ({"calendar_events"}, False),
        ({"medical_records", "journal_entries"}, False),
    ],
)
async def test_the_refusal_only_advises_a_switch_that_would_help(tables, advised):
    message = graduation_private_refusal(tables)["message"]
    assert ("Turn off Keep private" in message) is advised
    assert "a login in your family" in message
