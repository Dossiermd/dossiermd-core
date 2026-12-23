"""Sleep crypto ordering: execute only against the owner's migrated scratch database."""

import asyncio
import io
import json
import os
import uuid
import zipfile
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app import db
from app.api.sleep import delete_sleep
from app.deps import CurrentUser
from app.export import portable
from app.models.clinical_data_repair import ClinicalDataRepairState
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey
from app.models.integration import Integration
from app.models.sleep import SleepEntry
from app.models.user import User
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.rotation import rotate_family_dek
from app.services import oauth_health as oh
from app.services import sleep_semantics_repair as repair_module
from app.services.connector_activity import upsert_pulled_night
from app.services.erasure.cut import cut_family, cut_person
from app.services.erasure.sweep import sweep_family, sweep_person
from app.services.sleep import decrypt_sleep, update_sleep_entry
from app.services.sleep_semantics_repair import (
    REPAIR_PRINCIPAL,
    backfill_sleep_semantics,
    repair_sleep_semantics_batch,
)
from app.tasks import InlineDispatcher
from tests.archive_helpers import archive_manifest
from tests.lock_bounds import bounded_lock_sessions
from tests.quota_cases import family_owner
from tests.test_connector_activity import night
from tests.test_pg_compaction import _ctx, _unique_email
from tests.test_sleep_semantics_repair import seed_legacy

pytestmark = [
    pytest.mark.pg,
    pytest.mark.skipif(
        not os.environ.get("DM_TEST_DATABASE_URL"),
        reason="requires explicit DM_TEST_DATABASE_URL for a fresh scratch database",
    ),
]


async def test_sleep_repair_rereads_after_committed_patient_edit(pg_client):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-edit"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    ids = await seed_legacy(fid, mid, 1)
    async with db.SessionLocal() as edit, db.SessionLocal() as repair:
        assert await acquire_family_crypto_lock(edit, fid)
        e = await edit.get(SleepEntry, ids[0])
        await update_sleep_entry(
            edit,
            entry=e,
            patch={"duration_min": 420, "journal": "patient edit"},
            principal=REPAIR_PRINCIPAL,
        )
        b = await asyncio.wait_for(repair_sleep_semantics_batch(repair, fid, REPAIR_PRINCIPAL), 10)
        assert b.busy and b.processed == 0
        await edit.commit()
        await backfill_sleep_semantics(repair, fid, REPAIR_PRINCIPAL)
    async with db.SessionLocal() as s:
        async with open_family_cipher(s, fid, REPAIR_PRINCIPAL, reason="verify sleep race") as c:
            p = decrypt_sleep(c, await s.get(SleepEntry, ids[0]))
            assert (p["duration_min"], p["duration_basis"], p["journal"]) == (
                420,
                "reported",
                "patient edit",
            )
            assert p["legacy_duration_min"] == 480


async def test_sleep_cloud_sync_waits_for_crypto_before_locking_integration(pg_client, monkeypatch):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-cloud-lock"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    bundle = {"access_token": "synthetic", "expires_at": "2030-01-01T00:00:00Z"}
    async with db.SessionLocal() as seed:
        integration = Integration(
            family_id=fid, member_id=mid, provider="oura", credentials_ciphertext=b""
        )
        seed.add(integration)
        await seed.flush()
        await oh.store_bundle(seed, integration, bundle, REPAIR_PRINCIPAL)
        iid = integration.id
        await seed.commit()

    async def fresh(*args):
        return bundle

    async def fetch(*args, **kwargs):
        return oh.FetchResult([], [], nights=[night()])

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)

    async def sync():
        async with db.SessionLocal() as s:
            row = await s.get(Integration, iid)
            await oh.sync_oauth_integration(s, row, REPAIR_PRINCIPAL)
            await s.commit()

    async with db.SessionLocal() as holder:
        assert await acquire_family_crypto_lock(holder, fid)
        holder_pid = await holder.scalar(text("SELECT pg_backend_pid()"))
        task = asyncio.create_task(sync())
        try:
            async with db.SessionLocal() as observer:

                async def observe_advisory_wait():
                    # Any backend: the sync commits before its vendor I/O,
                    # so its post-pull transaction may run on another pooled connection.
                    while True:
                        waiting = await observer.scalar(
                            text("""
                            SELECT EXISTS (SELECT 1 FROM pg_locks
                              WHERE locktype='advisory' AND NOT granted
                              AND :holder = ANY(pg_blocking_pids(pid)))
                        """),
                            {"holder": holder_pid},
                        )
                        if waiting:
                            return
                        if task.done():
                            pytest.fail("the sync finished without waiting for family crypto")

                await asyncio.wait_for(observe_advisory_wait(), 10)
            # The family holder (e.g. rotation) must still be able to lock Integration.
            # Old ordering held this row while waiting for the family, forming a cycle.
            assert (
                await holder.scalar(
                    select(Integration.id).where(Integration.id == iid).with_for_update(nowait=True)
                )
                == iid
            )
            await holder.rollback()
            await asyncio.wait_for(task, 10)
        finally:
            await holder.rollback()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("path", ["refresh", "polar_registration", "retry_after_401", "complete"])
