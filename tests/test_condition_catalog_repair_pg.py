"""Condition-catalog record repair on real PostgreSQL: races, erasure and key rotation."""

import asyncio
import json
import uuid
from contextvars import ContextVar

import pytest
from sqlalchemy import delete, select, text

from app import db
from app.models.family import Family
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord
from app.security.principal import Principal
from app.services import condition_catalog_repair as repair
from tests.restore_helpers import replay_restored, restore_in_scope
from tests.test_condition_catalog_repair import (
    backfill,
    batch,
    catalog_erasure_clock,  # noqa: F401 — imported pytest fixture
    repair_audits,
    seed_legacy_records,
    spy_decrypt,
    state_for,
    status,
    stored_snapshot,
)
from tests.test_pg_compaction import _auth, _ctx, _unique_email


@pytest.fixture
def catalog_requests(pg_client, monkeypatch):
    from app.db import get_session
    from app.main import app

    owned = ContextVar("catalog-race-session", default=None)
    previous = app.dependency_overrides[get_session]

    async def override():
        session = owned.get()
        if session is None:
            async for value in previous():
                yield value
        else:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    monkeypatch.setitem(app.dependency_overrides, get_session, override)

    async def request(session, method, path, token, **kwargs):
        context = owned.set(session)
        try:
            response = await pg_client.request(method, path, headers=_auth(token), **kwargs)
            assert response.status_code == 200, response.text
            return response.json()
        finally:
            owned.reset(context)

    return request


