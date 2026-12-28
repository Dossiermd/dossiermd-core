"""An owner changes the family's keys: the request, the job and what a crash leaves behind."""

from __future__ import annotations

import datetime
import time
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

from app import db
from app.models.family import Membership, Role
from app.models.family_key import FamilyKey
from app.models.family_key_change import FamilyKeyChange
from app.models.feature_flag import FeatureFlag
from app.models.schedule import Notification
from app.models.user import User
from app.security.grant_context import EPOCH_STORE
from app.security.locks import (
    FamilyKeyChangeRunning,
    acquire_family_crypto_lock,
    acquire_family_crypto_read_lock,
)
from app.security.opaque import b64u_encode
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.security.worker_ticket import (
    KEY_CHANGE_NEW,
    KEY_CHANGE_OLD,
    open_vault_ticket,
    seal_vault_ticket,
)
from app.services import key_change, recovery_hsm_client
from app.worker import main as worker
from tests.key_change_helpers import ChangedDevice, bundle_of, new_keys
from tests.outward_helpers import Device, device_member
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_tno_account_support import reauth_proof
from tests.test_tno_outward_reports import PASSWORD, TITLE

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]


async def _owner(client, prefix: str = "key-owner") -> Device:
    dev, _ = await device_member(client, prefix)
    dev.standard_only = False
    return dev


def _path(dev: Device) -> str:
    return f"/families/{dev.fid}/key-change"


def _sealed(dev: Device, bundle: VaultKeyBundle) -> str:
    return seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=bundle,
        bearer_token=dev.access,
        method="POST",
        path=_path(dev),
        timestamp=int(time.time()),
    )


async def _body(dev: Device, args: dict, *, password: str = PASSWORD) -> dict[str, Any]:
    async with db.SessionLocal() as session:
        email = await session.scalar(select(User.email).where(User.id == dev.reg["user_id"]))
    account = {
        "email": email,
        "password": password,
        "tokens": {"access_token": dev.access},
    }
    return {
        "attempt_id": str(uuid.uuid4()),
        "new_keys": _sealed(dev, args["new_keys"]),
        "new_pub_vault_sig": b64u_encode(args["new_pub_vault_sig"]),
        "new_pub_vault_private_sig": b64u_encode(args["new_pub_vault_private_sig"]),
        "member_copies": [
            {
                "user_id": str(user_id),
                "sealed_to": b64u_encode(sealed_to),
                "wrapped_vk": b64u_encode(wrapped),
                "signature": b64u_encode(signature),
            }
            for user_id, (sealed_to, wrapped, signature) in args["member_wraps"].items()
        ],
        "recovery_wrapped": b64u_encode(args["recovery_wrapped"]),
        **await reauth_proof(dev.client, account),
    }


async def _waiting(dev: Device, monkeypatch) -> tuple[dict, dict[str, Any]]:
    """An accepted request whose job has not run: ``(new secrets, the job's arguments)``."""
    held: dict[str, Any] = {}

    async def hold(_pool, family_id, attempt_id, old_ticket, new_ticket):  # type: ignore[no-untyped-def]
        held.update(
            family_id=family_id,
            attempt_id=attempt_id,
            old_ticket=old_ticket,
            new_ticket=new_ticket,
            redis=None,
        )

    fresh, args = new_keys(dev.reg)
    with monkeypatch.context() as patch:
        patch.setattr("app.api.family_key_change.start_key_change", hold)
        response = await dev.post(_path(dev), await _body(dev, args))
    assert response.status_code == 202, response.text
    assert response.json()["attempt"]["status"] == "pending"
    return fresh, held


async def _row(dev: Device) -> FamilyKeyChange:
    async with db.SessionLocal() as session:
        row = await session.get(FamilyKeyChange, dev.fid)
        assert row is not None
        return row


async def _epoch(dev: Device) -> int:
    async with db.SessionLocal() as session:
        epoch = await session.scalar(
            select(FamilyKey.key_epoch).where(FamilyKey.family_id == dev.fid)
        )
        assert epoch is not None
        return epoch