async def test_sync_vendor_io_never_holds_the_family_lock(pg_client, monkeypatch, path):
    """While each stand-in vendor call runs, another
    connection takes the family crypto lock at once, locks the Integration row without waiting,
    and a real sleep GET answers. A sync whose pre-pull write kept its transaction open would
    queue every sleep read behind the whole pull."""
    from unittest.mock import AsyncMock

    from app.api import integrations as api

    token, family, member = await _ctx(pg_client, _unique_email(f"sleep-sync-io-{path}"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    provider = "polar" if path == "polar_registration" else "oura"
    probed: list[str] = []

    async def probe(name: str) -> None:
        async with db.SessionLocal() as other:
            assert await other.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"),
                {"key": f"dm_family_crypto:{fid}"},
            ), f"family crypto lock held during {name}"
            await other.scalars(
                select(Integration.id)
                .where(Integration.family_id == fid)
                .with_for_update(nowait=True)
            )
            await other.rollback()
        listed = await asyncio.wait_for(
            pg_client.get(
                f"/families/{family}/sleep-entries", headers={"Authorization": f"Bearer {token}"}
            ),
            5,
        )
        assert listed.status_code == 200, listed.text
        probed.append(name)

    async def fresh(_client, _provider, bundle):
        await probe("ensure_fresh")
        if path == "refresh":
            return {**bundle, "access_token": "AT2", "refresh_token": "RT2"}
        return bundle

    async def refresh(_client, _provider, _refresh_token, _user_id=None):
        await probe("refresh_tokens")
        return {"access_token": "AT2", "refresh_token": "RT2", "x_user_id": 42}

    async def register(_client, _token, _member_id, *, expected_provider_user_id):
        await probe("register_polar_user")
        return "registered"

    async def fetch(_client, _provider, token_, _since, _until, *, scopes=None):
        await probe(f"fetch:{token_}")
        if path == "retry_after_401" and token_ == "AT":
            raise oh.OAuthUnauthorized("401")
        return oh.FetchResult([], [])

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "refresh_tokens", refresh)
    monkeypatch.setattr(oh, "register_polar_user", register)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    # A sync re-checks the target-family policy, which counts a connector only when the
    # server holds its credentials ("complete" below narrows this to oura).
    monkeypatch.setattr(oh, "is_enabled", lambda provider: True)
    if provider == "polar":
        # Polar is rollout-gated (offer_default=False); its flag must be on for the policy.
        from tests.hub_helpers import enable_flag

        await enable_flag("integration_polar")
    bundle = {"access_token": "AT", "refresh_token": "RT", "x_user_id": 42}
    if path == "complete":
        monkeypatch.setattr(oh, "is_enabled", lambda key: key == "oura")
        monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
        monkeypatch.setattr(oh, "exchange_code", AsyncMock(return_value=bundle))
        done = await asyncio.wait_for(
            pg_client.post(
                f"/families/{family}/integrations/oauth/oura/complete",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "code": "code",
                    "state": oh.sign_state("oura", fid, mid),
                    "member_id": member,
                },
            ),
            30,
        )
        assert done.status_code == 201, done.text
        assert probed == ["ensure_fresh", "fetch:AT"]
        return
    # A grant is only ever pulled for the login that connected it (integration_authority).
    actor = uuid.UUID(
        (await pg_client.get("/me", headers={"Authorization": f"Bearer {token}"})).json()["id"]
    )
    async with db.SessionLocal() as seed:
        integration = Integration(
            family_id=fid,
            member_id=mid,
            provider=provider,
            credentials_ciphertext=b"",
            connected_by_user_id=actor,
        )
        seed.add(integration)
        await seed.flush()
        await oh.store_bundle(seed, integration, bundle, REPAIR_PRINCIPAL)
        iid = integration.id
        await seed.commit()
    async with db.SessionLocal() as s:
        row = await s.get(Integration, iid)
        await asyncio.wait_for(oh.sync_oauth_integration(s, row, REPAIR_PRINCIPAL), 30)
        assert row.status == "active", row.last_error
        await s.commit()
    assert (
        probed
        == {
            "refresh": ["ensure_fresh", "fetch:AT2"],
            "polar_registration": ["ensure_fresh", "register_polar_user", "fetch:AT"],
            "retry_after_401": ["ensure_fresh", "fetch:AT", "refresh_tokens", "fetch:AT2"],
        }[path]
    )


