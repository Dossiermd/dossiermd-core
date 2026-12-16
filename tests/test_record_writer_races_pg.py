"""Record-writer races on real PostgreSQL (minimal set).

Each case parks a holder at its real lock, proves the waiter is blocked on that holder's backend
(``pg_blocking_pids``), releases it and inspects committed state from a fresh observer. DEK
rotation and master re-wrap against the record PATCH are already covered by
``tests/test_family_crypto_transactions_pg.py`` (route case ``api-record-edit``, which names
``app.services.records.update_record``); catalogue repair against PATCH by
``tests/test_condition_catalog_repair_pg.py`` (``test_edit_waits_for_record_repair``,
``test_edit_first_repair_reloads_title_and_privacy``)."""

from __future__ import annotations

import asyncio
import datetime
import uuid

import pytest
from fastapi import HTTPException

from app.models.family import FamilyMember
from app.models.record import InheritancePattern, MedicalRecord
from app.models.share import SharedRecord, ShareStatus
from app.schemas import RecordUpdate
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services import records as record_service
from app.services import sharing
from tests.test_propagation import _auth, _year_share

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]


async def _seed(pg_client, name):
    prefix = f"{name}-{uuid.uuid4().hex[:8]}"
    a_token, a_unit, _b_token, _b_unit, record_id = await _year_share(pg_client, prefix=prefix)
    user_id = uuid.UUID((await pg_client.get("/me", headers=_auth(a_token))).json()["id"])
    return uuid.UUID(a_unit), uuid.UUID(record_id), user_id


async def _share(observer, record_id):
    from sqlalchemy import select

    return await observer.scalar(
        select(SharedRecord)
        .where(SharedRecord.source_record_id == record_id)
        .execution_options(populate_existing=True)
    )


async def _staged(pg_race, holder, waiter, a, b, entered, release):
    assert a.pid != b.pid
    await a.session.rollback()
    await b.session.rollback()
    holder_task = asyncio.create_task(holder())
    waiter_ready = asyncio.Event()

    async def join_holder():
        return await holder_task

    async def wait():
        waiter_ready.set()
        return await waiter()

    async def coordinate():
        await waiter_ready.wait()
        await pg_race.assert_blocked(b.pid, a.pid)
        release.set()

    try:
        await asyncio.wait_for(entered.wait(), 30)
        return await pg_race.run(join_holder, wait, coordinate)
    finally:
        release.set()
        if not holder_task.done():
            holder_task.cancel()
        await asyncio.gather(holder_task, return_exceptions=True)


async def test_revoke_first_leaves_nothing_for_the_refresh(pg_client, pg_race):
    family, record_id, user_id = await _seed(pg_client, "race-revoke-first")
    async with pg_race.observer() as observer:
        before = await _share(observer, record_id)
        share_id, payload = before.id, before.payload_ciphertext
    entered, release = asyncio.Event(), asyncio.Event()
    async with pg_race.participant("revoke") as a, pg_race.participant("refresh") as b:

        async def holder():
            shared = await a.session.get(SharedRecord, share_id)
            await sharing.revoke_share(a.session, shared, Principal.user(str(user_id)))
            await a.session.flush()  # holds the share row
            entered.set()
            await release.wait()
            await a.session.commit()

        async def waiter():
            from app.tasks import run_record_share_refresh

            families = await run_record_share_refresh(b.session, record_id, user_id)
            await b.session.commit()
            return families

        _, families, _ = await _staged(pg_race, holder, waiter, a, b, entered, release)
    assert families == frozenset()
    async with pg_race.observer() as observer:
        after = await _share(observer, record_id)
        assert after.status == ShareStatus.revoked and after.cek_wrapped_recipient is None
        assert after.payload_ciphertext == payload  # a revoked copy is never re-encrypted