async def _set(dev: Device, **values: Any) -> None:
    async with db.SessionLocal() as session:
        await session.execute(
            update(FamilyKeyChange).where(FamilyKeyChange.family_id == dev.fid).values(**values)
        )
        await session.commit()


async def test_an_owner_changes_the_keys_and_every_record_is_still_there(client):
    dev = await _owner(client)
    async with db.SessionLocal() as session:
        await session.execute(
            update(FamilyKey)
            .where(FamilyKey.family_id == dev.fid)
            .values(
                rotation_recommended_at=datetime.datetime.now(datetime.UTC),
                recovery_released_at=datetime.datetime.now(datetime.UTC),
            )
        )
        await session.commit()
    assert (await dev.get(_path(dev))).json() == {"recommended": True, "attempt": None}
    told = (await dev.get("/me")).json()["keys_released"]
    assert [row["family_id"] for row in told] == [str(dev.fid)]
    fresh, args = new_keys(dev.reg)
    body = await _body(dev, args)

    response = await dev.post(_path(dev), body)

    assert response.status_code == 202, response.text
    attempt = response.json()["attempt"]
    assert (attempt["attempt_id"], attempt["status"]) == (body["attempt_id"], "done")
    assert response.json()["recommended"] is False
    assert (await dev.get("/me")).json()["keys_released"] == []
    changed = ChangedDevice(client, fresh, dev.access)
    records = await changed.get(f"/families/{dev.fid}/records")
    assert [r["title"] for r in records.json()] == [TITLE]
    assert (await dev.get(f"/families/{dev.fid}/records")).status_code >= 400
    row = await _row(dev)
    assert (row.payload, row.holds_to_purge) == (None, False)
    async with db.SessionLocal() as session:
        kinds = await session.scalars(
            select(Notification.kind).where(Notification.family_id == dev.fid)
        )
        assert "key_change" in list(kinds)
    bell = await changed.get(f"/families/{dev.fid}/notifications")
    assert "key_change" in [n["kind"] for n in bell.json()]

    # A device that lost the answer sends the same attempt again.
    again = await dev.post(_path(dev), body)
    assert again.status_code == 202 and again.json()["attempt"]["status"] == "done"
    assert await _epoch(dev) == 2


async def test_the_route_is_absent_while_the_flag_is_off(client):
    dev = await _owner(client)
    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key=key_change.FLAG, default_enabled=False, rules={}))
        await session.commit()
    assert (await dev.get(_path(dev))).status_code in (403, 404)
    assert (await dev.post(_path(dev), await _body(dev, new_keys(dev.reg)[1]))).status_code in (
        403,
        404,
    )
    assert await _epoch(dev) == 1


async def test_only_an_owner_with_the_password_may_ask(client):
    dev = await _owner(client)
    _, args = new_keys(dev.reg)
    wrong = await dev.post(_path(dev), await _body(dev, args, password="not the password"))
    assert wrong.status_code in (400, 401), wrong.text
    unproven = await _body(dev, args)
    del unproven["opaque_ceremony_id"], unproven["opaque_ke3"]
    assert (await dev.post(_path(dev), unproven)).status_code in (400, 401)
    body = await _body(dev, args)
    async with db.SessionLocal() as session:
        await session.execute(
            update(Membership).where(Membership.family_id == dev.fid).values(role=Role.admin)
        )
        await session.commit()
    assert (await dev.post(_path(dev), body)).status_code in (403, 404)
    assert (await dev.get(_path(dev))).status_code in (403, 404)
    assert await _epoch(dev) == 1