@asynccontextmanager
async def _hold_repair(monkeypatch, fid):
    """Pause only after the real family lock, row locks and cipher are acquired."""
    entered, release = asyncio.Event(), asyncio.Event()
    original = repair_module.open_family_cipher
    holder_pid = None

    @asynccontextmanager
    async def boundary(session, *args, **kwargs):
        nonlocal holder_pid
        async with original(session, *args, **kwargs) as cipher:
            holder_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            entered.set()
            await asyncio.wait_for(release.wait(), 10)
            yield cipher

    monkeypatch.setattr(repair_module, "open_family_cipher", boundary)

    async def run():
        async with db.SessionLocal() as session:
            return await repair_sleep_semantics_batch(session, fid, REPAIR_PRINCIPAL)

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(entered.wait(), 10)
        yield task, holder_pid, release
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        monkeypatch.setattr(repair_module, "open_family_cipher", original)


async def _observe_wait(requester, holder, *, task=None, not_entered=None):
    assert requester is not None and holder is not None and requester != holder
    async with db.SessionLocal() as observer:
        observer_pid = await observer.scalar(text("SELECT pg_backend_pid()"))
        assert observer_pid not in (requester, holder)

        async def wait():
            while True:
                if task is not None:
                    assert not task.done(), "writer finished before the expected crypto wait"
                if not_entered is not None:
                    assert not not_entered.is_set(), "import opened its cipher before crypto lock"
                if await observer.scalar(
                    text("""SELECT EXISTS (SELECT 1 FROM pg_locks
                        WHERE pid=:requester AND locktype='advisory' AND NOT granted)
                        AND :holder = ANY(pg_blocking_pids(:requester))"""),
                    {"requester": requester, "holder": holder},
                ):
                    return

        await asyncio.wait_for(wait(), 10)


def _sleep_import_archive():
    """Literal pre-package serialization, imported through the real portable writer."""
    rows = json.loads((Path(__file__).parent / "fixtures/sleep_legacy_rows.json").read_text())
    source_family, source_member = str(uuid.uuid4()), str(uuid.uuid4())
    for row in rows:
        row["member_id"] = source_member
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(
            "manifest.json",
            json.dumps(archive_manifest(source_family)),
        )
        z.writestr(
            "data/members.json",
            json.dumps(
                [{"id": source_member, "display_name": "Synthetic sleeper", "is_self": True}]
            ),
        )
        z.writestr("data/sleep_entries.json", json.dumps(rows))
    return archive.getvalue(), rows


async def _assert_imported_sleep(fid, member_id, originals):
    async with db.SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(SleepEntry)
                .where(SleepEntry.family_id == fid, SleepEntry.member_id == member_id)
                .order_by(SleepEntry.night_of)
            )
        )
        assert len(rows) == len(originals) == 2
        async with open_family_cipher(
            session, fid, REPAIR_PRINCIPAL, reason="verify imported sleep schedule"
        ) as cipher:
            for row, original in zip(rows, originals, strict=True):
                payload = decrypt_sleep(cipher, row)
                assert row.night_of.isoformat() == original["night_of"]
                assert row.source.value == original["source"]
                assert row.source_app == original.get("source_app")
                assert payload["duration_min"] is None and payload["duration_basis"] == "unknown"
                assert payload["legacy_duration_min"] == original["duration_min"]
                for key in (
                    "sleep_start",
                    "sleep_end",
                    "latency_min",
                    "awakenings",
                    "quality",
                    "journal",
                ):
                    assert payload.get(key) == original.get(key)


