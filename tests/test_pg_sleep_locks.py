"""Wearable sync and archive import against the family lock, on real PostgreSQL."""

import asyncio
import io
import json
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app import db
from app.export import portable
from app.models.integration import Integration
from app.models.sleep import SleepEntry
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services import oauth_health as oh
from app.services.sleep import decrypt_sleep
from app.tasks import InlineDispatcher
from tests.archive_helpers import archive_manifest
from tests.key_change_helpers import change_family_keys
from tests.lock_bounds import bounded_lock_sessions
from tests.quota_cases import family_owner
from tests.test_connector_activity import night
from tests.test_pg_compaction import _ctx, _unique_email

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]
PRINCIPAL = Principal.worker("sleep-lock-fixture")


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
        await oh.store_bundle(seed, integration, bundle, PRINCIPAL)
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
            await oh.sync_oauth_integration(s, row, PRINCIPAL)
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
        await oh.store_bundle(seed, integration, bundle, PRINCIPAL)
        iid = integration.id
        await seed.commit()
    async with db.SessionLocal() as s:
        row = await s.get(Integration, iid)
        await asyncio.wait_for(oh.sync_oauth_integration(s, row, PRINCIPAL), 30)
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
            session, fid, PRINCIPAL, reason="verify imported sleep schedule"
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
            await change_family_keys(session, fid, PRINCIPAL)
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


async def test_sleep_portable_import_waits_for_crypto_before_opening_cipher(pg_client, monkeypatch):
    """Removing the IMPORTER's fence must fail, even if a later row write would block."""
    _, family, _member = await _ctx(pg_client, _unique_email("sleep-import"))
    fid = uuid.UUID(family)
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
                PRINCIPAL,
                dispatcher=InlineDispatcher(),
                actor_user_id=await family_owner(fid),
            )
            await session.commit()
            return outcome

    async with _hold_rotation(fid) as (holder_task, holder, release):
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
    # A fresh boundary must decrypt the imported rows with the committed key.
    await _assert_imported_sleep(fid, imported_member, originals)
    async with db.SessionLocal() as session:
        await change_family_keys(session, fid, PRINCIPAL)
        await session.commit()
    await _assert_imported_sleep(fid, imported_member, originals)


async def test_sleep_portable_import_holds_crypto_fence_through_commit(pg_client):
    _, family, _member = await _ctx(pg_client, _unique_email("sleep-import-first"))
    fid = uuid.UUID(family)
    archive, originals = _sleep_import_archive()
    async with db.SessionLocal() as importer, db.SessionLocal() as other:
        outcome = await portable.import_portable_archive(
            importer,
            fid,
            archive,
            PRINCIPAL,
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(fid),
        )
        # The import rolls back first (it prepares outside the write transaction), so the apply
        # runs on whichever pooled connection it then checks out: read the holder AFTER it.
        holder = await importer.scalar(text("SELECT pg_backend_pid()"))
        assert await other.scalar(text("SELECT pg_backend_pid()")) != holder
        await other.rollback()
        async with bounded_lock_sessions() as factory, factory() as bounded:
            with pytest.raises(RuntimeError, match="busy"):
                await asyncio.wait_for(change_family_keys(bounded, fid, PRINCIPAL), 10)
            await bounded.rollback()
        await importer.commit()
        await change_family_keys(other, fid, PRINCIPAL)
        await other.commit()
    [imported_member] = outcome.created_member_ids
    await _assert_imported_sleep(fid, imported_member, originals)