async def _family(pg_client):
    token, family, member = await _ctx(pg_client, _unique_email("catalog-race"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy_records(fid, mid)
    return token, fid, mid, rid


def _hold_apply(monkeypatch, session, entered, release):
    original = repair.apply_catalog_record_repair

    async def apply(current, *args, **kwargs):
        result = await original(current, *args, **kwargs)
        if current is session and not entered.is_set():
            await current.flush()
            entered.set()
            await release.wait()
        return result

    monkeypatch.setattr(repair, "apply_catalog_record_repair", apply)


def _hold_lock(monkeypatch, module, session, entered, release):
    original = module.acquire_family_crypto_lock

    async def lock(current, *args, **kwargs):
        result = await original(current, *args, **kwargs)
        if current is session and result and not entered.is_set():
            entered.set()
            await release.wait()
        return result

    monkeypatch.setattr(module, "acquire_family_crypto_lock", lock)


async def _staged(pg_race, holder, waiter, a, b, entered, release):
    assert a.pid != b.pid
    # Both checkouts have completed before either task or the watchdog starts.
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


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("privacy", [False, True])
async def test_edit_waits_for_record_repair(
    pg_client, pg_race, catalog_requests, monkeypatch, privacy
):
    token, fid, _, rid = await _family(pg_client)
    entered, release = asyncio.Event(), asyncio.Event()
    async with pg_race.participant("repair") as a, pg_race.participant("patch") as b:
        _hold_apply(monkeypatch, a.session, entered, release)

        async def holder():
            return await repair.repair_condition_catalog_batch(
                a.session, fid, repair.REPAIR_PRINCIPAL
            )

        async def waiter():
            return await catalog_requests(
                b.session,
                "PATCH",
                f"/families/{fid}/records/{rid}",
                token,
                # A rename of a coded record needs a coding choice; this edit leaves
                # the title (and so the repaired code) alone.
                json={
                    "body": "Edited body",
                    "details": {"reaction": "Edited"},
                    "exclude_from_processing": privacy,
                },
            )

        await _staged(pg_race, holder, waiter, a, b, entered, release)
    async with pg_race.observer() as observer:
        row = await observer.get(MedicalRecord, rid)
        assert row.content_version == 9 and row.exclude_from_processing is privacy
        from app.security.boundary import open_family_cipher

        async with open_family_cipher(
            observer, fid, Principal.user(str(uuid.uuid4())), reason="verify"
        ) as cipher:
            from app.services.records import decrypt_concept, decrypt_details

            assert (
                cipher.decrypt_str(
                    row.title_ciphertext, context=row.aad_context("title_ciphertext")
                )
                == "Tree nut allergy"
            )
            assert (
                cipher.decrypt_str(row.body_ciphertext, context=row.aad_context("body_ciphertext"))
                == "Edited body"
            )
            assert decrypt_details(cipher, row) == {"reaction": "Edited"}
            assert decrypt_concept(cipher, row)[0] == "Z91.018"
        # A body/details edit is not catalogue-relevant; a privacy change is.
        assert (await state_for(observer, fid)).phase == ("pending" if privacy else "complete")
    assert len(await repair_audits(rid)) == 1
    before = await stored_snapshot(rid)
    calls = spy_decrypt(monkeypatch)
    await backfill(fid)
    if privacy:
        assert calls == []
    assert await stored_snapshot(rid) == before


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("privacy", [False, True])
async def test_edit_first_repair_reloads_title_and_privacy(
    pg_client, pg_race, catalog_requests, monkeypatch, privacy
):
    from app.services import records as routes  # The PATCH core audits here

    token, fid, _, rid = await _family(pg_client)
    entered, release = asyncio.Event(), asyncio.Event()
    original_audit = routes.record_audit
    async with pg_race.participant("patch") as a, pg_race.participant("repair") as b:
        # Deliberately retain a pre-edit identity-map instance in the repair session.
        cached = await b.session.get(MedicalRecord, rid)
        await b.session.commit()

        async def hold_audit(session, **kwargs):
            result = await original_audit(session, **kwargs)
            if session is a.session:
                await session.flush()
                entered.set()
                await release.wait()
            return result

        monkeypatch.setattr(routes, "record_audit", hold_audit)
        calls = spy_decrypt(monkeypatch)

        async def holder():
            return await catalog_requests(
                a.session,
                "PATCH",
                f"/families/{fid}/records/{rid}",
                token,
                # Renaming keeps the legacy code only by a deliberate choice.
                json={"exclude_from_processing": True}
                if privacy
                else {
                    "title": "Custom history",
                    "code_system": "icd10",
                    "code": "Z91.011",
                    "code_display": "Tree nut allergy",
                },
            )

        async def waiter():
            # Production background work skips an owned family; the explicit retry waits.
            busy = await batch(fid)
            assert busy.busy and busy.changed == busy.scanned == 0
            return await repair.repair_condition_catalog_batch(
                b.session, fid, repair.REPAIR_PRINCIPAL, blocking=True
            )

        _, result, _ = await _staged(pg_race, holder, waiter, a, b, entered, release)
        assert result.changed == 0
        assert (result.ambiguous, result.private_skipped) == ((0, 1) if privacy else (1, 0))
        if not privacy:
            assert cached.content_version == 8  # refreshed in place after the real PATCH
        else:
            assert calls == []
    assert await repair_audits(rid) == []


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.parametrize("rotation_first", [False, True])
async def test_rotation_and_record_repair_use_current_key(
    pg_client, pg_race, monkeypatch, rotation_first
):
    from app.security import rotation
    from app.security.boundary import open_family_cipher
    from app.security.recovery import prepare_recovery_wrap
    from app.services.records import decrypt_concept, decrypt_details

    _, fid, _, rid = await _family(pg_client)
    # Recovery KDF/provisioning occurs outside both the lock and the watchdog.
    with await prepare_recovery_wrap(fid, family_engine=pg_race.engine) as prepared:
        entered, release = asyncio.Event(), asyncio.Event()
        async with pg_race.participant("holder") as a, pg_race.participant("waiter") as b:
            rotator, worker = (a, b) if rotation_first else (b, a)
            # Keep stale ciphertext/key instances across commit in the waiting repair session.
            stale = await worker.session.get(MedicalRecord, rid)
            old_key = await worker.session.scalar(
                select(FamilyKey).where(FamilyKey.family_id == fid)
            )
            old_version = old_key.key_version
            await worker.session.commit()
            if rotation_first:
                original = rotation.record_audit

                async def hold_audit(session, **kwargs):
                    result = await original(session, **kwargs)
                    if session is rotator.session:
                        entered.set()
                        await release.wait()
                    return result

                monkeypatch.setattr(rotation, "record_audit", hold_audit)
            else:
                _hold_apply(monkeypatch, worker.session, entered, release)

            async def rotate():
                phrase = await rotation.rotate_family_dek(
                    rotator.session, fid, repair.REPAIR_PRINCIPAL, prepared=prepared
                )
                await rotator.session.commit()
                return bool(phrase)

            async def fix():
                if rotation_first:
                    busy = await batch(fid)
                    assert busy.busy and busy.changed == 0
                return await repair.repair_condition_catalog_batch(
                    worker.session, fid, repair.REPAIR_PRINCIPAL, blocking=True
                )

            await _staged(
                pg_race,
                rotate if rotation_first else fix,
                fix if rotation_first else rotate,
                a,
                b,
                entered,
                release,
            )
            assert stale.id == rid  # retain identity-map references through the interleaving
        async with pg_race.observer() as observer:
            key = await observer.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
            assert key.key_version == old_version + 1
            row = await observer.get(MedicalRecord, rid)
            async with open_family_cipher(
                observer, fid, Principal.user(str(uuid.uuid4())), reason="verify"
            ) as cipher:
                assert (
                    cipher.decrypt_str(
                        row.title_ciphertext, context=row.aad_context("title_ciphertext")
                    )
                    == "Tree nut allergy"
                )
                assert (
                    cipher.decrypt_str(
                        row.body_ciphertext, context=row.aad_context("body_ciphertext")
                    )
                    == "Fictional body"
                )
                assert decrypt_details(cipher, row) == {"reaction": "Fictional"}
                assert decrypt_concept(cipher, row)[0] == "Z91.018"
            assert row.content_version == 8
        assert len(await repair_audits(rid)) == 1


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.usefixtures("host_restore_runner")
@pytest.mark.parametrize("restore_first", [False, True])
async def test_restore_and_record_repair_share_absent_family_lock(
    pg_client, pg_race, monkeypatch, restore_first
):
    from app.backup import archive
    from app.backup.validation import normalize_backup
    from app.security.recovery import prepare_recovery_unwrap
    from tests.test_scaling_backup import _ctx as backup_ctx

    _, family, member, phrase = await backup_ctx(pg_client, _unique_email("catalog-restore-race"))
    fid = uuid.UUID(family)
    [rid] = await seed_legacy_records(fid, uuid.UUID(member))
    async with db.SessionLocal() as session:
        spool, _ = await archive.create_backup_archive(session, fid, repair.REPAIR_PRINCIPAL)
        import zipfile

        with zipfile.ZipFile(spool) as container:
            manifest = json.loads(container.read("manifest.json"))
            # Admission takes document blob members, not the manifest envelope.
            names = frozenset(container.namelist()) - {"manifest.json"}
        spool.close()
        await session.commit()
    # A fresh destination in this disposable database; this is setup, not user erasure.
    async with db.SessionLocal() as session:
        await session.execute(delete(Family).where(Family.id == fid))
        await session.execute(delete(FamilyKey).where(FamilyKey.family_id == fid))
        await session.commit()
    backup = normalize_backup(manifest, member_names=names)
    with await prepare_recovery_unwrap(
        fid, phrase, backup.recovery_salt, backup.recovery_wrapped_dek, family_engine=pg_race.engine
    ) as prepared:
        entered, release = asyncio.Event(), asyncio.Event()
        async with pg_race.participant("holder") as a, pg_race.participant("waiter") as b:
            restorer, worker = (a, b) if restore_first else (b, a)
            _hold_lock(
                monkeypatch, archive if restore_first else repair, a.session, entered, release
            )

            async def restore():
                result = await restore_in_scope(
                    archive.apply_validated_backup,
                    restorer.session,
                    backup,
                    {},
                    prepared,
                    repair.REPAIR_PRINCIPAL,
                )
                await restorer.session.commit()
                return result

            async def fix():
                return await repair.repair_condition_catalog_batch(
                    worker.session, fid, repair.REPAIR_PRINCIPAL, blocking=True
                )

            await _staged(
                pg_race,
                restore if restore_first else fix,
                fix if restore_first else restore,
                a,
                b,
                entered,
                release,
            )
    async with pg_race.observer() as observer:
        row = await observer.get(MedicalRecord, rid)
        assert row.content_version == 8
        state = await state_for(observer, fid)
        assert state.phase == ("complete" if restore_first else "pending")
        assert (
            await observer.scalar(select(FamilyKey).where(FamilyKey.family_id == fid)) is not None
        )
    # The committed restore left its replay marker: complete it through the real coordinator
    # before a guarded reader reads again.
    await replay_restored()
    assert len(await repair_audits(rid)) == 1


@pytest.mark.pg
@pytest.mark.pg_race
async def test_two_workers_have_one_committed_batch(pg_client, pg_race, monkeypatch):
    _, fid, mid, rid = await _family(pg_client)
    [second] = await seed_legacy_records(fid, mid, first_id=2000)
    entered, release = asyncio.Event(), asyncio.Event()
    async with pg_race.participant("holder") as a, pg_race.participant("contender") as b:
        await a.session.rollback()
        await b.session.rollback()
        _hold_apply(monkeypatch, a.session, entered, release)
        holder = asyncio.create_task(
            repair.repair_condition_catalog_batch(
                a.session, fid, repair.REPAIR_PRINCIPAL, batch_size=1
            )
        )
        try:
            await asyncio.wait_for(entered.wait(), 30)
            busy = await repair.repair_condition_catalog_batch(
                b.session, fid, repair.REPAIR_PRINCIPAL
            )
            assert busy.busy and busy.scanned == busy.changed == 0
            release.set()  # This is a try-lock ownership proof, not a blocking-edge claim.
            assert (await holder).changed == 1
            assert (
                await repair.repair_condition_catalog_batch(b.session, fid, repair.REPAIR_PRINCIPAL)
            ).changed == 1
        finally:
            release.set()
            if not holder.done():
                holder.cancel()
            await asyncio.gather(holder, return_exceptions=True)
    async with pg_race.observer() as observer:
        assert (await state_for(observer, fid)).processed_count == 2
        for identity in (rid, second):
            assert (await observer.get(MedicalRecord, identity)).content_version == 8
    assert len(await repair_audits(rid)) == len(await repair_audits(second)) == 1


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.usefixtures("catalog_erasure_clock")
@pytest.mark.parametrize("erasure_first", [False, True])
@pytest.mark.parametrize("scope", ["person", "hereditary", "family"])
async def test_person_and_family_erasure_never_resurrect(
    pg_client, pg_race, monkeypatch, erasure_first, scope
):
    from app.services.erasure import cut, sweep
    from tests.test_records_tree import _add_member

    token, fid, _, survivor = await _family(pg_client)
    subject = uuid.UUID(await _add_member(pg_client, token, str(fid), "Synthetic subject"))
    [ambiguous] = await seed_legacy_records(fid, subject, display=None, first_id=3000)
    [private] = await seed_legacy_records(fid, subject, private=True, first_id=4000)
    actor = (await pg_client.get("/me", headers=_auth(token))).json()["id"]
    async with db.SessionLocal() as session, session.begin():
        (await session.get(MedicalRecord, ambiguous)).is_hereditary = True
    assert (await backfill(fid)).unresolved == 2
    stays = "placeholder_hereditary" if scope == "hereditary" else "nothing"
    async with db.SessionLocal() as session, session.begin():
        if scope == "family":
            await cut.cut_family(
                session, fid, requested_by=uuid.UUID(actor), actor_id=actor, via="owner"
            )
        else:
            await cut.cut_person(
                session,
                fid,
                member_id=subject,
                stays=stays,
                new_owner_user_id=None,
                via="owner",
                actor_id=actor,
                detach=False,
            )
    if scope != "family":
        pending = await status(fid)
        assert (pending.phase, pending.scanned, pending.unresolved) == ("pending", 0, 0)
        # A completed eligible pass between cut and sweep must also be invalidated.
        interim = await backfill(fid)
        assert interim.counts_complete and interim.scanned == 1 and interim.unresolved == 0
    entered, release = asyncio.Event(), asyncio.Event()
    calls = spy_decrypt(monkeypatch)
    async with pg_race.participant("holder") as a, pg_race.participant("waiter") as b:
        eraser, worker = (a, b) if erasure_first else (b, a)
        _hold_lock(monkeypatch, sweep if erasure_first else repair, a.session, entered, release)

        async def erase():
            if scope == "family":
                await sweep.sweep_family(eraser.session, fid)
            else:
                await sweep.sweep_person(eraser.session, fid, subject, stays=stays)
            await eraser.session.commit()

        async def fix():
            return await repair.repair_condition_catalog_batch(
                worker.session, fid, repair.REPAIR_PRINCIPAL, blocking=True
            )

        await _staged(
            pg_race,
            erase if erasure_first else fix,
            fix if erasure_first else erase,
            a,
            b,
            entered,
            release,
        )
    assert await repair_audits(private) == await repair_audits(ambiguous) == []
    async with pg_race.observer() as observer:
        assert await observer.get(MedicalRecord, private) is None
        if scope == "family":
            assert await observer.get(Family, fid) is None
            assert (
                await observer.scalar(select(FamilyKey).where(FamilyKey.family_id == fid)) is None
            )
            assert await state_for(observer, fid) is None
            assert calls == []
        else:
            assert await observer.get(MedicalRecord, survivor) is not None
            assert (await observer.get(MedicalRecord, ambiguous) is not None) == (
                scope == "hereditary"
            )
    final = await backfill(fid)
    if scope == "family":
        assert final.unavailable and not final.counts_complete
        async with pg_race.observer() as observer:
            assert await state_for(observer, fid) is None
    else:
        assert (final.scanned, final.ambiguous, final.private_skipped, final.counts_complete) == (
            2 if scope == "hereditary" else 1,
            1 if scope == "hereditary" else 0,
            0,
            True,
        )


@pytest.mark.pg
@pytest.mark.pg_race
async def test_catalog_race_watchdog_releases_abandoned_waiter(pg_client, pg_race, monkeypatch):
    _, fid, _, rid = await _family(pg_client)
    entered, release = asyncio.Event(), asyncio.Event()
    edge = asyncio.Event()
    async with pg_race.participant("holder") as a, pg_race.participant("waiter") as b:
        await a.session.rollback()
        await b.session.rollback()
        _hold_apply(monkeypatch, a.session, entered, release)
        holder = asyncio.create_task(
            repair.repair_condition_catalog_batch(a.session, fid, repair.REPAIR_PRINCIPAL)
        )
        try:
            await asyncio.wait_for(entered.wait(), 30)

            async def join_holder():
                return await holder

            async def waiter():
                return await repair.repair_condition_catalog_batch(
                    b.session, fid, repair.REPAIR_PRINCIPAL, blocking=True
                )

            async def abandon():
                await pg_race.assert_blocked(b.pid, a.pid)
                edge.set()
                # Deliberately never release: the real watchdog must cancel both tasks.
                await asyncio.Event().wait()

            with pytest.raises(TimeoutError):
                await pg_race.run(join_holder, waiter, abandon)
            assert edge.is_set() and holder.done()
        finally:
            release.set()
            if not holder.done():
                holder.cancel()
            await asyncio.gather(holder, return_exceptions=True)
            await a.session.rollback()
            await b.session.rollback()
        async with pg_race.observer() as observer:
            for pid in (a.pid, b.pid):
                assert (
                    await observer.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}) == []
                )
                assert (
                    await observer.scalar(
                        text(
                            "SELECT count(*) FROM pg_locks WHERE pid=:pid AND locktype='advisory'"
                        ),
                        {"pid": pid},
                    )
                    == 0
                )
            assert (await observer.get(MedicalRecord, rid)).content_version == 7
    assert (await batch(fid)).changed == 1
    assert len(await repair_audits(rid)) == 1