@asynccontextmanager
async def _hold_rotation(fid):
    """Keep the actual rotation uncommitted, after it has replaced key and ciphertext."""
    entered, release = asyncio.Event(), asyncio.Event()
    holder_pid = None

    async def rotate():
        nonlocal holder_pid
        async with db.SessionLocal() as session:
            holder_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            await rotate_family_dek(session, fid, REPAIR_PRINCIPAL)
            entered.set()
            await asyncio.wait_for(release.wait(), 10)
            await session.commit()

    task = asyncio.create_task(rotate())
    try:
        await asyncio.wait_for(entered.wait(), 10)
        yield task, holder_pid, release
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("holder_kind", ["repair", "rotation"])
async def test_sleep_portable_import_waits_for_crypto_before_opening_cipher(
    pg_client, monkeypatch, holder_kind
):
    """Removing the IMPORTER's fence must fail, even if a later row write would block."""
    _, family, member = await _ctx(pg_client, _unique_email("sleep-import-" + holder_kind))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy(fid, mid, 1)
    archive, originals = _sleep_import_archive()
    ready, start, cipher_entered = asyncio.Event(), asyncio.Event(), asyncio.Event()
    requester = None
    boundary = portable.family_cipher_scope

    @asynccontextmanager
    async def witnessed_boundary(*args, **kwargs):
        cipher_entered.set()
        async with boundary(*args, **kwargs) as cipher:
            yield cipher

    monkeypatch.setattr(portable, "family_cipher_scope", witnessed_boundary)
    real_lock = portable.acquire_family_crypto_lock

    async def recording_lock(session, family_id, **kwargs):
        # The import releases its preparation-phase connection before it locks, so the
        # requesting backend is the one that ASKS for the lock (test robustness).
        nonlocal requester
        if family_id == fid and requester is None:
            requester = await session.scalar(text("SELECT pg_backend_pid()"))
            ready.set()
        return await real_lock(session, family_id, **kwargs)

    monkeypatch.setattr(portable, "acquire_family_crypto_lock", recording_lock)

    async def run_import():
        async with db.SessionLocal() as session:
            await asyncio.wait_for(start.wait(), 10)
            outcome = await portable.import_portable_archive(
                session,
                fid,
                archive,
                REPAIR_PRINCIPAL,
                dispatcher=InlineDispatcher(),
                actor_user_id=await family_owner(fid),
            )
            await session.commit()
            return outcome

    held = _hold_repair(monkeypatch, fid) if holder_kind == "repair" else _hold_rotation(fid)
    async with held as (holder_task, holder, release):
        task = asyncio.create_task(run_import())
        try:
            start.set()
            await asyncio.wait_for(ready.wait(), 10)
            await _observe_wait(requester, holder, task=task, not_entered=cipher_entered)
            assert not cipher_entered.is_set()
            release.set()
            await asyncio.wait_for(holder_task, 10)
            outcome = await asyncio.wait_for(task, 10)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert cipher_entered.is_set() and outcome.counts["sleep_entries"] == 2
    [imported_member] = outcome.created_member_ids
    # A fresh boundary must decrypt both existing and imported rows with the committed key.
    existing = await _payload(fid, rid)
    assert existing.get("legacy_duration_min", existing["duration_min"]) == 480
    await _assert_imported_sleep(fid, imported_member, originals)
    async with db.SessionLocal() as session:
        await backfill_sleep_semantics(session, fid, REPAIR_PRINCIPAL)
        await rotate_family_dek(session, fid, REPAIR_PRINCIPAL)
        await session.commit()
    await _assert_imported_sleep(fid, imported_member, originals)


@pytest.mark.parametrize("contender", ["repair", "rotation"])
async def test_sleep_portable_import_holds_crypto_fence_through_commit(pg_client, contender):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-import-first-" + contender))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    await seed_legacy(fid, mid, 1)
    archive, originals = _sleep_import_archive()
    async with db.SessionLocal() as importer, db.SessionLocal() as other:
        outcome = await portable.import_portable_archive(
            importer,
            fid,
            archive,
            REPAIR_PRINCIPAL,
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(fid),
        )
        # The import rolls back first (it prepares outside the write transaction), so the apply
        # runs on whichever pooled connection it then checks out: read the holder AFTER it.
        holder = await importer.scalar(text("SELECT pg_backend_pid()"))
        assert await other.scalar(text("SELECT pg_backend_pid()")) != holder
        await other.rollback()
        if contender == "repair":
            result = await asyncio.wait_for(
                repair_sleep_semantics_batch(other, fid, REPAIR_PRINCIPAL), 10
            )
            assert result.busy and result.processed == 0
        else:
            async with bounded_lock_sessions() as factory, factory() as bounded:
                with pytest.raises(RuntimeError, match="busy"):
                    await asyncio.wait_for(rotate_family_dek(bounded, fid, REPAIR_PRINCIPAL), 10)
                await bounded.rollback()
        await importer.commit()
        await backfill_sleep_semantics(other, fid, REPAIR_PRINCIPAL)
        await rotate_family_dek(other, fid, REPAIR_PRINCIPAL)
        await other.commit()
    [imported_member] = outcome.created_member_ids
    await _assert_imported_sleep(fid, imported_member, originals)