async def test_revoke_waits_for_an_in_flight_refresh_and_still_wins(
    pg_client, pg_race, monkeypatch
):
    family, record_id, user_id = await _seed(pg_client, "race-refresh-first")
    async with pg_race.observer() as observer:
        share_id = (await _share(observer, record_id)).id
        record = await observer.get(MedicalRecord, record_id)
        # A changed disclosed (Tier-0) field gives the refresh real work to do.
        record.inheritance_pattern = InheritancePattern.x_linked
        await observer.commit()
    entered, release = asyncio.Event(), asyncio.Event()
    original_audit = sharing.record_audit
    async with pg_race.participant("refresh") as a, pg_race.participant("revoke") as b:

        async def hold_audit(session, **kwargs):
            result = await original_audit(session, **kwargs)
            if session is a.session:
                await session.flush()  # the re-encrypted payload is written, row locked
                entered.set()
                await release.wait()
            return result

        monkeypatch.setattr(sharing, "record_audit", hold_audit)

        async def holder():
            from app.tasks import run_record_share_refresh

            families = await run_record_share_refresh(a.session, record_id, user_id)
            await a.session.commit()
            return families

        async def waiter():
            shared = await b.session.get(SharedRecord, share_id)
            await sharing.revoke_share(b.session, shared, Principal.user(str(user_id)))
            await b.session.commit()

        families, _, _ = await _staged(pg_race, holder, waiter, a, b, entered, release)
    assert family in families
    async with pg_race.observer() as observer:
        after = await _share(observer, record_id)
        assert after.status == ShareStatus.revoked and after.cek_wrapped_recipient is None


async def test_private_patch_first_refresh_discloses_nothing(pg_client, pg_race, monkeypatch):
    family, record_id, user_id = await _seed(pg_client, "race-private")
    async with pg_race.observer() as observer:
        payload = (await _share(observer, record_id)).payload_ciphertext
    entered, release = asyncio.Event(), asyncio.Event()
    original_audit = record_service.record_audit
    calls: list[str] = []
    original_decrypt = sharing.FamilyCipher.decrypt

    def spy(self, *args, **kwargs):
        calls.append(self.family_id)
        return original_decrypt(self, *args, **kwargs)

    async with pg_race.participant("patch") as a, pg_race.participant("refresh") as b:

        async def hold_audit(session, **kwargs):
            result = await original_audit(session, **kwargs)
            if session is a.session:
                await session.flush()
                entered.set()
                await release.wait()
            return result

        monkeypatch.setattr(record_service, "record_audit", hold_audit)

        async def holder():
            await record_service.update_record(
                a.session,
                family_id=family,
                record_id=record_id,
                changes=RecordUpdate(exclude_from_processing=True),
                principal=Principal.user(str(user_id)),
            )
            await a.session.commit()

        async def waiter():
            from app.tasks import run_record_share_refresh

            monkeypatch.setattr(sharing.FamilyCipher, "decrypt", spy)
            families = await run_record_share_refresh(b.session, record_id, user_id)
            await b.session.commit()
            return families

        _, families, _ = await _staged(pg_race, holder, waiter, a, b, entered, release)
    assert families == frozenset()
    assert calls == []  # the now-private source was never unwrapped for the refresh
    async with pg_race.observer() as observer:
        after = await _share(observer, record_id)
        assert after.payload_ciphertext == payload
        assert after.cek_wrapped_recipient is None or after.status != ShareStatus.active


async def test_patch_waits_for_an_erasure_cut_and_then_refuses(pg_client, pg_race):
    family, record_id, user_id = await _seed(pg_client, "race-erasure")
    async with pg_race.observer() as observer:
        record = await observer.get(MedicalRecord, record_id)
        member_id, before = record.member_id, record.body_ciphertext
        version = record.content_version
    entered, release = asyncio.Event(), asyncio.Event()
    async with pg_race.participant("cut") as a, pg_race.participant("patch") as b:

        async def holder():
            # The person cut's own order: the family crypto lock, then the pending marker.
            await acquire_family_crypto_lock(a.session, family, blocking=True)
            member = await a.session.get(FamilyMember, member_id)
            member.erasure_requested_at = datetime.datetime.now(tz=datetime.UTC)
            await a.session.flush()
            entered.set()
            await release.wait()
            await a.session.commit()

        async def waiter():
            try:
                await record_service.update_record(
                    b.session,
                    family_id=family,
                    record_id=record_id,
                    changes=RecordUpdate(body="Must not land"),
                    principal=Principal.user(str(user_id)),
                )
            except HTTPException as error:
                await b.session.rollback()
                return error.status_code
            await b.session.commit()
            return 200

        _, status_code, _ = await _staged(pg_race, holder, waiter, a, b, entered, release)
    assert status_code == 404
    async with pg_race.observer() as observer:
        after = await observer.get(MedicalRecord, record_id)
        assert after.body_ciphertext == before and after.content_version == version
