"""One condition, once, per person: the create/update refusal and the one-hub-per-condition list.

New-user feedback: the same condition (type 1 diabetes) could be added to one person
three times, and then three condition hubs for it were listed.
"""

from __future__ import annotations

import datetime
import uuid

import pytest

import app.db as db
from app.models.record import MedicalRecord, RecordType
from app.security.principal import Principal
from app.services.condition_identity import condition_key, normalise_condition_name, same_condition
from app.services.records import create_record
from tests.hub_helpers import add_condition, auth, ctx

T1D = "Type 1 diabetes"


def _body(member: uuid.UUID, title: str = T1D, code: str | None = None, **extra) -> dict:
    body: dict = {"member_id": str(member), "record_type": "condition", "title": title} | extra
    if code:
        body |= {"code_system": "icd10", "code": code}
    return body


async def _post(client, token, fid, body, key: str | None = None):
    headers = auth(token) | ({"Idempotency-Key": key} if key else {})
    return await client.post(f"/families/{fid}/records", json=body, headers=headers)


async def _force_duplicate(
    fid, member, title: str, code: str | None = None, ended_on: datetime.date | None = None
) -> uuid.UUID:
    """A pre-fix duplicate: written through the service WITHOUT the refusal."""
    async with db.SessionLocal() as session:
        row = await create_record(
            session,
            family_id=fid,
            member_id=member,
            record_type=RecordType.condition,
            title=title,
            code_system="icd10" if code else None,
            code=code,
            ended_on=ended_on,
            principal=Principal.worker("test"),
        )
        await session.commit()
        return row.id


async def _age(record_id: uuid.UUID, *, days: int) -> None:
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, record_id)
        row.created_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=days)
        await session.commit()


def test_canonically_equivalent_names_are_one_name():
    assert normalise_condition_name("Cafe\u0301") == normalise_condition_name("Caf\u00e9")


def test_identity_normalises_name_and_prefers_code():
    assert normalise_condition_name("  Type  1   DIABETES ") == "type 1 diabetes"
    a = condition_key("Type 1 diabetes", "icd10", "E10")
    assert same_condition(a, condition_key("Diabetes, type 1", "icd10", "e10"))  # same code
    assert not same_condition(a, condition_key("Type 1 diabetes", "icd10", "E11"))  # code wins
    assert same_condition(a, condition_key(" type 1  DIABETES", None, None))  # uncoded: by name
    assert not same_condition(condition_key("", None, None), condition_key("", None, None))


@pytest.mark.asyncio
async def test_second_active_copy_is_refused_with_the_existing_id(client):
    token, fid, me = await ctx(client, "dup-refuse@example.com")
    first = await _post(client, token, fid, _body(me, code="E10"))
    assert first.status_code == 201
    again = await _post(client, token, fid, _body(me, "type 1  DIABETES", code="E10"))
    assert again.status_code == 409, again.text
    detail = again.json()["detail"]
    assert detail["code"] == "condition_exists"
    assert detail["record_id"] == first.json()["id"]
    # Free text matches on its name too, and a coded copy matches an uncoded one by name.
    assert (await _post(client, token, fid, _body(me))).status_code == 409
    listed = await client.get(f"/families/{fid}/records?member_id={me}", headers=auth(token))
    assert len(listed.json()) == 1


@pytest.mark.asyncio
async def test_idempotent_replay_still_answers_the_original(client):
    token, fid, me = await ctx(client, "dup-replay@example.com")
    first = await _post(client, token, fid, _body(me), key="cond-create-1")
    assert first.status_code == 201
    replay = await _post(client, token, fid, _body(me), key="cond-create-1")
    assert replay.status_code == 201 and replay.json()["id"] == first.json()["id"]
    # A NEW key for the same condition is a real second attempt: refused.
    assert (await _post(client, token, fid, _body(me), key="cond-create-2")).status_code == 409