async def _payload(fid, rid):
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, fid, REPAIR_PRINCIPAL, reason="verify sleep schedule"
        ) as cipher:
            row = await session.get(SleepEntry, rid)
            return decrypt_sleep(cipher, row)


async def test_sleep_patch_waits_for_repair_then_preserves_legacy(monkeypatch, pg_client):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-repair-first"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy(fid, mid, 1)
    ready = asyncio.Event()
    requester = None

    async def edit():
        nonlocal requester
        async with db.SessionLocal() as session:
            requester = await session.scalar(text("SELECT pg_backend_pid()"))
            ready.set()
            row = await session.get(SleepEntry, rid)
            await update_sleep_entry(
                session,
                entry=row,
                patch={"duration_min": 420, "journal": "patient after repair"},
                principal=REPAIR_PRINCIPAL,
            )
            await session.commit()

    async with _hold_repair(monkeypatch, fid) as (repair, holder, release):
        task = asyncio.create_task(edit())
        try:
            await asyncio.wait_for(ready.wait(), 10)
            await _observe_wait(requester, holder)
            release.set()
            assert (await asyncio.wait_for(repair, 10)).processed == 1
            await asyncio.wait_for(task, 10)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    p = await _payload(fid, rid)
    assert (p["duration_min"], p["duration_basis"], p["legacy_duration_min"], p["journal"]) == (
        420,
        "reported",
        480,
        "patient after repair",
    )


async def test_two_sleep_workers_count_once_and_leave_measurement_checkpoint(
    monkeypatch, pg_client
):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-workers"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    ids = await seed_legacy(fid, mid, 3)
    async with db.SessionLocal() as session:
        session.add(
            ClinicalDataRepairState(
                family_id=fid,
                repair_key="measurement_rollup_v1",
                phase="chunks",
                cursor=uuid.uuid4(),
                registry_version=9,
                processed_count=17,
                ready_count=11,
                custom_count=4,
                unconvertible_count=2,
            )
        )
        await session.commit()
        before = (
            (
                await session.execute(
                    select(ClinicalDataRepairState.__table__).where(
                        ClinicalDataRepairState.family_id == fid
                    )
                )
            )
            .mappings()
            .one()
        )
        before = dict(before)
    async with _hold_repair(monkeypatch, fid) as (repair, _, release):
        async with db.SessionLocal() as loser:
            result = await asyncio.wait_for(
                repair_sleep_semantics_batch(loser, fid, REPAIR_PRINCIPAL), 10
            )
            assert result.busy and result.processed == 0
        release.set()
        assert (await asyncio.wait_for(repair, 10)).processed == 3
    async with db.SessionLocal() as session:
        result = await backfill_sleep_semantics(session, fid, REPAIR_PRINCIPAL)
        assert result["phase"] == "complete" and result["processed"] == 3
        after = (
            (
                await session.execute(
                    select(ClinicalDataRepairState.__table__).where(
                        ClinicalDataRepairState.family_id == fid,
                        ClinicalDataRepairState.repair_key == "measurement_rollup_v1",
                    )
                )
            )
            .mappings()
            .one()
        )
        assert dict(after) == before
        assert (
            list(
                await session.scalars(
                    select(SleepEntry.id).where(SleepEntry.family_id == fid).order_by(SleepEntry.id)
                )
            )
            == ids
        )


async def test_cloud_correction_waits_for_repair_and_keeps_patient_fields(monkeypatch, pg_client):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-cloud-correct"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    async with db.SessionLocal() as session:
        await upsert_pulled_night(
            session,
            family_id=fid,
            member_id=mid,
            provider="oura",
            night=night(),
            principal=REPAIR_PRINCIPAL,
        )
        row = await session.scalar(select(SleepEntry).where(SleepEntry.family_id == fid))
        rid = row.id
        await update_sleep_entry(
            session,
            entry=row,
            patch={"journal": "patient note", "latency_min": 20},
            principal=REPAIR_PRINCIPAL,
        )
        # Literal previous payload version; preserve the authentic connector fingerprint.
        async with open_family_cipher(
            session, fid, REPAIR_PRINCIPAL, reason="legacy connector fixture"
        ) as cipher:
            p = decrypt_sleep(cipher, row)
            del p["duration_basis"]
            row.payload_ciphertext = cipher.encrypt_str(
                json.dumps(p), context=row.aad_context("payload_ciphertext")
            )
        await session.commit()
    ready = asyncio.Event()
    requester = None

    async def correct():
        nonlocal requester
        async with db.SessionLocal() as session:
            requester = await session.scalar(text("SELECT pg_backend_pid()"))
            ready.set()
            assert (
                await upsert_pulled_night(
                    session,
                    family_id=fid,
                    member_id=mid,
                    provider="oura",
                    night=replace(night(), duration_min=170),
                    principal=REPAIR_PRINCIPAL,
                )
                == "updated"
            )
            await session.commit()

    async with _hold_repair(monkeypatch, fid) as (repair, holder, release):
        task = asyncio.create_task(correct())
        try:
            await asyncio.wait_for(ready.wait(), 10)
            await _observe_wait(requester, holder)
            release.set()
            await asyncio.wait_for(repair, 10)
            await asyncio.wait_for(task, 10)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    p = await _payload(fid, rid)
    assert (p["duration_min"], p["duration_basis"], p["journal"], p["latency_min"]) == (
        170,
        "device",
        "patient note",
        20,
    )


