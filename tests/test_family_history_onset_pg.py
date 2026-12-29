"""An onset edit's share refresh against revoke / private flip /
DEK rotation / family erasure / demotion, on real PostgreSQL.

Each case parks the winner at its real family crypto advisory lock (and again before its
commit), proves the loser is blocked on that backend (``pg_blocking_pids``) or — for DEK
rotation, which deliberately try-locks — refused busy, and inspects committed state from a
fresh observer. The source edit is committed through the canonical writer without running its
post-commit refresh, modelling a queued job: source onset is 43 while the share still holds 42.
"""

import asyncio
import datetime
import uuid
from contextvars import ContextVar
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import db, realtime
from app.api import records as records_api
from app.api import sharing as sharing_api
from app.api import units as units_api
from app.main import app
from app.models.erasure import ErasureRequest
from app.models.family import Membership
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord
from app.models.schedule import Notification
from app.models.share import SharedRecord, ShareStatus
from app.schemas import RecordUpdate
from app.security.principal import Principal
from app.services import records, sharing
from app.services.erasure.cut import cut_family
from app.services.erasure.engine import _CLAIM, _Claim, execute_request
from app.services.erasure.guard import ErasedFamilyError
from tests.key_change_helpers import change_family_keys
from tests.test_family_history_subject import (
    _auth,
    _ctx,
    _link_units,
    _log_hereditary,
    _member,
    _relate,
)
from tests.test_viewer_permissions import _add_co_member

pytestmark = [pytest.mark.asyncio, pytest.mark.pg, pytest.mark.pg_race]


async def _seed(client, race, mail, mutation):
    suffix = uuid.uuid4().hex
    owner, family, subject = await _ctx(client, f"onset-owner-{suffix}@example.com")
    recipient, other, other_self = await _ctx(client, f"onset-reader-{suffix}@example.com")
    actor_id = (await client.get("/me", headers=_auth(owner))).json()["id"]
    reader_id = (await client.get("/me", headers=_auth(recipient))).json()["id"]
    relative = await _member(client, owner, family, "Synthetic sibling")
    await _relate(client, owner, family, subject, relative, "sibling")
    await _link_units(client, owner, family, relative, recipient, other, other_self)
    coowner = None
    if mutation == "demote":
        coowner = await _add_co_member(
            client, owner, family, f"onset-coowner-{suffix}@example.com", "owner", mail=mail
        )
    record_id = await _log_hereditary(
        client,
        owner,
        family,
        subject,
        "Synthetic onset race condition",
        onset_age_years=42,
        onset_age_precision="years",
    )
    case = SimpleNamespace(
        owner=owner,
        coowner=coowner,
        family=uuid.UUID(family),
        other=uuid.UUID(other),
        record=uuid.UUID(record_id),
        actor=uuid.UUID(actor_id),
        principal=Principal.user(actor_id),
        reader=Principal.user(reader_id),
    )
    async with race.observer() as session:
        share = (
            await session.scalars(
                select(SharedRecord).where(
                    SharedRecord.source_record_id == case.record,
                    SharedRecord.owner_family_id == case.family,
                    SharedRecord.recipient_family_id == case.other,
                )
            )
        ).one()
        case.shared = share.id
        assert (await sharing.read_shared(session, share, case.reader))["onset_age_years"] == 42
        await session.commit()  # the read's shared lock is never upgraded
        await records.update_record(
            session,
            family_id=case.family,
            record_id=case.record,
            changes=RecordUpdate(onset_age_years=43, onset_age_precision="approximate"),
            principal=case.principal,
        )
        await session.commit()
    return case


