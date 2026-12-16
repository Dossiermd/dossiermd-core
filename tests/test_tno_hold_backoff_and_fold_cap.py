"""Recovery-service hold backoff and the fold cap.

A. Queued recovery-service hold ends back off per entry (1 minute doubling to 60) and stop
   being sent by the minute cron after 12 attempts; an entry dropped by the 32-entry cap is
   logged by hold id.
B. A keyed read whose fold fails as a whole counts toward the per-process fold cap, and the
   savepoint rollback leaves no row the handler loaded expired (no lazy load afterwards).
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import OperationalError

import app.db as appdb
import app.security.boundary as _boundary
from app.models.family import FamilyMember
from app.models.family_key import VaultBatch
from app.models.user import User
from app.security.grant_context import EPOCH_STORE
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.services import recovery_hold_cancels as rhc
from app.services.recovery_hold_cancels import queue_hold_end, send_hold_ends
from app.services.recovery_hsm_client import get_recovery_hsm_client
from tests.erasure_helpers import _auth, _ctx
from tests.test_tno_batch_cap_fold import _batches
from tests.test_tno_escrow_release import escrow  # noqa: F401  (fixture)
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family
from tests.test_tno_one_way_measurements import MARKER, _reading

pytestmark = pytest.mark.asyncio


async def _pending(user_id) -> list | None:
    async with appdb.SessionLocal() as db:
        return (await db.get(User, user_id, populate_existing=True)).pending_hsm_cancels


async def _user_with_end(client, email: str) -> tuple[uuid.UUID, uuid.UUID]:
    token, _ = await _ctx(client, email)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    hold = uuid.uuid4()
    async with appdb.SessionLocal() as db:
        queue_hold_end(await db.get(User, uid), hold, reason="superseded")
        await db.commit()
    return uid, hold


def _failing(monkeypatch, calls: list, on_call=None):
    async def fail(hold_id, *, reason):
        calls.append(hold_id)
        if on_call is not None:
            await on_call()
        raise RuntimeError("unreachable")

    monkeypatch.setattr(get_recovery_hsm_client(), "cancel_hold", fail)


# ---------------------------------------------------------------- A


async def test_a_failed_hold_end_backs_off_and_only_a_direct_call_skips_the_wait(
    client,
    escrow,  # noqa: F811
    monkeypatch,
):
    uid, hold = await _user_with_end(client, "tno-backoff@example.com")
    calls: list = []
    _failing(monkeypatch, calls)
    async with appdb.SessionLocal() as db:
        await send_hold_ends(db)
    [entry] = await _pending(uid)
    assert entry["hold_id"] == str(hold) and entry["attempts"] == 1
    wait = datetime.fromisoformat(entry["next_at"]) - datetime.now(UTC)
    assert timedelta(seconds=50) < wait <= timedelta(seconds=60)
    assert len(calls) == 1

    async with appdb.SessionLocal() as db:
        await send_hold_ends(db)  # the batch waits for next_at
    assert len(calls) == 1
    async with appdb.SessionLocal() as db:
        await send_hold_ends(db, user_id=uid)  # right after a request: always tries
    assert len(calls) == 2
    [entry] = await _pending(uid)
    assert entry["attempts"] == 2
    wait = datetime.fromisoformat(entry["next_at"]) - datetime.now(UTC)
    assert timedelta(seconds=110) < wait <= timedelta(seconds=120)


async def test_the_backoff_doubles_to_an_hour():
    now = datetime(2026, 12, 4, tzinfo=UTC)
    waits = []
    entry: dict = {"hold_id": "h", "op": "cancel", "reason": "x"}
    for _ in range(9):
        entry = rhc._after_failure(entry, now)
        waits.append(int((datetime.fromisoformat(entry["next_at"]) - now).total_seconds()))
    assert waits == [60, 120, 240, 480, 960, 1920, 3600, 3600, 3600]


async def test_a_hold_end_stops_being_sent_after_twelve_attempts(
    client,
    escrow,  # noqa: F811
    monkeypatch,
    caplog,
):
    uid, hold = await _user_with_end(client, "tno-cap@example.com")
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    entry = {"hold_id": str(hold), "op": "cancel", "reason": "superseded"}
    async with appdb.SessionLocal() as db:
        await db.execute(
            update(User)
            .where(User.id == uid)
            .values(pending_hsm_cancels=[{**entry, "attempts": 11, "next_at": past}])
        )
        await db.commit()
    calls: list = []
    _failing(monkeypatch, calls)
    with caplog.at_level(logging.WARNING, logger="dossiermd.recovery_hold_cancels"):
        async with appdb.SessionLocal() as db:
            await send_hold_ends(db)
    assert len(calls) == 1
    [stored] = await _pending(uid)
    assert stored["attempts"] == 12
    stuck = [r for r in caplog.records if "hold_end_stuck" in r.getMessage()]
    assert len(stuck) == 1 and str(hold) in stuck[0].getMessage()

    async with appdb.SessionLocal() as db:
        await db.execute(
            update(User)
            .where(User.id == uid)
            .values(pending_hsm_cancels=[{**stored, "next_at": past}])
        )
        await db.commit()
        await send_hold_ends(db)
    assert len(calls) == 1  # kept, but no longer sent
    assert (await _pending(uid))[0]["attempts"] == 12


async def test_a_failure_never_overwrites_an_end_flipped_to_complete_meanwhile(
    client,
    escrow,  # noqa: F811
    monkeypatch,
):
    uid, hold = await _user_with_end(client, "tno-flip@example.com")
    other = uuid.uuid4()

    async def flip():
        async with appdb.SessionLocal() as db:
            user = await db.get(User, uid)
            queue_hold_end(user, hold, reason="completed", op="complete")
            queue_hold_end(user, other, reason="superseded")
            await db.commit()

    calls: list = []
    _failing(monkeypatch, calls, on_call=flip)
    async with appdb.SessionLocal() as db:
        await send_hold_ends(db, user_id=uid)
    assert len(calls) == 1
    assert await _pending(uid) == [
        {"hold_id": str(hold), "op": "complete", "reason": "superseded"},
        {"hold_id": str(other), "op": "cancel", "reason": "superseded"},
    ]


async def test_an_end_dropped_by_the_cap_is_logged(caplog):
    first = str(uuid.uuid4())
    user = User(email="tno-keep@example.com")
    user.pending_hsm_cancels = [{"hold_id": first, "op": "cancel", "reason": "x"}] + [
        {"hold_id": str(uuid.uuid4()), "op": "cancel", "reason": "x"} for _ in range(31)
    ]
    with caplog.at_level(logging.WARNING, logger="dossiermd.recovery_hold_cancels"):
        queue_hold_end(user, uuid.uuid4(), reason="superseded")
    assert len(user.pending_hsm_cancels) == 32
    assert first not in {e["hold_id"] for e in user.pending_hsm_cancels}
    assert any(
        "hold_end_dropped" in r.getMessage() and first in r.getMessage() for r in caplog.records
    )


# ---------------------------------------------------------------- B


async def test_a_read_fold_that_keeps_failing_stops_being_retried(client, monkeypatch):
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _ = await _seed_tno_family(
        email="tno-read-fold-cap@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    r = await client.post(
        f"/families/{fid}/measurements",
        headers={"Authorization": f"Bearer {token}", **MARKER},
        json=_reading(mid, "2026-06-01T10:00:00Z"),
    )
    assert r.status_code == 201, r.text
    assert await _batches(fid) == 1

    calls = []

    async def failing_fold(session, family_id, cipher):
        calls.append(family_id)
        await session.execute(delete(VaultBatch).where(VaultBatch.family_id == family_id))
        raise OperationalError("SELECT 1", {}, Exception("lock timeout"))

    monkeypatch.setattr(_boundary, "_fold_vault_batches_with_cipher", failing_fold)
    path = f"/families/{fid}/measurements"
    for _ in range(_boundary.FOLD_MAX_FAILURES + 1):
        grant = seal_vault_grant(
            epoch=EPOCH_STORE.current_epoch(),
            bundle=VaultKeyBundle(
                family_id=fid,
                key_epoch=1,
                dk_standard=bytearray(dk_std),
                priv_vault_seed=bytearray(vault_kp.seed),
            ),
            bearer_token=token,
            method="GET",
            path=path,
            timestamp=int(time.time()),
        )
        r = await client.get(
            f"{path}?start=2026-06-01T00:00:00Z&end=2026-06-02T00:00:00Z",
            headers={"Authorization": f"Bearer {token}", "X-Vault-Grant": grant},
        )
        assert r.status_code == 200, r.text
    # Before the fix every read retried the fold under the exclusive lock.
    assert len(calls) == _boundary.FOLD_MAX_FAILURES
    assert await _batches(fid) == 1


async def test_a_failed_read_fold_leaves_no_loaded_row_expired(client, monkeypatch):
    _uid, fid, mid, *_ = await _seed_tno_family(email="tno-read-fold-expire@example.com")

    async def failing_fold(session, family_id, cipher):
        row = await session.get(FamilyMember, mid)
        row.display_name = "Changed inside the fold"
        await session.flush()
        raise OperationalError("SELECT 1", {}, Exception("lock timeout"))

    monkeypatch.setattr(_boundary, "_fold_vault_batches_with_cipher", failing_fold)
    async with appdb.SessionLocal() as db:
        member = await db.scalar(select(FamilyMember).where(FamilyMember.id == mid))
        await _boundary._fold_for_read(db, fid, cipher=None)  # type: ignore[arg-type]
        # Not awaited: before the fix this lazy-loaded the expired row (MissingGreenlet).
        assert member.display_name == "Owner"
        await db.rollback()