async def test_the_new_keys_must_be_whole_new_and_the_familys(client):
    dev = await _owner(client)
    other = await _owner(client, "key-other")
    _, args = new_keys(dev.reg)

    def replaced(**fields: Any) -> dict:
        bundle = bundle_of(new_keys(dev.reg)[0], 2)
        for name, value in fields.items():
            setattr(bundle, name, value)
        return args | {"new_keys": bundle}

    for bad in (
        replaced(dk_private=None, priv_vault_private_seed=None),
        replaced(dk_standard=bytearray(dev.reg["dk_std"])),
        replaced(priv_vault_seed=bytearray(dev.reg["pvp_seed"])),
        replaced(family_id=other.fid),
        args | {"new_pub_vault_sig": bytes(64)},
        args | {"recovery_wrapped": b"x"},
    ):
        response = await dev.post(_path(dev), await _body(dev, bad))
        assert response.status_code in (400, 422), response.text
    skipped = args | {"new_keys": bundle_of(new_keys(dev.reg)[0], 3)}
    response = await dev.post(_path(dev), await _body(dev, skipped))
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "key_change_keys_changed"
    no_copy = await _body(
        dev, args | {"member_wraps": {uuid.uuid4(): (bytes(32), b"x", bytes(64))}}
    )
    response = await dev.post(_path(dev), no_copy)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "key_change_members_changed"
    async with db.SessionLocal() as session:
        assert await session.get(FamilyKeyChange, dev.fid) is None
    assert await _epoch(dev) == 1


async def test_a_device_without_the_private_keys_is_asked_to_unlock(client):
    dev = await _owner(client)
    dev.standard_only = True
    response = await dev.post(_path(dev), await _body(dev, new_keys(dev.reg)[1]))
    assert response.status_code == 428, response.text


async def test_a_second_request_waits_for_the_first(client, monkeypatch):
    dev = await _owner(client)
    await _waiting(dev, monkeypatch)
    second = await dev.post(_path(dev), await _body(dev, new_keys(dev.reg)[1]))
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "key_change_in_progress"


async def test_only_the_changing_family_is_told_to_wait(client, monkeypatch):
    dev, mid = await device_member(client, "key-owner")
    dev.standard_only = False
    other = await _owner(client, "key-other")
    await _waiting(dev, monkeypatch)
    records = f"/families/{dev.fid}/records"
    assert (await dev.get(records)).status_code == 200  # nothing has started yet
    await _set(dev, status="running")

    async with db.SessionLocal() as session:
        with pytest.raises(FamilyKeyChangeRunning) as refused:
            await acquire_family_crypto_lock(session, dev.fid, blocking=True)
        assert refused.value.status_code == 503
        assert refused.value.headers == {"Retry-After": "30"}
        await session.rollback()
        with pytest.raises(FamilyKeyChangeRunning):
            await acquire_family_crypto_read_lock(session, dev.fid)
        await session.rollback()
        assert await acquire_family_crypto_lock(session, other.fid, blocking=True)
        await session.rollback()
    written = await dev.post(
        records,
        {"member_id": mid, "record_type": "condition", "title": "Asthma"},
    )
    assert written.status_code == 503, written.text
    assert written.json()["detail"]["code"] == "family_key_change_running"
    assert (await dev.get(_path(dev))).json()["attempt"]["status"] == "running"
    assert (await other.get(f"/families/{other.fid}/records")).status_code == 200


@pytest.mark.parametrize("change", ["password", "role", "inactive"])
async def test_the_job_checks_the_owner_again(client, monkeypatch, change):
    dev = await _owner(client)
    _, job = await _waiting(dev, monkeypatch)
    user = User.id == dev.reg["user_id"]
    async with db.SessionLocal() as session:
        await session.execute(
            {
                "password": update(User).where(user).values(token_version=User.token_version + 1),
                "role": update(Membership)
                .where(Membership.family_id == dev.fid)
                .values(role=Role.admin),
                "inactive": update(User).where(user).values(is_active=False),
            }[change]
        )
        await session.commit()
    await key_change.run_key_change(**job)
    row = await _row(dev)
    assert (row.status, row.error, row.payload) == ("failed", "owner_changed", None)
    assert await _epoch(dev) == 1