async def _snapshot(session, case):
    return {
        "share": (
            await session.execute(
                select(
                    SharedRecord.id,
                    SharedRecord.status,
                    SharedRecord.payload_ciphertext,
                    SharedRecord.cek_wrapped_recipient,
                ).where(
                    SharedRecord.id == case.shared,
                    SharedRecord.source_record_id == case.record,
                    SharedRecord.owner_family_id == case.family,
                    SharedRecord.recipient_family_id == case.other,
                )
            )
        ).one_or_none(),
        "key_version": await session.scalar(
            select(FamilyKey.key_version).where(FamilyKey.family_id == case.family)
        ),
        "nudges": tuple(
            await session.scalars(
                select(Notification.id)
                .where(
                    Notification.source_record_id == case.record,
                    Notification.family_id == case.other,
                )
                .order_by(Notification.id)
            )
        ),
    }


async def _recipient_payload(session, share):
    """Test oracle: decrypt a share's payload with the RECIPIENT family's key only."""
    import json

    from app.security.boundary import open_family_cipher
    from app.security.envelope import FamilyCipher
    from app.services.sharing import _PAYLOAD_CONTEXT

    async with open_family_cipher(
        session,
        share.recipient_family_id,
        Principal.worker("verify"),
        reason="verify kept share",
        for_write=False,
    ) as cipher:
        cek = cipher.decrypt(
            share.cek_wrapped_recipient, context=share.cek_context("cek_wrapped_recipient")
        )
    content = FamilyCipher(family_id=str(share.id), _dek=bytearray(cek))
    return json.loads(content.decrypt_str(share.payload_ciphertext, context=_PAYLOAD_CONTEXT))


async def _refresh(session, case):
    record = await session.get(MedicalRecord, case.record)
    if record is not None:
        await sharing.refresh_record_shares(
            session, record, case.principal, shared_by_user_id=case.actor
        )


