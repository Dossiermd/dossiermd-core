"""Long person and login erasures keep their claim, and a worker that lost it writes nothing.

A sweep that never refreshed its heartbeat was picked up by a second worker after ten minutes.
Each table now commits with its counts and a new heartbeat, and the last pass, which completes
the request, repeats the sweep in one transaction for rows that arrived between those commits."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app import db
from app.models.api_key import PersonalAccessToken
from app.models.document import Document, DocumentType
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.family import Family, FamilyMember
from app.models.inbound_mail import InboundAddress, InboundMessage, InboundVia
from app.models.user import User
from app.services.erasure import engine, login, person
from app.services.erasure.outbox import backoff
from tests.test_erasure_final_review import (  # noqa: F401 — isolated_erasure is a fixture
    PASSWORD,
    _auth,
    _pending_person,
    isolated_erasure,
)

pytestmark = pytest.mark.asyncio


def _document(family_id, member_id, ref):
    return Document(
        family_id=family_id,
        member_id=member_id,
        filename="test.txt",
        content_type="text/plain",
        size_bytes=1,
        document_type=DocumentType.letter,
        content_ciphertext=b"",
        storage_backend="fs",
        storage_ref=ref,
    )


async def _person_request(client, mail, stays="placeholder"):
    owner, fid, _uid, _other, mid, request_id = await _pending_person(client, stays, mail=mail)
    async with db.SessionLocal() as session:
        session.add(_document(fid, mid, "early"))
        await session.commit()
    return fid, mid, request_id


async def _login_request(client):
    from tests.erasure_helpers import _ctx

    token, _fid = await _ctx(client, "checkpoint-login@example.com")
    closed = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": PASSWORD},
        headers=_auth(token),
    )
    assert closed.status_code == 202, closed.text
    async with db.SessionLocal() as session:
        request = await session.scalar(
            select(ErasureRequest).where(ErasureRequest.scope == "login")
        )
        # The family part of the closure is not under test: only the login's own sweep is.
        await session.execute(
            ErasureRequest.__table__.update()
            .where(ErasureRequest.parent_id == request.id)
            .values(status="completed")
        )
        await session.commit()
        return request.target_user_id, request.id


def _after_each_checkpoint(monkeypatch, scope, action):
    """Run ``action(number)`` after each checkpoint committed, while no transaction is open."""
    module, name = {"person": (person, "execute_person"), "login": (login, "execute_login")}[scope]
    real = getattr(module, name)
    done = []

    async def execute(session, req, *, checkpoint):
        async def observed(counts):
            await checkpoint(counts)
            done.append(dict(counts))
            await action(len(done))

        return await real(session, req, checkpoint=observed)

    monkeypatch.setattr(module, name, execute)
    return done


async def _blob_refs(session, request_id):
    effects = await session.scalars(
        select(ErasureSideEffect).where(
            ErasureSideEffect.request_id == request_id, ErasureSideEffect.kind == "blob_delete"
        )
    )
    return sorted(effect.payload["ref"] for effect in effects)


@pytest.mark.parametrize("scope", ["person", "login"])
async def test_a_progressing_sweep_is_never_reclaimed(client, monkeypatch, scope, *, mail):
    if scope == "person":
        *_, request_id = await _person_request(client, mail)
    else:
        _, request_id = await _login_request(client)
    start = datetime.datetime.now(datetime.UTC)
    clock = SimpleNamespace(now=start)

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.now

    monkeypatch.setattr(
        engine,
        "datetime",
        SimpleNamespace(datetime=Clock, timedelta=datetime.timedelta, UTC=datetime.UTC),
    )

    async def second_worker(_number):
        async with db.SessionLocal() as session:
            beat = (await session.get(ErasureRequest, request_id)).heartbeat_at
        assert beat.replace(tzinfo=datetime.UTC) == clock.now
        clock.now += engine.HEARTBEAT_STALE * 0.6
        assert await engine.run_due_erasures() == 0

    done = _after_each_checkpoint(monkeypatch, scope, second_worker)
    assert await engine.run_due_erasures() == 1
    assert clock.now - start > engine.HEARTBEAT_STALE * 5
    async with db.SessionLocal() as session:
        request = await session.get(ErasureRequest, request_id)
        assert (request.status, request.attempts) == ("completed", 0)
    assert len(done) > 10


@pytest.mark.parametrize("stays", ["placeholder", "placeholder_hereditary", "nothing"])
async def test_a_row_added_behind_the_sweep_is_erased_with_its_file(
    client, monkeypatch, stays, *, mail
):
    fid, mid, request_id = await _person_request(client, mail, stays)
    late = []

    async def add_document(_number):
        async with db.SessionLocal() as session:
            member = await session.get(FamilyMember, mid)
            # Never shown as a finished placeholder before the sweep is.
            assert member is not None and member.erasure_requested_at is not None
            if not late and not await session.scalar(select(func.count(Document.id))):
                session.add(_document(fid, mid, "late"))
                late.append(True)
                await session.commit()

    _after_each_checkpoint(monkeypatch, "person", add_document)
    assert await engine.run_due_erasures() == 1
    assert late
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count(Document.id))) == 0
        assert await _blob_refs(session, request_id) == ["early", "late"]
        request = await session.get(ErasureRequest, request_id)
        assert request.status == "completed" and request.counts["documents"] == 2
        member = await session.get(FamilyMember, mid)
        if stays == "nothing":
            assert member is None
        else:
            assert member.erasure_requested_at is None


async def test_a_retried_person_sweep_counts_each_row_once(client, monkeypatch, *, mail):
    fid, mid, request_id = await _person_request(client, mail)
    failed = []

    async def fail_once(_number):
        async with db.SessionLocal() as session:
            left = await session.scalar(select(func.count(Document.id)))
        if not left and not failed:
            failed.append(True)
            raise OSError("table failed")

    done = _after_each_checkpoint(monkeypatch, "person", fail_once)
    async with db.SessionLocal() as session:
        # One more failure would stop the request, had this attempt not deleted anything.
        (await session.get(ErasureRequest, request_id)).attempts = 11
        await session.commit()
    now = datetime.datetime.now(datetime.UTC)
    assert await engine.run_due_erasures(now=now) == 0
    async with db.SessionLocal() as session:
        request = await session.get(ErasureRequest, request_id)
        assert (request.status, request.attempts) == ("retrying", 1)
        assert request.counts == done[-1] and request.counts["documents"] == 1
        assert (await session.get(FamilyMember, mid)).erasure_requested_at is not None
    assert await engine.run_due_erasures(now=now + backoff(1)) == 1
    async with db.SessionLocal() as session:
        request = await session.get(ErasureRequest, request_id)
        assert request.status == "completed" and request.counts["documents"] == 1
        assert await _blob_refs(session, request_id) == ["early"]


async def test_mail_that_arrives_during_a_login_sweep_loses_its_file_too(client, monkeypatch):
    user_id, request_id = await _login_request(client)
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        address = InboundAddress(
            family_id=await session.scalar(select(Family.id)),
            user_id=user_id,
            token_hash="synthetic",
            token_wrapped="synthetic",
            slug="synthetic",
        )
        session.add(address)
        await session.commit()
        address_id, family_id = address.id, address.family_id

    async def receive(number):
        async with db.SessionLocal() as session:
            if await session.get(InboundAddress, address_id) is None:
                return
            session.add(
                InboundMessage(
                    family_id=family_id,
                    address_id=address_id,
                    owner_user_id=user_id,
                    received_at=now,
                    expires_at=now,
                    via=InboundVia.cli,
                    dedup_hash=str(number),
                    raw_storage_backend="fs",
                    raw_storage_ref=f"mail-{number:02}",
                )
            )
            await session.commit()

    done = _after_each_checkpoint(monkeypatch, "login", receive)
    assert await engine.run_due_erasures() == 1
    async with db.SessionLocal() as session:
        assert await _blob_refs(session, request_id) == [
            f"mail-{number:02}" for number in range(1, len(done) + 1)
        ]


async def test_a_stalled_beat_lets_the_next_checkpoint_go_on(monkeypatch):
    stalled = asyncio.Event()

    @contextlib.asynccontextmanager
    async def dead_connection():
        stalled.set()
        await asyncio.Event().wait()
        yield

    monkeypatch.setattr(engine, "HEARTBEAT_EVERY", datetime.timedelta(seconds=0.01))
    monkeypatch.setattr(engine, "_BEAT_TIMEOUT_S", 0.05)
    monkeypatch.setattr(engine, "_db", SimpleNamespace(SessionLocal=dead_connection))
    claim = engine._Claim(uuid.uuid4(), set())
    async with asyncio.timeout(5), engine._beating(claim):
        await stalled.wait()
        async with claim.lock:
            pass


async def test_the_last_login_scrub_still_finds_the_api_tokens(client, monkeypatch):
    user_id, request_id = await _login_request(client)
    async with db.SessionLocal() as session:
        session.add(
            PersonalAccessToken(
                user_id=user_id,
                family_id=await session.scalar(select(Family.id)),
                name="dashboard",
                token_hash=uuid.uuid4().hex * 2,
                last_four="abcd",
                scopes=["measurements:read"],
            )
        )
        await session.commit()
    seen = []
    scrub = login.scrub_login

    async def counting(session, *, user_id, email):
        tokens = select(func.count()).where(PersonalAccessToken.user_id == user_id)
        seen.append(await session.scalar(tokens))
        return await scrub(session, user_id=user_id, email=email)

    monkeypatch.setattr(login, "scrub_login", counting)
    assert await engine.run_due_erasures() == 1
    assert seen == [1, 1]
    async with db.SessionLocal() as session:
        assert (await session.get(ErasureRequest, request_id)).status == "completed"
        assert await session.scalar(select(func.count()).select_from(PersonalAccessToken)) == 0


async def test_a_retried_login_sweep_notifies_and_purges_once(client, monkeypatch):
    user_id, request_id = await _login_request(client)
    sent = []
    monkeypatch.setattr(login, "email_delivery_configured", lambda: True)
    monkeypatch.setattr(
        "app.services.email.get_email_sender",
        lambda: SimpleNamespace(send=AsyncMock(side_effect=lambda **mail: sent.append(mail["to"]))),
    )

    async def fail_once(number):
        if number == 10:
            raise OSError("table failed")

    done = _after_each_checkpoint(monkeypatch, "login", fail_once)
    now = datetime.datetime.now(datetime.UTC)
    assert await engine.run_due_erasures(now=now) == 0
    async with db.SessionLocal() as session:
        assert await session.get(User, user_id) is not None
        assert (await session.get(ErasureRequest, request_id)).counts == done[-1]
    assert sent == []
    assert await engine.run_due_erasures(now=now + backoff(1)) == 1
    assert sent == ["checkpoint-login@example.com"]
    async with db.SessionLocal() as session:
        assert await session.get(User, user_id) is None
        request = await session.get(ErasureRequest, request_id)
        assert request.status == "completed" and request.counts["users"] == 1
        purges = await session.scalar(
            select(func.count(ErasureSideEffect.id)).where(
                ErasureSideEffect.request_id == request_id, ErasureSideEffect.kind == "hsm_purge"
            )
        )
        assert purges == 1


@pytest.mark.parametrize("moment", ["checkpoint", "completed", "waiting", "failed"])
async def test_a_worker_that_lost_its_claim_writes_nothing(client, monkeypatch, moment, *, mail):
    _, _, request_id = await _person_request(client, mail)
    stolen_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=1)

    async def reclaim(_number=1):
        async with db.SessionLocal() as session:
            request = await session.get(ErasureRequest, request_id)
            request.heartbeat_at, request.counts = stolen_at, {"other_worker": 1}
            await session.commit()

    if moment == "checkpoint":
        done = _after_each_checkpoint(monkeypatch, "person", reclaim)
    else:
        done = [None]

        async def execute(session, req):
            await session.rollback()
            await reclaim()
            if moment == "failed":
                raise OSError("step failed")
            return moment == "completed"

        monkeypatch.setattr(engine, "execute_request", execute)
    assert await engine.run_due_erasures() == 0
    assert len(done) == 1
    async with db.SessionLocal() as session:
        request = await session.get(ErasureRequest, request_id)
        assert request.heartbeat_at.replace(tzinfo=datetime.UTC) == stolen_at
        assert (request.status, request.attempts) == ("running", 0)
        assert request.counts == {"other_worker": 1}
        assert request.last_error is None and request.completed_at is None


@pytest.mark.pg
async def test_person_and_login_erasures_finish_on_postgres(pg_client, monkeypatch):
    """The commits inside a sweep end its locks and transaction settings: every table after the
    first must still be reached."""
    from tests.erasure_helpers import _add_member, _add_record, _ctx

    monkeypatch.setattr("app.tasks.InlineDispatcher.wake_erasure", AsyncMock())
    token, family = await _ctx(pg_client, f"checkpoint-{uuid.uuid4().hex}@example.com")
    user_id = uuid.UUID((await pg_client.get("/me", headers=_auth(token))).json()["id"])
    member = await _add_member(pg_client, token, family, "Subject")
    await _add_record(pg_client, token, family, member["id"], "Condition")
    fid, mid = uuid.UUID(family), uuid.UUID(member["id"])
    async with db.SessionLocal() as session:
        session.add(_document(fid, mid, f"{family}/pg"))
        await session.commit()

    async def finish(where):
        async with db.SessionLocal() as session:
            request_id = await session.scalar(select(ErasureRequest.id).where(where))
        for _ in range(5):
            await engine.run_due_erasures()
            async with db.SessionLocal() as session:
                request = await session.get(ErasureRequest, request_id)
                if request.status == "completed":
                    return request.counts
        raise AssertionError((request.status, request.last_error))

    gone = await pg_client.request(
        "DELETE",
        f"/families/{family}/members/{mid}",
        json={"password": PASSWORD, "confirm": True},
        headers=_auth(token),
    )
    assert gone.status_code in (202, 204), gone.text
    counts = await finish(ErasureRequest.target_member_id == mid)
    assert counts["medical_records"] == counts["documents"] == counts["family_members"] == 1
    closed = await pg_client.post(
        "/auth/close-account", json={"confirm": True, "password": PASSWORD}, headers=_auth(token)
    )
    assert closed.status_code == 202, closed.text
    counts = await finish(
        (ErasureRequest.target_user_id == user_id) & (ErasureRequest.scope == "login")
    )
    assert counts["users"] == 1
    async with db.SessionLocal() as session:
        assert await session.get(User, user_id) is None


@pytest.mark.pg
async def test_one_slow_table_keeps_the_claim(pg_client, monkeypatch):
    """The background heartbeat passes the sweep's own open transaction, which already locks
    the request through the file receipts it wrote."""
    from app.services.erasure.outbox import enqueue_side_effect
    from tests.erasure_helpers import _ctx

    monkeypatch.setattr("app.tasks.InlineDispatcher.wake_erasure", AsyncMock())
    monkeypatch.setattr(engine, "HEARTBEAT_EVERY", datetime.timedelta(seconds=0.05))
    token, family = await _ctx(pg_client, f"slow-table-{uuid.uuid4().hex}@example.com")
    erased = await pg_client.post(
        f"/families/{family}/erase",
        json={"password": PASSWORD, "confirm": "DELETE"},
        headers=_auth(token),
    )
    request_id = uuid.UUID(erased.json()["request_id"])
    execute, beats, idle_beats = engine.execute_request, [], 4
    monkeypatch.setattr(engine, "_MAX_IDLE_BEATS", idle_beats)

    async def slow(session, req):
        if req.id != request_id:
            return await execute(session, req)
        await enqueue_side_effect(session, req.id, "blob_delete", {"backend": "db", "ref": "x"})
        await session.flush()
        async with asyncio.timeout(20):
            while len(beats) < 30:
                await asyncio.sleep(0.05)
                async with db.SessionLocal() as observer:
                    beats.append((await observer.get(ErasureRequest, request_id)).heartbeat_at)
        await session.rollback()
        await session.refresh(req)
        return await execute(session, req)

    monkeypatch.setattr(engine, "execute_request", slow)
    await engine.run_due_erasures()
    assert beats == sorted(beats)
    # The claim itself, then a bounded number: a hung sweep is left to another worker.
    assert 3 <= len(set(beats)) <= idle_beats + 1
    async with db.SessionLocal() as session:
        request = await session.get(ErasureRequest, request_id)
        assert (request.status, request.attempts) == ("completed", 0)