@pytest.mark.asyncio
async def test_other_person_and_resolved_episode_are_allowed(client):
    token, fid, me = await ctx(client, "dup-allowed@example.com")
    other = await client.post(
        f"/families/{fid}/members", json={"display_name": "Sam"}, headers=auth(token)
    )
    assert other.status_code == 201, other.text
    assert (await _post(client, token, fid, _body(me))).status_code == 201
    assert (
        await _post(client, token, fid, _body(uuid.UUID(other.json()["id"])))
    ).status_code == 201
    # A recurrence after a resolved episode is legitimate, and a resolved copy is never "active".
    token2, fid2, me2 = await ctx(client, "dup-ended@example.com")
    assert (await _post(client, token2, fid2, _body(me2, ended_on="2020-01-01"))).status_code == 201
    assert (await _post(client, token2, fid2, _body(me2))).status_code == 201
    assert (await _post(client, token2, fid2, _body(me2, ended_on="2021-01-01"))).status_code == 201


@pytest.mark.asyncio
async def test_rename_or_reopen_into_a_duplicate_is_refused(client):
    token, fid, me = await ctx(client, "dup-update@example.com")
    first = await add_condition(client, token, fid, me, T1D)
    other = await add_condition(client, token, fid, me, "Asthma")
    rename = await client.patch(
        f"/families/{fid}/records/{other}", json={"title": " type 1 diabetes"}, headers=auth(token)
    )
    assert rename.status_code == 409
    assert rename.json()["detail"]["record_id"] == str(first)
    # Reopening a resolved copy while an active one exists is the same duplicate.
    resolved = await add_condition(client, token, fid, me, T1D, ended_on="2019-05-05")
    reopen = await client.patch(
        f"/families/{fid}/records/{resolved}", json={"ended_on": None}, headers=auth(token)
    )
    assert reopen.status_code == 409
    # Editing something else on a record is not blocked.
    ok = await client.patch(
        f"/families/{fid}/records/{first}", json={"body": "since 2012"}, headers=auth(token)
    )
    assert ok.status_code == 200


@pytest.mark.asyncio
async def test_existing_duplicates_stay_editable_and_collapse_to_one_hub(client):
    token, fid, me = await ctx(client, "dup-hubs@example.com")
    oldest = await add_condition(client, token, fid, me, T1D, "E10")
    copy1 = await _force_duplicate(fid, me, T1D, "E10")
    copy2 = await _force_duplicate(fid, me, "type 1 diabetes")
    await _age(oldest, days=3)  # SQLite stamps whole seconds: make "oldest" unambiguous
    await _age(copy1, days=2)
    hubs = (await client.get(f"/families/{fid}/members/{me}/hubs", headers=auth(token))).json()
    assert [h["record_id"] for h in hubs] == [str(oldest)]
    # Nothing was deleted or merged: all three records remain, and a copy's hub is still open.
    listed = await client.get(f"/families/{fid}/records?member_id={me}", headers=auth(token))
    assert {r["id"] for r in listed.json()} == {str(oldest), str(copy1), str(copy2)}
    assert (
        await client.get(f"/families/{fid}/hubs/r:{copy1}:0", headers=auth(token))
    ).status_code == 200
    first_edit = await client.patch(
        f"/families/{fid}/records/{copy1}", json={"body": "note"}, headers=auth(token)
    )
    assert first_edit.status_code == 200, first_edit.text
    # The web editor resends every field; an unchanged title/state is not a new duplicate.
    edit = await client.patch(
        f"/families/{fid}/records/{copy1}",
        json={"title": T1D, "ended_on": None, "record_type": "condition", "body": "note"},
        headers=auth(token),
    )
    assert edit.status_code == 200, edit.text


@pytest.mark.asyncio
async def test_resolved_copy_does_not_hide_the_active_hub(client):
    token, fid, me = await ctx(client, "dup-hub-ended@example.com")
    await add_condition(client, token, fid, me, T1D, ended_on="2018-01-01")
    active = await add_condition(client, token, fid, me, T1D)
    hubs = (await client.get(f"/families/{fid}/members/{me}/hubs", headers=auth(token))).json()
    assert [h["record_id"] for h in hubs] == [str(active)]