async def test_sleep_repair_and_actual_rotation_both_orders(monkeypatch, pg_client):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-rotation"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy(fid, mid, 1)
    async with _hold_repair(monkeypatch, fid) as (repair, _, release):
        async with bounded_lock_sessions() as factory, factory() as rotation:
            with pytest.raises(RuntimeError, match="busy"):
                await asyncio.wait_for(rotate_family_dek(rotation, fid, REPAIR_PRINCIPAL), 10)
            await rotation.rollback()
        release.set()
        await asyncio.wait_for(repair, 10)
    async with db.SessionLocal() as rotation:
        await rotate_family_dek(rotation, fid, REPAIR_PRINCIPAL)
        async with db.SessionLocal() as contender:
            assert (await repair_sleep_semantics_batch(contender, fid, REPAIR_PRINCIPAL)).busy
        await rotation.commit()
    async with db.SessionLocal() as session:
        assert (await backfill_sleep_semantics(session, fid, REPAIR_PRINCIPAL))[
            "phase"
        ] == "complete"
    p = await _payload(fid, rid)
    assert (p["duration_min"], p["duration_basis"], p["legacy_duration_min"]) == (
        None,
        "unknown",
        480,
    )


async def test_sleep_committed_batch_survives_crash_before_next_batch(pg_client, monkeypatch):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-crash"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    ids = await seed_legacy(fid, mid, 501)
    original = repair_module.repair_sleep_semantics_batch
    calls = 0

    async def fail_before_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated process exit between committed batches")
        return await original(*args, **kwargs)

    monkeypatch.setattr(repair_module, "repair_sleep_semantics_batch", fail_before_second)
    async with db.SessionLocal() as session:
        with pytest.raises(RuntimeError, match="simulated process exit"):
            await backfill_sleep_semantics(session, fid, REPAIR_PRINCIPAL)
    async with db.SessionLocal() as session:
        state = await session.scalar(
            select(ClinicalDataRepairState).where(ClinicalDataRepairState.family_id == fid)
        )
        assert state.cursor == ids[499] and state.processed_count == state.ready_count == 500
    assert (await _payload(fid, ids[499]))["duration_basis"] == "unknown"
    assert "duration_basis" not in await _payload(fid, ids[500])
    monkeypatch.setattr(repair_module, "repair_sleep_semantics_batch", original)
    async with db.SessionLocal() as session:
        result = await backfill_sleep_semantics(session, fid, REPAIR_PRINCIPAL)
        assert result["processed"] == 501 and result["phase"] == "complete"


async def test_sleep_backend_termination_rolls_back_data_and_checkpoint(pg_client, monkeypatch):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-backend-death"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy(fid, mid, 1)
    entered, release = asyncio.Event(), asyncio.Event()
    holder_pid = None
    async with db.SessionLocal() as session:
        commit = session.commit

        async def held_commit():
            nonlocal holder_pid
            # Called after the real data SAVEPOINT is released and all writes are flushed.
            holder_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            entered.set()
            await asyncio.wait_for(release.wait(), 10)
            await commit()

        monkeypatch.setattr(session, "commit", held_commit)
        task = asyncio.create_task(repair_sleep_semantics_batch(session, fid, REPAIR_PRINCIPAL))
        try:
            await asyncio.wait_for(entered.wait(), 10)
            async with db.SessionLocal() as killer:
                assert await killer.scalar(
                    text("SELECT pg_terminate_backend(:pid)"), {"pid": holder_pid}
                )
                await killer.commit()
            release.set()
            with pytest.raises(RuntimeError, match="sleep_semantics_repair_failed"):
                await asyncio.wait_for(task, 10)
        finally:
            release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert "duration_basis" not in await _payload(fid, rid)
    async with db.SessionLocal() as fresh:
        assert (
            await fresh.scalar(
                select(ClinicalDataRepairState).where(ClinicalDataRepairState.family_id == fid)
            )
            is None
        )
        await fresh.rollback()
        result = await asyncio.wait_for(backfill_sleep_semantics(fresh, fid, REPAIR_PRINCIPAL), 10)
        assert result["phase"] == "complete" and result["processed"] == 1