@pytest.mark.parametrize("mutation", ["revoke", "private", "rotate", "erase", "demote"])
@pytest.mark.parametrize("winner", ["refresh", "mutation"])
async def test_onset_refresh_lock_orders(
    pg_client, pg_race, mail, monkeypatch, caplog, mutation, winner
):
    case = await _seed(pg_client, pg_race, mail, mutation)
    async with pg_race.observer() as observer:
        before = await _snapshot(observer, case)
    held = pg_race.checkpoint("onset-lock-held")
    staged = pg_race.checkpoint("onset-winner-before-commit")
    held.start.set()
    staged.start.set()
    attempted, loser_done = asyncio.Event(), asyncio.Event()
    bound = ContextVar("onset_participant", default=None)
    labels = ContextVar("onset_label", default=None)
    pids, committed, outcomes = {}, {}, {}
    leaked_events = []

    async def session_override():
        assert bound.get() is not None
        yield bound.get()

    monkeypatch.setitem(app.dependency_overrides, db.get_session, session_override)
    original_publish = realtime.publish_change

    async def observe_publish(redis, family_id, resource):
        if not committed.get(labels.get(), False):
            leaked_events.append((str(family_id), resource))
        await original_publish(redis, family_id, resource)

    for module in (records_api, sharing_api, units_api, realtime):
        for name, value in list(vars(module).items()):
            if value is original_publish:
                monkeypatch.setattr(module, name, observe_publish)

    async def mutate(session):
        if mutation == "rotate":
            await change_family_keys(session, case.family, case.principal)
        elif mutation == "erase":
            await cut_family(
                session,
                case.family,
                requested_by=case.actor,
                via="user",
                actor_id=str(case.actor),
            )
        else:
            if mutation == "revoke":
                response = await pg_client.post(
                    f"/families/{case.family}/shares/{case.shared}/revoke",
                    headers=_auth(case.owner),
                )
            elif mutation == "private":
                response = await pg_client.patch(
                    f"/families/{case.family}/records/{case.record}",
                    headers=_auth(case.owner),
                    json={"exclude_from_processing": True},
                )
            else:
                response = await pg_client.patch(
                    f"/families/{case.family}/memberships/{case.actor}",
                    headers=_auth(case.coowner),
                    json={"role": "viewer"},
                )
            assert response.status_code == 200, response.text

    async def participant(label):
        if label != winner:
            await held.arrived.wait()
        async with pg_race.participant(label) as actor:
            session = actor.session
            pids[label] = actor.pid
            session_token = bound.set(session)
            label_token = labels.set(label)
            execute, commit = session.execute, session.commit
            reached = False

            async def lock_checkpoint(statement, *args, **kwargs):
                nonlocal reached
                params = args[0] if args else kwargs.get("params", {})
                # The winner parks once it holds the SOURCE family's lock (sorted order means it
                # then holds every lower key too). The loser may first queue on the recipient
                # family's key, so either family's lock counts as its attempt.
                key = (params or {}).get("key") if "advisory_xact_lock" in str(statement) else None
                source_lock = key == f"dm_family_crypto:{case.family}"
                if label != winner and key in {
                    f"dm_family_crypto:{case.family}",
                    f"dm_family_crypto:{case.other}",
                }:
                    attempted.set()
                result = await execute(statement, *args, **kwargs)
                if source_lock and label == winner and not reached:
                    reached = True
                    await held.pause()
                return result

            async def commit_checkpoint():
                if label == winner and not staged.arrived.is_set():
                    await session.flush()
                    await staged.pause()
                await commit()
                committed[label] = True

            monkeypatch.setattr(session, "execute", lock_checkpoint)
            monkeypatch.setattr(session, "commit", commit_checkpoint)
            try:
                if label == "refresh":
                    await _refresh(session, case)
                else:
                    await mutate(session)
                await session.commit()
                outcomes[label] = "ok"
            except RuntimeError as exc:
                assert mutation == "rotate" and label == "mutation" and winner == "refresh"
                assert "busy" in str(exc) and "Synthetic onset race condition" not in str(exc)
                outcomes[label] = "busy"
                await session.rollback()
            except (HTTPException, PermissionError, LookupError, ErasedFamilyError) as exc:
                assert label == "refresh" and winner == "mutation"
                assert mutation in {"revoke", "private", "erase", "demote"}
                if isinstance(exc, HTTPException):
                    assert exc.status_code in {403, 404, 409}
                assert "Synthetic onset race condition" not in str(exc)
                outcomes[label] = "denied"
                await session.rollback()
            finally:
                bound.reset(session_token)
                labels.reset(label_token)
                if label != winner:
                    loser_done.set()

    async def observe():
        await held.arrived.wait()
        await attempted.wait()
        assert pids["refresh"] != pids["mutation"]
        loser = "mutation" if winner == "refresh" else "refresh"
        # Rotation now waits on the family lock (bounded by lock_timeout) like every other
        # participant; a busy refusal remains an accepted outcome below.
        await pg_race.assert_blocked(pids[loser], pids[winner])
        async with pg_race.observer() as observer:
            assert await _snapshot(observer, case) == before
        assert leaked_events == []
        held.release.set()
        await staged.arrived.wait()
        async with pg_race.observer() as observer:
            assert await _snapshot(observer, case) == before
        assert leaked_events == []
        staged.release.set()

    await pg_race.run(lambda: participant("refresh"), lambda: participant("mutation"), observe)
    if outcomes["mutation"] == "busy":
        async with pg_race.observer() as session:
            await change_family_keys(session, case.family, case.principal)
            await session.commit()
    async with pg_race.observer() as observer:
        after = await _snapshot(observer, case)
        all_for_source = list(
            await observer.scalars(
                select(SharedRecord).where(
                    SharedRecord.source_record_id == case.record,
                    SharedRecord.owner_family_id == case.family,
                    SharedRecord.recipient_family_id == case.other,
                )
            )
        )
        assert len(all_for_source) <= 1
        assert set(after["nudges"]) <= set(before["nudges"])
        if mutation in {"revoke", "private"}:
            assert [r for r in all_for_source if r.status == ShareStatus.active] == []
            for revoked in all_for_source:
                assert revoked.status == ShareStatus.revoked
                assert revoked.cek_wrapped_recipient is None
                with pytest.raises(PermissionError):
                    await sharing.read_shared(observer, revoked, case.reader)
        elif mutation == "erase":
            assert before["key_version"] is not None
            assert after["key_version"] is None
            assert (
                list(
                    await observer.scalars(
                        select(Membership.id).where(Membership.family_id == case.family)
                    )
                )
                == []
            )
            assert len(all_for_source) == 1
            kept = all_for_source[0]
            assert kept.id == case.shared and kept.status == ShareStatus.active
            assert kept.cek_wrapped_recipient == before["share"].cek_wrapped_recipient
            # Reads fail closed once the source family is erased (current_shared); the kept
            # bytes are checked through the recipient's own key, never the destroyed one.
            with pytest.raises(PermissionError):
                await sharing.read_shared(observer, kept, case.reader)
            payload = await _recipient_payload(observer, kept)
            expected_age = 43 if winner == "refresh" else 42
            assert payload["onset_age_years"] == expected_age
            assert payload["onset_age_precision"] == (
                "approximate" if expected_age == 43 else "years"
            )
            assert (
                await observer.scalar(
                    select(MedicalRecord.id).where(
                        MedicalRecord.id == case.record, MedicalRecord.family_id == case.family
                    )
                )
                == case.record
            )
        else:
            assert len(all_for_source) == 1
            payload = await sharing.read_shared(observer, all_for_source[0], case.reader)
            expected_age = 42 if mutation == "demote" and winner == "mutation" else 43
            assert payload["onset_age_years"] == expected_age
            assert payload["onset_age_precision"] == (
                "years" if expected_age == 42 else "approximate"
            )
            if mutation == "rotate":
                assert after["key_version"] == before["key_version"] + 1
        if winner == "mutation" and mutation != "rotate" and after["share"] is not None:
            assert after["share"].payload_ciphertext == before["share"].payload_ciphertext
    # A late retry must neither resurrect a denied share nor refresh its kept snapshot.
    if mutation != "rotate":
        async with pg_race.observer() as session:
            try:
                await _refresh(session, case)
                await session.commit()
            except (HTTPException, PermissionError, LookupError, ErasedFamilyError):
                await session.rollback()
        async with pg_race.observer() as observer:
            assert await _snapshot(observer, case) == after
    if mutation == "erase":
        # Run the real family sweep only after checking the cut and its denied retry.
        async with pg_race.observer() as session:
            request = (
                await session.scalars(
                    select(ErasureRequest).where(
                        ErasureRequest.scope == "family",
                        ErasureRequest.target_family_id == case.family,
                    )
                )
            ).one()
            # The worker's claim, which every checkpoint checks.
            request.status = "running"
            request.heartbeat_at = datetime.datetime.now(datetime.UTC)
            session.info[_CLAIM] = _Claim(request.id, {request.heartbeat_at})
            await session.commit()
            assert await execute_request(session, request)
            await session.commit()
        async with pg_race.observer() as observer:
            swept = await _snapshot(observer, case)
            assert swept["share"] is None and swept["key_version"] is None
            assert (
                list(
                    await observer.scalars(
                        select(SharedRecord.id).where(
                            SharedRecord.source_record_id == case.record,
                            SharedRecord.owner_family_id == case.family,
                            SharedRecord.recipient_family_id == case.other,
                        )
                    )
                )
                == []
            )
            assert (
                await observer.scalar(
                    select(MedicalRecord.id).where(
                        MedicalRecord.id == case.record, MedicalRecord.family_id == case.family
                    )
                )
                is None
            )
    assert leaked_events == []
    assert "Synthetic onset race condition" not in caplog.text


async def test_onset_refresh_rollback_keeps_recipient_snapshot(pg_client, pg_race, mail):
    case = await _seed(pg_client, pg_race, mail, "revoke")
    async with pg_race.observer() as observer:
        before = await _snapshot(observer, case)
    async with pg_race.participant("rollback") as actor:
        await _refresh(actor.session, case)
        await actor.session.flush()
        async with pg_race.observer() as observer:
            assert await _snapshot(observer, case) == before
        await actor.session.rollback()
    async with pg_race.observer() as observer:
        assert await _snapshot(observer, case) == before