async def test_a_ticket_opens_once_and_only_for_its_own_job(client, monkeypatch):
    dev = await _owner(client)
    _, job = await _waiting(dev, monkeypatch)
    await key_change.run_key_change(**job | {"old_ticket": job["new_ticket"]})
    assert (await _row(dev)).error == "expired"
    assert await _epoch(dev) == 1
    # A finished attempt is never run again, even with good tickets.
    await key_change.run_key_change(**job)
    assert (await _row(dev)).status == "failed"

    ticket = seal_vault_ticket(
        bundle_of(dev.reg, 1),
        purpose=KEY_CHANGE_OLD,
        resource_id=job["attempt_id"],
        allow_private=True,
    )

    async def take(purpose: str, resource_id: uuid.UUID) -> VaultKeyBundle:
        return await key_change.take_vault_ticket(
            ticket,
            purpose=purpose,
            family_id=dev.fid,
            resource_id=resource_id,
            redis=None,
            in_process=True,
        )

    for purpose, resource in (
        (KEY_CHANGE_NEW, job["attempt_id"]),
        (KEY_CHANGE_OLD, uuid.uuid4()),
    ):
        with pytest.raises(key_change.WorkerTicketError):
            await take(purpose, resource)


async def test_a_failure_leaves_the_old_keys_and_a_new_request_works(client, monkeypatch):
    dev = await _owner(client)
    _, job = await _waiting(dev, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(key_change, "_notify", AsyncMock(side_effect=RuntimeError("no")))
        await key_change.run_key_change(**job)
    assert ((await _row(dev)).status, (await _row(dev)).error) == ("failed", "failed")
    assert (await dev.get(f"/families/{dev.fid}/records")).json()[0]["title"] == TITLE
    response = await dev.post(_path(dev), await _body(dev, new_keys(dev.reg)[1]))
    assert response.json()["attempt"]["status"] == "done", response.text


async def test_the_sweep_ends_what_a_stopped_worker_left(client, monkeypatch):
    dev = await _owner(client)
    await _waiting(dev, monkeypatch)
    assert await key_change.sweep_key_changes() == 0
    long_ago = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
    await _set(dev, status_at=long_ago)
    await key_change.sweep_key_changes()
    assert ((await _row(dev)).status, (await _row(dev)).error) == ("failed", "expired")

    await _waiting(dev, monkeypatch)
    await _set(dev, status="running", status_at=long_ago)
    await key_change.sweep_key_changes()
    assert ((await _row(dev)).status, (await _row(dev)).error) == ("failed", "failed")
    assert (await dev.get(f"/families/{dev.fid}/records")).status_code == 200


async def test_recovery_holds_that_could_not_be_purged_are_purged_by_the_sweep(client, monkeypatch):
    dev = await _owner(client)
    _, job = await _waiting(dev, monkeypatch)
    recovery = AsyncMock()
    recovery.purge_family_holds.side_effect = OSError("unreachable")
    monkeypatch.setattr(recovery_hsm_client, "get_recovery_hsm_client", lambda: recovery)
    await key_change.run_key_change(**job)
    assert ((await _row(dev)).status, (await _row(dev)).holds_to_purge) == ("done", True)
    assert await _epoch(dev) == 2
    # Also when another change has been asked for since.
    await _set(dev, status="pending")
    recovery.purge_family_holds.side_effect = None
    await key_change.sweep_key_changes()
    recovery.purge_family_holds.assert_awaited_with(dev.fid)
    assert ((await _row(dev)).status, (await _row(dev)).holds_to_purge) == ("pending", False)


async def test_a_purge_for_an_earlier_change_leaves_the_mark_of_a_later_one(client, monkeypatch):
    dev = await _owner(client)
    _, job = await _waiting(dev, monkeypatch)
    recovery = AsyncMock()
    monkeypatch.setattr(recovery_hsm_client, "get_recovery_hsm_client", lambda: recovery)
    await _set(dev, holds_to_purge=True)

    async def commits_meanwhile(_family_id):  # type: ignore[no-untyped-def]
        await _set(dev, status="done")

    recovery.purge_family_holds.side_effect = commits_meanwhile
    await key_change.sweep_key_changes()
    assert (await _row(dev)).holds_to_purge is True
    await key_change.sweep_key_changes()
    assert (await _row(dev)).holds_to_purge is False


async def test_a_stopped_attempt_ends_before_any_hold_is_purged(client, monkeypatch):
    dev = await _owner(client)
    await _waiting(dev, monkeypatch)
    long_ago = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=2)
    await _set(dev, status="running", status_at=long_ago)
    other = await _owner(client, "key-other")
    await _waiting(other, monkeypatch)
    await _set(other, status="done", holds_to_purge=True)
    seen = []

    async def unreachable(_family_id):  # type: ignore[no-untyped-def]
        seen.append((await _row(dev)).status)
        raise OSError("unreachable")

    recovery = AsyncMock()
    recovery.purge_family_holds.side_effect = unreachable
    monkeypatch.setattr(recovery_hsm_client, "get_recovery_hsm_client", lambda: recovery)
    await key_change.sweep_key_changes()
    assert seen == ["failed"]