@pytest.mark.asyncio
async def test_an_end_date_in_the_future_still_counts_as_active(client):
    token, fid, me = await ctx(client, "dup-future@example.com")
    future = (datetime.datetime.now(datetime.UTC).date() + datetime.timedelta(days=30)).isoformat()
    assert (await _post(client, token, fid, _body(me, ended_on=future))).status_code == 201
    again = await _post(client, token, fid, _body(me))
    assert again.status_code == 409, again.text
    # ...and a past end date does not.
    assert (
        await _post(client, token, fid, _body(me, "Asthma", ended_on="2020-01-01"))
    ).status_code == 201
    assert (await _post(client, token, fid, _body(me, "Asthma"))).status_code == 201


async def _hubs(client, token, fid, me):
    return (await client.get(f"/families/{fid}/members/{me}/hubs", headers=auth(token))).json()


@pytest.mark.asyncio
async def test_hiding_the_oldest_copys_hub_keeps_the_other_copys_saved_hub(client):
    from tests.hub_helpers import enable_flag

    token, fid, me = await ctx(client, "dup-hide-oldest@example.com")
    await enable_flag("hub_builder")
    oldest = await add_condition(client, token, fid, me, T1D, "E10")
    newer = await _force_duplicate(fid, me, T1D, "E10")
    await _age(oldest, days=3)
    hide = await client.post(f"/families/{fid}/hubs/r:{oldest}:0/hide", headers=auth(token))
    assert hide.status_code == 200, hide.text
    saved = await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={"mode": "template", "template_key": "diabetes", "record_id": str(newer)},
        headers=auth(token),
    )
    assert saved.status_code == 201, saved.text
    shown = [h for h in await _hubs(client, token, fid, me) if not h["hidden"]]
    assert [h["id"] for h in shown] == [saved.json()["id"]]  # nothing resurrected, nothing lost


@pytest.mark.asyncio
async def test_a_saved_hub_on_a_newer_copy_is_listed_without_a_second_virtual_hub(client):
    from tests.hub_helpers import enable_flag

    token, fid, me = await ctx(client, "dup-saved-newer@example.com")
    await enable_flag("hub_builder")
    oldest = await add_condition(client, token, fid, me, T1D, "E10")
    newer = await _force_duplicate(fid, me, T1D, "E10")
    await _age(oldest, days=3)
    saved = await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={"mode": "template", "template_key": "diabetes", "record_id": str(newer)},
        headers=auth(token),
    )
    assert saved.status_code == 201, saved.text
    hubs = await _hubs(client, token, fid, me)
    assert [h["id"] for h in hubs] == [saved.json()["id"]]
    assert (
        await client.get(f"/families/{fid}/hubs/r:{oldest}:0", headers=auth(token))
    ).status_code == 200


@pytest.mark.asyncio
async def test_the_copy_that_matches_a_template_carries_the_hub(client):
    token, fid, me = await ctx(client, "dup-template-copy@example.com")
    oldest = await add_condition(client, token, fid, me, "Dm2")  # matches no template
    coded = await _force_duplicate(fid, me, "Dm2", "E11")  # same name, coded: diabetes
    await _age(oldest, days=3)
    hubs = await _hubs(client, token, fid, me)
    assert [h["record_id"] for h in hubs] == [str(coded)]


@pytest.mark.asyncio
async def test_the_viewer_archive_follows_the_same_hub_list(client):
    from app.services.hubs.archive import build_hub_data
    from tests.device_transport import open_family_cipher
    from tests.hub_helpers import enable_flag

    token, fid, me = await ctx(client, "dup-archive@example.com")
    await enable_flag("hub_builder")
    oldest = await add_condition(client, token, fid, me, T1D, "E10")
    newer = await _force_duplicate(fid, me, T1D, "E10")
    await _age(oldest, days=3)
    saved = await client.post(
        f"/families/{fid}/members/{me}/hubs",
        json={"mode": "template", "template_key": "diabetes", "record_id": str(newer)},
        headers=auth(token),
    )
    assert saved.status_code == 201, saved.text
    async with db.SessionLocal() as session:
        principal = Principal.worker("test")
        async with open_family_cipher(session, fid, principal, reason="test") as cipher:
            rows = await build_hub_data(session, cipher, fid, [me], principal)
    assert {r["hub"]["id"] for r in rows} == {saved.json()["id"]}
