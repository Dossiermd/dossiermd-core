"""Recovery-service holds and erasure.

1. A family cut queues ``hsm_purge`` only when the recovery service is configured (whatever
   the wrap column says now), and the outbox completes a payload of an unknown shape instead
   of retrying it forever.
3/4. Every recovery-service hold the api lets go of gets a durable end: queued on the login
   in the transaction that discards it, sent after the commit, and retried by the minute cron
   until the recovery service acknowledges it; an acknowledged end is never sent again. A
   released hold whose staged grant a password change discarded no longer blocks a new start.
5. A strict toggle without an OPAQUE proof checks its recent-auth receipt before any lock.
6. The stage-dropped mail is spawned after the commit, never awaited in the cron's batch.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, update

import app.db as appdb
from app.config import get_settings
from app.models.erasure import ErasureSideEffect
from app.models.family_key import FamilyKey
from app.models.user import User
from app.services import password_reset_hold as holds
from app.services.recovery_hold_cancels import queue_hold_end, send_hold_ends
from app.services.recovery_hsm_client import get_recovery_hsm_client
from tests.erasure_helpers import _auth, _ctx
from tests.test_tno_escrow_release import _hsm_hold, escrow  # noqa: F401  (fixture)
from tests.test_tno_escrow_reset_hold import _released_grant, roomy_mail  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _cut(account_family, account_user):
    from app.services.erasure.cut import cut_family

    async with appdb.SessionLocal() as db:
        cut = await cut_family(
            db,
            account_family,
            requested_by=account_user,
            via="self",
            actor_id=str(account_user),
        )
        await db.commit()
        effects = (
            await db.scalars(
                select(ErasureSideEffect).where(
                    ErasureSideEffect.request_id == cut.request.id,
                    ErasureSideEffect.kind == "hsm_purge",
                )
            )
        ).all()
    return cut, [e.payload for e in effects]


async def _pending(user_id) -> list | None:
    async with appdb.SessionLocal() as db:
        return (await db.get(User, user_id, populate_existing=True)).pending_hsm_cancels


# ---------------------------------------------------------------- 1


async def test_a_family_cut_without_a_recovery_service_queues_no_purge(
    client, tmp_path, monkeypatch
):
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    assert not get_recovery_hsm_client().active()
    token, unit_id = await _ctx(client, "tno-no-hsm@example.com")
    async with appdb.SessionLocal() as db:
        uid = await db.scalar(select(User.id).where(User.email == "tno-no-hsm@example.com"))
    _, payloads = await _cut(uuid.UUID(unit_id), uid)
    assert payloads == []


async def test_a_configured_service_purges_even_after_the_wrap_was_cleared(
    client,
    escrow,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    from app.services.erasure.outbox import run_due_side_effects

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    account = await escrow.make_account("tno-cleared-wrap@example.com")
    await escrow.start(account)
    async with appdb.SessionLocal() as db:
        # Escrow switched off since: the hold still carries the family's bundle.
        await db.execute(
            update(FamilyKey)
            .where(FamilyKey.family_id == account["family_id"])
            .values(recovery_hsm_wrapped=None)
        )
        await db.commit()
    _, payloads = await _cut(account["family_id"], account["user_id"])
    assert payloads == [{"family_id": str(account["family_id"])}]
    await run_due_side_effects()
    assert (
        escrow.state.conn.execute(
            "SELECT COUNT(*) FROM recovery_holds WHERE user_id = ?", (str(account["user_id"]),)
        ).fetchone()[0]
        == 0
    )


async def test_an_hsm_purge_of_unknown_shape_completes_without_retrying(
    client,
    escrow,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    from app.services.erasure.outbox import enqueue_side_effect, run_due_side_effects

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    account = await escrow.make_account("tno-odd-payload@example.com")
    cut, _ = await _cut(account["family_id"], account["user_id"])
    async with appdb.SessionLocal() as db:
        odd = await enqueue_side_effect(db, cut.request.id, "hsm_purge", {"hold": "x"})
        odd_id = odd.id
        await db.commit()
    await run_due_side_effects()
    async with appdb.SessionLocal() as db:
        effect = await db.get(ErasureSideEffect, odd_id)
        assert effect.completed_at is not None
        assert effect.attempts == 0
        assert effect.last_error is None


# ---------------------------------------------------------------- 3 + 4


async def test_a_failed_hold_end_is_retried_by_the_cron_and_then_never_resent(
    client,
    escrow,  # noqa: F811
    monkeypatch,
):
    from app.worker.main import release_password_reset_holds

    account = await escrow.make_account("tno-retry@example.com")
    _, hold_id = await escrow.start(account)
    hsm = get_recovery_hsm_client()
    real_cancel = hsm.cancel_hold
    calls: list[str] = []
    down = [True]

    async def flaky(hold, *, reason):
        calls.append(str(hold))
        if down[0]:
            raise RuntimeError("recovery service down")
        await real_cancel(hold, reason=reason)

    monkeypatch.setattr(hsm, "cancel_hold", flaky)

    async with appdb.SessionLocal() as db:
        locked = await db.scalar(
            select(User).where(User.id == account["user_id"]).with_for_update()
        )
        assert await holds.cancel_hold(db, locked.id, reason=holds.CANCELLED_BY_PASSWORD_CHANGE)
        await db.commit()
        assert await send_hold_ends(db, user_id=account["user_id"]) == 0  # failed: kept
    assert calls == [hold_id]
    assert [e["hold_id"] for e in await _pending(account["user_id"])] == [hold_id]
    assert _hsm_hold(escrow.state, hold_id)["cancelled_at"] is None

    down[0] = False
    # A failed end waits out its backoff (1 minute) before the cron resends it.
    [entry] = await _pending(account["user_id"])
    assert entry["attempts"] == 1
    async with appdb.SessionLocal() as db:
        await db.execute(
            update(User)
            .where(User.id == account["user_id"])
            .values(pending_hsm_cancels=[{**entry, "next_at": "2000-01-01T00:00:00+00:00"}])
        )
        await db.commit()
    await release_password_reset_holds({})
    assert calls == [hold_id, hold_id]
    assert await _pending(account["user_id"]) is None
    assert _hsm_hold(escrow.state, hold_id)["cancelled_at"] is not None

    await release_password_reset_holds({})  # acknowledged: never sent again
    assert calls == [hold_id, hold_id]


async def test_a_password_change_ends_the_released_hold_so_a_new_start_is_not_blocked(
    client,
    escrow,  # noqa: F811
    roomy_mail,  # noqa: F811  (a second, distinct reset link)
):
    account = await escrow.make_account("tno-released-grant@example.com")
    hold_id, _grant, _ = await _released_grant(client, escrow, account)
    assert _hsm_hold(escrow.state, hold_id)["released_at"] is not None
    async with appdb.SessionLocal() as db:
        locked = await db.scalar(
            select(User).where(User.id == account["user_id"]).with_for_update()
        )
        # The staged grant was the only way the api could name the released hold.
        assert await holds.cancel_hold(db, locked.id, reason=holds.CANCELLED_BY_PASSWORD_CHANGE)
        await db.commit()
        await send_hold_ends(db, user_id=account["user_id"])
    assert _hsm_hold(escrow.state, hold_id)["cancelled_at"] is not None
    _, new_hold = await escrow.start(account)  # 409 released_hold_open before the fix
    assert new_hold != hold_id


async def test_a_completed_reset_is_queued_as_a_complete_and_supersedes_a_cancel():
    user = User(email="x@example.com", display_name="X", password_hash="h")
    hold = uuid.uuid4()
    queue_hold_end(user, hold, reason="superseded")
    queue_hold_end(user, hold, reason="completed", op="complete")
    queue_hold_end(user, None, reason="superseded")
    queue_hold_end(user, "not-a-uuid", reason="superseded")
    assert user.pending_hsm_cancels == [
        {"hold_id": str(hold), "op": "complete", "reason": "superseded"}
    ]


async def test_a_complete_after_a_committed_cancel_is_written(client):
    # Mutating the loaded entry in place left the JSON column equal to its committed value.
    token, _ = await _ctx(client, "tno-flip@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    hold = uuid.uuid4()
    async with appdb.SessionLocal() as db:
        queue_hold_end(await db.get(User, uid), hold, reason="superseded")
        await db.commit()
    async with appdb.SessionLocal() as db:
        queue_hold_end(await db.get(User, uid), hold, reason="completed", op="complete")
        await db.commit()
    assert await _pending(uid) == [{"hold_id": str(hold), "op": "complete", "reason": "superseded"}]


@pytest.mark.parametrize(("status", "kept"), [(401, True), (404, True), (503, True), (422, False)])
async def test_only_the_services_own_refusal_drops_a_hold_end(
    client,
    escrow,  # noqa: F811
    monkeypatch,
    status,
    kept,  # noqa: F811
):
    import httpx

    token, _ = await _ctx(client, f"tno-status-{status}@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    hold = uuid.uuid4()

    async def refuse(hold_id, *, reason):
        request = httpx.Request("POST", "http://recovery/holds/x/cancel")
        raise httpx.HTTPStatusError(
            "refused", request=request, response=httpx.Response(status, request=request)
        )

    monkeypatch.setattr(get_recovery_hsm_client(), "cancel_hold", refuse)
    async with appdb.SessionLocal() as db:
        queue_hold_end(await db.get(User, uid), hold, reason="superseded")
        await db.commit()
        await send_hold_ends(db, user_id=uid)
    assert bool(await _pending(uid)) is kept


async def test_sending_hold_ends_never_raises_into_a_finished_request(client, monkeypatch):
    from app.services import recovery_hold_cancels

    async def boom(session, user_id):
        raise RuntimeError("database gone")

    monkeypatch.setattr(recovery_hold_cancels, "_send_hold_ends", boom)
    async with appdb.SessionLocal() as db:
        assert await send_hold_ends(db) == 0


# ---------------------------------------------------------------- 5


async def test_a_strict_toggle_without_proof_checks_recent_auth_before_any_lock(
    client, monkeypatch
):
    from app.api import opaque_auth

    token, unit_id = await _ctx(client, "tno-strict-order@example.com")
    order: list[str] = []
    real_lock = opaque_auth.acquire_family_crypto_lock

    async def lock(*args, **kwargs):
        order.append("lock")
        return await real_lock(*args, **kwargs)

    real_auth = opaque_auth.require_recent_auth

    async def recent(*args, **kwargs):
        order.append("recent_auth")
        return await real_auth(*args, **kwargs)

    monkeypatch.setattr(opaque_auth, "acquire_family_crypto_lock", lock)
    monkeypatch.setattr(opaque_auth, "require_recent_auth", recent)
    r = await client.post(
        "/auth/strict-tno",
        headers=_auth(token),
        json={"family_id": unit_id, "strict_tno": True},
    )
    assert r.status_code == 428, r.text
    assert order == ["recent_auth"]  # refused with no lock ever taken


# ---------------------------------------------------------------- 6


async def test_the_stage_dropped_mail_is_spawned_not_awaited(monkeypatch):
    spawned: list[str | None] = []

    def spawn(coro, *, label=None):
        spawned.append(label)
        coro.close()

    async def never(*args, **kwargs):  # pragma: no cover - must not be awaited inline
        raise AssertionError("awaited inline")

    monkeypatch.setattr(holds, "spawn_email", spawn)
    monkeypatch.setattr(holds, "send_email", lambda *a, **k: never())
    assert holds._send_stage_dropped_mail("a@example.com", uuid.uuid4(), "a reason") is None
    assert spawned == ["password-reset-stage-dropped"]