async def test_a_copy_for_a_key_the_member_has_replaced_is_refused(client, monkeypatch):
    dev = await _owner(client)
    _, job = await _waiting(dev, monkeypatch)
    # What a password reset does while the job waits: a new public key, the same person.
    async with db.SessionLocal() as session:
        await session.execute(
            update(User).where(User.id == dev.reg["user_id"]).values(pub_user_kem=b"k" * 1216)
        )
        await session.commit()
    await key_change.run_key_change(**job)
    assert ((await _row(dev)).status, (await _row(dev)).error) == ("failed", "members_changed")
    assert await _epoch(dev) == 1


async def test_the_search_index_is_rebuilt_with_the_new_standard_key_only(client):
    dev = await _owner(client)
    bundle = bundle_of(new_keys(dev.reg)[0], 2)
    ticket = await key_change.reindex_ticket_for(bundle)
    assert ticket is not None
    _, _, opened = open_vault_ticket(
        ticket, expected_purpose="reindex", expected_family_id=dev.fid, admit=True
    )
    assert opened.dk_standard == bundle.dk_standard
    assert (opened.dk_private, opened.priv_vault_private_seed) == (None, None)
    redis = AsyncMock()
    await key_change.queue_reindex(redis, dev.fid, ticket)
    redis.enqueue_job.assert_awaited_once()
    assert redis.enqueue_job.await_args.args == ("reindex_family_job", str(dev.fid))


async def test_one_familys_change_does_not_stop_the_others_reminders(client, monkeypatch):
    changing, other = uuid.uuid4(), uuid.uuid4()

    async def batches(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        yield [changing, other]

    async def tick(_ctx, family_id, *_args):  # type: ignore[no-untyped-def]
        if family_id == changing:
            raise FamilyKeyChangeRunning()
        return 1

    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(worker, "iter_reminder_family_batches", batches)
    monkeypatch.setattr(worker, "_reminder_family_tick", tick)
    assert await worker.tick_reminders({}) == 1


async def test_a_request_that_cannot_be_queued_says_so_at_once(client, monkeypatch):
    dev = await _owner(client)
    _, job = await _waiting(dev, monkeypatch)
    monkeypatch.setattr(key_change, "stash_job_ticket", AsyncMock(side_effect=OSError("redis")))
    pool = AsyncMock()
    await key_change.start_key_change(
        pool, dev.fid, job["attempt_id"], job["old_ticket"], job["new_ticket"]
    )
    pool.enqueue_job.assert_not_awaited()
    assert ((await _row(dev)).status, (await _row(dev)).error) == ("failed", "busy")


async def test_a_change_that_runs_after_a_lost_queue_answer_is_not_called_failed(
    client, monkeypatch
):
    dev = await _owner(client)
    _, job = await _waiting(dev, monkeypatch)
    pool = AsyncMock()

    async def taken_but_unanswered(*_args: Any) -> None:
        await _set(dev, status="running")
        raise TimeoutError

    pool.enqueue_job.side_effect = taken_but_unanswered
    await key_change.start_key_change(
        pool, dev.fid, job["attempt_id"], job["old_ticket"], job["new_ticket"]
    )
    assert ((await _row(dev)).status, (await _row(dev)).error) == ("running", None)


async def test_a_72_hour_copy_of_the_wrong_length_is_refused(client):
    dev = await _owner(client)
    body = await _body(dev, new_keys(dev.reg)[1])
    body["recovery_hsm_wrapped"] = b64u_encode(bytes(1285))
    response = await dev.post(_path(dev), body)
    assert response.status_code == 422, response.text
    assert await _epoch(dev) == 1