async def _remove_sleep(session, fid, mid, rid, operation):
    """Invoke production writers; the caller must never supply their crypto fence."""
    if operation == "delete":
        user = await session.scalar(
            select(User)
            .join(FamilyMember, FamilyMember.user_id == User.id)
            .where(FamilyMember.id == mid)
        )
        assert user is not None
        await delete_sleep(
            fid,
            rid,
            current=CurrentUser(user=user, principal=REPAIR_PRINCIPAL),
            session=session,
            redis=None,
        )
    elif operation == "person":
        await cut_person(
            session,
            fid,
            member_id=mid,
            stays="nothing",
            new_owner_user_id=None,
            via="api",
            actor_id="sleep-erasure-test",
        )
    elif operation == "family":
        await cut_family(session, fid, requested_by=None, via="api", actor_id="sleep-erasure-test")
    elif operation == "person_sweep":
        await sweep_person(session, fid, mid, stays="nothing")
    else:
        assert operation == "family_sweep"
        await sweep_family(session, fid)


@pytest.mark.parametrize(
    "operation", ["delete", "person", "family", "person_sweep", "family_sweep"]
)
async def test_sleep_repair_serializes_deletion_and_erasure(pg_client, monkeypatch, operation):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-erase-" + operation))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy(fid, mid, 1)
    ready = asyncio.Event()
    requester = None

    async def remove():
        nonlocal requester
        async with db.SessionLocal() as session:
            requester = await session.scalar(text("SELECT pg_backend_pid()"))
            ready.set()
            await _remove_sleep(session, fid, mid, rid, operation)
            await session.commit()

    async with _hold_repair(monkeypatch, fid) as (repair, holder, release):
        task = asyncio.create_task(remove())
        try:
            await asyncio.wait_for(ready.wait(), 10)
            await _observe_wait(requester, holder, task=task)
            release.set()
            await asyncio.wait_for(repair, 10)
            await asyncio.wait_for(task, 10)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    async with db.SessionLocal() as session:
        key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        wrapped = key.wrapped_dek if key else None
        await session.rollback()
        result = await repair_sleep_semantics_batch(session, fid, REPAIR_PRINCIPAL)
        assert result.missing and result.processed == 0
        key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        assert (key.wrapped_dek if key else None) == wrapped
        if operation in ("delete", "person_sweep", "family_sweep"):
            assert await session.get(SleepEntry, rid) is None
            if operation == "person_sweep":
                assert await session.get(FamilyMember, mid) is None and key is not None
            elif operation == "family_sweep":
                assert await session.get(Family, fid) is None and key is None
        elif operation == "person":
            assert (await session.get(FamilyMember, mid)).erasure_requested_at is not None
        else:
            assert key is None and (await session.get(Family, fid)).erasure_requested_at is not None


@pytest.mark.usefixtures("host_restore_runner")
async def test_sleep_restore_rediscovers_work_and_refuses_existing_or_erased_family(
    pg_client, monkeypatch, tmp_path
):
    from app.backup.archive import create_backup_archive, restore_backup_archive
    from app.config import get_settings
    from app.services.erasure.cut import cut_family
    from app.services.erasure.guard import ErasedFamilyError
    from app.services.erasure.sweep import sweep_family
    from app.services.sleep_semantics_repair import sleep_repair_families
    from tests.restore_helpers import replay_restored, restore_in_scope
    from tests.test_scaling_backup import _ctx as backup_ctx

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    # A test that switches the ledger store mid-run re-pairs the shared PG history.
    from tests.ledger_index_cases import reindex_shared_history

    await reindex_shared_history(db.SessionLocal)
    _, family, member, recovery = await backup_ctx(pg_client, _unique_email("sleep-restore"))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy(fid, mid, 1)
    async with db.SessionLocal() as session:
        session.add(
            ClinicalDataRepairState(
                family_id=fid,
                repair_key="sleep_semantics_v1",
                phase="complete",
                registry_version=1,
                processed_count=99,
            )
        )
        await session.commit()
        spool, _ = await create_backup_archive(session, fid, REPAIR_PRINCIPAL)
        blob = spool.read()
        spool.close()
        await session.commit()
        # The refusal for a family that is still present is the uniform restore_unavailable.
        with pytest.raises(ValueError, match="restore_unavailable"):
            await restore_in_scope(
                restore_backup_archive, session, blob, recovery, REPAIR_PRINCIPAL
            )
        await session.rollback()
        # Supported disaster-recovery shape: remove the original before fresh-family restore.
        await sweep_family(session, fid)
        await session.commit()
        restored = await restore_in_scope(
            restore_backup_archive, session, blob, recovery, REPAIR_PRINCIPAL
        )
        await session.commit()
        assert await replay_restored() == 1  # The restore/replay fence before any guarded read.
        assert restored == fid
        assert (
            await session.scalar(
                select(ClinicalDataRepairState).where(
                    ClinicalDataRepairState.family_id == fid,
                    ClinicalDataRepairState.repair_key == "sleep_semantics_v1",
                )
            )
            is None
        )
        assert fid in await sleep_repair_families(session)
        await session.rollback()
        result = await backfill_sleep_semantics(session, fid, REPAIR_PRINCIPAL)
        assert result["phase"] == "complete" and result["processed"] == 1
    assert (await _payload(fid, rid))["legacy_duration_min"] == 480
    async with db.SessionLocal() as session:
        await cut_family(session, fid, requested_by=None, via="api", actor_id="sleep-restore-test")
        await session.commit()
        await sweep_family(session, fid)
        await session.commit()
        with pytest.raises(ErasedFamilyError):
            await restore_in_scope(
                restore_backup_archive, session, blob, recovery, REPAIR_PRINCIPAL
            )
        await session.rollback()
        assert await session.get(Family, fid) is None
        assert await session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid)) is None
        await session.rollback()
        assert (await repair_sleep_semantics_batch(session, fid, REPAIR_PRINCIPAL)).missing


@pytest.mark.parametrize(
    "operation", ["delete", "person", "family", "person_sweep", "family_sweep"]
)
async def test_sleep_repair_waits_out_committed_delete_or_erasure(pg_client, operation):
    _, family, member = await _ctx(pg_client, _unique_email("sleep-erasure-first-" + operation))
    fid, mid = uuid.UUID(family), uuid.UUID(member)
    [rid] = await seed_legacy(fid, mid, 1)
    entered, release = asyncio.Event(), asyncio.Event()
    holder_pid = None

    async def remove():
        nonlocal holder_pid
        async with db.SessionLocal() as session:
            holder_pid = await session.scalar(text("SELECT pg_backend_pid()"))
            commit = session.commit

            async def held_commit():
                # DELETE commits in its route; hold that real commit rather than taking
                # its lock in the test. Cuts/sweeps use the identical gate below.
                await session.flush()
                entered.set()
                await asyncio.wait_for(release.wait(), 10)
                await commit()

            session.commit = held_commit
            await _remove_sleep(session, fid, mid, rid, operation)
            if operation != "delete":
                await session.commit()

    task = asyncio.create_task(remove())
    try:
        await asyncio.wait_for(entered.wait(), 10)
        async with db.SessionLocal() as repair:
            assert await repair.scalar(text("SELECT pg_backend_pid()")) != holder_pid
            await repair.rollback()
            result = await asyncio.wait_for(
                repair_sleep_semantics_batch(repair, fid, REPAIR_PRINCIPAL), 10
            )
            assert result.busy and result.processed == 0
            release.set()
            await asyncio.wait_for(task, 10)
            result = await asyncio.wait_for(
                repair_sleep_semantics_batch(repair, fid, REPAIR_PRINCIPAL), 10
            )
            assert result.missing and result.processed == 0
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(ClinicalDataRepairState).where(
                    ClinicalDataRepairState.family_id == fid,
                    ClinicalDataRepairState.repair_key == "sleep_semantics_v1",
                )
            )
            is None
        )
        key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        if operation in ("family", "family_sweep"):
            assert key is None
        else:
            assert key is not None
        if operation in ("delete", "person_sweep", "family_sweep"):
            assert await session.get(SleepEntry, rid) is None
        else:
            # Erasure cut may retain ciphertext pending the sweep; repair never revives it.
            row = await session.get(SleepEntry, rid)
            if row is not None:
                assert (await session.get(FamilyMember, mid)).erasure_requested_at is not None or (
                    await session.get(Family, fid)
                ).erasure_requested_at is not None
