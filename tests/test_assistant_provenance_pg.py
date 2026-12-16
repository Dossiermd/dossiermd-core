"""Transaction boundaries witnessed with real PostgreSQL blocking edges."""

from __future__ import annotations

import asyncio
import datetime
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select, text, update

from app import db, deps
from app.api import assistant as api
from app.models.assistant import (
    AssistantMessage,
    AssistantThread,
    AssistantThreadSource,
    AssistantThreadSubject,
)
from app.models.family import FamilyMember, Membership, Role
from app.models.measurement import Measurement
from app.models.supplement import Supplement
from app.rag import retrieval
from app.rag.embeddings import StubEmbedder
from app.security import locks
from app.services import assistant_threads as threads
from app.services.erasure import cut, sweep
from tests.test_assistant import _auth, _ctx, _sse_events
from tests.test_assistant_authority import forbid_protected_work

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]
operation = ContextVar("assistant_pg_operation", default=None)
phase = ContextVar("assistant_pg_phase", default=None)


@pytest.fixture
def synthetic_provider(monkeypatch):
    async def answer(*args, **kwargs):
        return "Synthetic baseline answer"

    async def stream(*args, **kwargs):
        yield "Synthetic baseline answer"

    monkeypatch.setattr(api, "_ai_chat", answer)
    monkeypatch.setattr(api, "_stream_answer", stream)
    monkeypatch.setattr(retrieval, "get_embedder", lambda: StubEmbedder(384))


async def assistant_case(client, *, source=False, manager=False):
    token, fid, _ = await _ctx(client, f"assistant-pg-{uuid.uuid4().hex}@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    created = await client.post(
        f"/families/{fid}/members", headers=_auth(token), json={"display_name": "Synthetic subject"}
    )
    assert created.status_code == 201, created.text
    mid = created.json()["id"]
    sid = None
    if source:
        response = await client.post(
            f"/families/{fid}/supplements",
            headers=_auth(token),
            json={
                "member_id": mid,
                "kind": "medication",
                "name": "Synthetic medicine",
                "frequency": "daily",
            },
        )
        assert response.status_code == 201, response.text
        sid = uuid.UUID(response.json()["id"])
    response = await client.post(
        f"/families/{fid}/assistant/chat",
        headers=_auth(token),
        json={"question": "Initial synthetic question", "member_id": mid},
    )
    assert response.status_code == 200, response.text
    manager_token = None
    if manager:
        manager_token, _, _ = await _ctx(
            client, f"assistant-manager-{uuid.uuid4().hex}@example.com"
        )
        manager_id = uuid.UUID((await client.get("/me", headers=_auth(manager_token))).json()["id"])
        async with db.SessionLocal() as session:
            session.add(Membership(family_id=uuid.UUID(fid), user_id=manager_id, role=Role.owner))
            await session.commit()
    case = SimpleNamespace(
        token=token,
        fid=uuid.UUID(fid),
        mid=uuid.UUID(mid),
        uid=uid,
        tid=uuid.UUID(response.json()["thread_id"]),
        sid=sid,
        manager_token=manager_token,
    )
    if sid is not None:
        async with db.SessionLocal() as session:
            assert (
                await session.scalar(
                    select(AssistantThreadSource.id).where(
                        AssistantThreadSource.thread_id == case.tid,
                        AssistantThreadSource.source_id == sid,
                    )
                )
                is not None
            )
    return case


async def request_as(client, name, method, path, *, token, payload=None):
    marker = operation.set(name)
    try:
        return await client.request(method, path, headers=_auth(token), json=payload)
    finally:
        operation.reset(marker)


def finalization_phase(monkeypatch):
    original = api._finish_exchange

    async def finalizing(*args, **kwargs):
        marker = phase.set("finalize")
        try:
            return await original(*args, **kwargs)
        finally:
            phase.reset(marker)

    monkeypatch.setattr(api, "_finish_exchange", finalizing)


def family_witness(monkeypatch, case, gate, *, winner, finalizers=()):
    """Observe actual shared locks; never substitute a test-only lock."""
    pids, arrivals = (
        {},
        {
            name: asyncio.Event()
            for name in (
                "append",
                "cut",
                "stream",
                "sweep",
                "first",
                "second",
                "demote",
                "victim",
                "generation",
            )
        },
    )
    original = locks.acquire_family_crypto_lock

    async def tracked(session, fid, **kwargs):
        name = operation.get()
        observed = (
            name in arrivals
            and fid == case.fid
            and (name not in finalizers or phase.get() == "finalize")
        )
        if observed:
            pids[name] = await session.scalar(text("SELECT pg_backend_pid()"))
            arrivals[name].set()
        got = await original(session, fid, **kwargs)
        if observed and name == winner and got and not gate.arrived.is_set():
            await gate.pause()
        return got

    for module in (api, threads, cut, sweep, deps):
        monkeypatch.setattr(module, "acquire_family_crypto_lock", tracked)
    return pids, arrivals


async def message_count(observer, tid):
    return await observer.scalar(
        select(func.count()).select_from(AssistantMessage).where(AssistantMessage.thread_id == tid)
    )


async def assert_thread_removed(race, case):
    async with race.observer() as observer:
        assert await observer.get(AssistantThread, case.tid) is None
        assert await message_count(observer, case.tid) == 0
        for model in (AssistantThreadSubject, AssistantThreadSource):
            assert (
                await observer.scalar(
                    select(func.count()).select_from(model).where(model.thread_id == case.tid)
                )
                == 0
            )


@pytest.mark.parametrize("cut_first", [False, True])
async def test_append_vs_person_cut_both_orderings_preserve_boundary(
    pg_client,
    pg_race,
    monkeypatch,
    synthetic_provider,
    frozen_app_clock,
    cut_first,
):
    case = await assistant_case(pg_client)
    ready, release_answer = asyncio.Event(), asyncio.Event()
    gate = pg_race.checkpoint("assistant-append-cut-family")
    gate.start.set()
    winner, loser = ("cut", "append") if cut_first else ("append", "cut")
    finalization_phase(monkeypatch)
    pids, arrivals = family_witness(monkeypatch, case, gate, winner=winner, finalizers={"append"})
    observed_at_cut = []

    async def answer(*args, **kwargs):
        ready.set()
        await release_answer.wait()
        return "Answer crossing the cut"

    monkeypatch.setattr(api, "_ai_chat", answer)

    async def append():
        return await request_as(
            pg_client,
            "append",
            "POST",
            f"/families/{case.fid}/assistant/chat",
            token=case.token,
            payload={"thread_id": str(case.tid), "question": "Append race"},
        )

    async def erase_cut():
        await ready.wait()
        if not cut_first:
            await gate.arrived.wait()
        marker = operation.set("cut")
        try:
            async with pg_race.participant("actual-person-cut") as participant:
                request = await cut.cut_person(
                    participant.session,
                    case.fid,
                    member_id=case.mid,
                    stays="placeholder",
                    new_owner_user_id=None,
                    via="owner",
                    actor_id=str(case.uid),
                    detach=False,
                )
                await participant.session.commit()
            async with pg_race.observer() as observer:
                observed_at_cut.append(await message_count(observer, case.tid))
            return request.id
        finally:
            operation.reset(marker)

    async def witness():
        await ready.wait()
        if not cut_first:
            release_answer.set()
        await gate.arrived.wait()
        if cut_first:
            release_answer.set()
        try:
            await arrivals[loser].wait()
            await pg_race.assert_blocked(pids[loser], pids[winner])
        finally:
            gate.release.set()

    response, request_id, _ = await pg_race.run(append, erase_cut, witness)
    assert request_id is not None
    if cut_first:
        assert response.status_code == 404 and "Answer crossing the cut" not in response.text
        assert observed_at_cut == [2]
    else:
        # A final release can see the cut even after the exchange committed first.
        assert response.status_code in (200, 404)
        assert observed_at_cut == [4]
    async with pg_race.observer() as observer:
        assert (await observer.get(FamilyMember, case.mid)).erasure_requested_at is not None
    assert (
        await pg_client.get(
            f"/families/{case.fid}/assistant/threads/{case.tid}", headers=_auth(case.token)
        )
    ).status_code == 404
    async with db.SessionLocal() as session:
        await sweep.sweep_person(session, case.fid, case.mid, stays="placeholder")
        await session.commit()
    await assert_thread_removed(pg_race, case)


@pytest.mark.parametrize("sweep_first", [False, True])
async def test_stream_finalize_vs_person_sweep_both_orderings_never_resurrect(
    pg_client,
    pg_race,
    monkeypatch,
    synthetic_provider,
    frozen_app_clock,
    sweep_first,
):
    case = await assistant_case(pg_client)
    ready, release_finalization = asyncio.Event(), asyncio.Event()
    gate = pg_race.checkpoint("assistant-stream-sweep-family")
    gate.start.set()
    winner, loser = ("sweep", "stream") if sweep_first else ("stream", "sweep")
    finalization_phase(monkeypatch)
    pids, arrivals = family_witness(monkeypatch, case, gate, winner=winner, finalizers={"stream"})

    async def stream(*args, **kwargs):
        yield "Token released before the sweep"
        ready.set()  # The generator resumed after the token's real release check.
        await release_finalization.wait()

    monkeypatch.setattr(api, "_stream_answer", stream)

    async def append():
        return await request_as(
            pg_client,
            "stream",
            "POST",
            f"/families/{case.fid}/assistant/chat/stream",
            token=case.token,
            payload={"thread_id": str(case.tid), "question": "Streaming race"},
        )

    async def erase_sweep():
        await ready.wait()
        if not sweep_first:
            await gate.arrived.wait()
        marker = operation.set("sweep")
        try:
            async with pg_race.participant("actual-person-sweep") as participant:
                result = await sweep.sweep_person(
                    participant.session, case.fid, case.mid, stays="placeholder"
                )
                await participant.session.commit()
                return result
        finally:
            operation.reset(marker)

    async def witness():
        await ready.wait()
        if not sweep_first:
            release_finalization.set()
        await gate.arrived.wait()
        if sweep_first:
            release_finalization.set()
        try:
            await arrivals[loser].wait()
            await pg_race.assert_blocked(pids[loser], pids[winner])
        finally:
            gate.release.set()

    response, counts, _ = await pg_race.run(append, erase_sweep, witness)
    assert response.status_code == 200 and counts["assistant_threads"] == 1
    events = _sse_events(response.text)
    if sweep_first:
        assert not any(event["type"] == "done" for event in events)
        assert events[-1]["code"] == "conversation_unavailable"
    await assert_thread_removed(pg_race, case)


@pytest.mark.parametrize("privacy_first", [False, True])
async def test_privacy_flip_vs_history_read_uses_source_share_lock(
    pg_client,
    pg_race,
    monkeypatch,
    synthetic_provider,
    frozen_app_clock,
    privacy_first,
):
    case = await assistant_case(pg_client, source=True)
    gate = pg_race.checkpoint("assistant-source-share-lock")
    gate.start.set()
    pids, arrivals = {}, {name: asyncio.Event() for name in ("read", "privacy")}
    original = threads.processing_sources_eligible
    cipher = api.open_family_cipher

    async def eligibility(session, **kwargs):
        if operation.get() == "read":
            pids["read"] = await session.scalar(text("SELECT pg_backend_pid()"))
            arrivals["read"].set()
        result = await original(session, **kwargs)
        if operation.get() == "read" and not privacy_first and not gate.arrived.is_set():
            assert result is True
            await gate.pause()  # The actual metadata SELECT FOR SHARE still owns its locks.
        return result

    @asynccontextmanager
    async def checked_cipher(*args, **kwargs):
        if operation.get() == "read" and privacy_first:
            pytest.fail("history decrypted after committed source privacy")
        async with cipher(*args, **kwargs) as opened:
            yield opened

    monkeypatch.setattr(threads, "processing_sources_eligible", eligibility)
    monkeypatch.setattr(api, "open_family_cipher", checked_cipher)

    async def read():
        if privacy_first:
            await gate.arrived.wait()
        return await request_as(
            pg_client,
            "read",
            "GET",
            f"/families/{case.fid}/assistant/threads/{case.tid}",
            token=case.token,
        )

    async def privacy():
        if not privacy_first:
            await gate.arrived.wait()
        async with pg_race.participant("source-privacy-writer-without-family-lock") as participant:
            pids["privacy"] = participant.pid
            arrivals["privacy"].set()
            # Deliberately no family lock: the actual source row lock must protect release.
            await participant.session.execute(
                update(Supplement)
                .where(Supplement.id == case.sid)
                .values(exclude_from_processing=True)
            )
            if privacy_first:
                await gate.pause()
            await participant.session.commit()

    async def witness():
        await gate.arrived.wait()
        loser, winner = ("read", "privacy") if privacy_first else ("privacy", "read")
        try:
            await arrivals[loser].wait()
            await pg_race.assert_blocked(pids[loser], pids[winner])
        finally:
            gate.release.set()

    response, _, _ = await pg_race.run(read, privacy, witness)
    assert response.status_code == (404 if privacy_first else 200)
    if privacy_first:
        assert "Synthetic baseline answer" not in response.text
    assert (
        await pg_client.get(
            f"/families/{case.fid}/assistant/threads/{case.tid}", headers=_auth(case.token)
        )
    ).status_code == 404
    assert (await pg_client.get("/me", headers=_auth(case.token))).status_code == 200


async def test_concurrent_appends_serialize_final_positions_without_lost_history(
    pg_client,
    pg_race,
    monkeypatch,
    synthetic_provider,
    frozen_app_clock,
):
    case = await assistant_case(pg_client)
    ready = {name: asyncio.Event() for name in ("first", "second")}
    allowed = {name: asyncio.Event() for name in ready}
    gate = pg_race.checkpoint("assistant-concurrent-finalization")
    gate.start.set()
    finalization_phase(monkeypatch)
    pids, arrivals = family_witness(monkeypatch, case, gate, winner="first", finalizers=set(ready))

    async def answer(*args, **kwargs):
        name = operation.get()
        ready[name].set()
        await allowed[name].wait()
        return f"Synthetic answer {name}"

    monkeypatch.setattr(api, "_ai_chat", answer)

    async def append(name):
        return await request_as(
            pg_client,
            name,
            "POST",
            f"/families/{case.fid}/assistant/chat",
            token=case.token,
            payload={"thread_id": str(case.tid), "question": f"Question {name}"},
        )

    async def witness():
        await asyncio.gather(*(event.wait() for event in ready.values()))
        allowed["first"].set()
        await gate.arrived.wait()
        allowed["second"].set()
        try:
            await arrivals["second"].wait()
            await pg_race.assert_blocked(pids["second"], pids["first"])
        finally:
            gate.release.set()

    first, second, _ = await pg_race.run(lambda: append("first"), lambda: append("second"), witness)
    assert first.status_code == second.status_code == 200
    async with pg_race.observer() as observer:
        rows = (
            await observer.execute(
                select(AssistantMessage.position, AssistantMessage.role)
                .where(AssistantMessage.thread_id == case.tid)
                .order_by(AssistantMessage.position)
            )
        ).all()
        assert rows == list(enumerate(["user", "assistant"] * 3))
    detail = await pg_client.get(
        f"/families/{case.fid}/assistant/threads/{case.tid}", headers=_auth(case.token)
    )
    assert [message["content"] for message in detail.json()["messages"]][-4:] == [
        "Question first",
        "Synthetic answer first",
        "Question second",
        "Synthetic answer second",
    ]


@pytest.mark.parametrize("action", ["create", "rename", "delete", "chat", "stream"])
async def test_demotion_after_auth_before_family_lock_refuses_five_operations(
    pg_client,
    pg_race,
    monkeypatch,
    synthetic_provider,
    frozen_app_clock,
    action,
):
    case = await assistant_case(pg_client, manager=True)
    gate = pg_race.checkpoint("assistant-auth-then-demotion")
    gate.start.set()
    pids, arrivals = family_witness(monkeypatch, case, gate, winner="demote")
    async with pg_race.observer() as observer:
        before = (await observer.get(AssistantThread, case.tid)).title_ciphertext
    forbid_protected_work(monkeypatch)
    method, suffix, payload = {
        "create": ("POST", "threads", {"title": "new"}),
        "rename": ("PATCH", f"threads/{case.tid}", {"title": "changed"}),
        "delete": ("DELETE", f"threads/{case.tid}", None),
        "chat": ("POST", "chat", {"thread_id": str(case.tid), "question": "repeat"}),
        "stream": ("POST", "chat/stream", {"thread_id": str(case.tid), "question": "repeat"}),
    }[action]

    async def demote():
        return await request_as(
            pg_client,
            "demote",
            "PATCH",
            f"/families/{case.fid}/memberships/{case.uid}",
            token=case.manager_token,
            payload={"role": "viewer"},
        )

    async def victim():
        await gate.arrived.wait()
        return await request_as(
            pg_client,
            "victim",
            method,
            f"/families/{case.fid}/assistant/{suffix}",
            token=case.token,
            payload=payload,
        )

    async def witness():
        await gate.arrived.wait()
        try:
            await arrivals["victim"].wait()  # Auth/flag dependencies already accepted the token.
            await pg_race.assert_blocked(pids["victim"], pids["demote"])
        finally:
            gate.release.set()

    demoted, refused, _ = await pg_race.run(demote, victim, witness)
    assert demoted.status_code == 200, demoted.text
    assert refused.status_code == 404 and "data:" not in refused.text
    async with pg_race.observer() as observer:
        assert (await observer.get(AssistantThread, case.tid)).title_ciphertext == before
        assert await message_count(observer, case.tid) == 2
        assert (
            await observer.scalar(
                select(func.count())
                .select_from(AssistantThread)
                .where(AssistantThread.family_id == case.fid)
            )
            == 1
        )
    assert (await pg_client.get("/me", headers=_auth(case.token))).status_code == 200


@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_real_demotion_during_generation_blocks_buffered_and_stream_release(
    pg_client,
    pg_race,
    monkeypatch,
    synthetic_provider,
    frozen_app_clock,
    endpoint,
):
    case = await assistant_case(pg_client, manager=True)
    ready, allow_answer = asyncio.Event(), asyncio.Event()
    gate = pg_race.checkpoint("assistant-generation-demotion")
    gate.start.set()
    pids, arrivals = family_witness(monkeypatch, case, gate, winner="demote")
    original = api.acquire_family_crypto_lock

    # Ignore generation's pre-provider transactions when witnessing its later wait.
    async def generation_locks(session, fid, **kwargs):
        if operation.get() == "generation" and not allow_answer.is_set():
            return await locks.acquire_family_crypto_lock(session, fid, **kwargs)
        return await original(session, fid, **kwargs)

    for module in (api, threads):
        monkeypatch.setattr(module, "acquire_family_crypto_lock", generation_locks)

    async def answer(*args, **kwargs):
        ready.set()
        await allow_answer.wait()
        return "MUST NOT RELEASE AFTER DEMOTION"

    async def stream(*args, **kwargs):
        yield await answer(*args, **kwargs)

    monkeypatch.setattr(api, "_ai_chat", answer)
    monkeypatch.setattr(api, "_stream_answer", stream)

    async def generate():
        return await request_as(
            pg_client,
            "generation",
            "POST",
            f"/families/{case.fid}/assistant/{endpoint}",
            token=case.token,
            payload={"thread_id": str(case.tid), "question": "Generate during demotion"},
        )

    async def demote():
        await ready.wait()
        return await request_as(
            pg_client,
            "demote",
            "PATCH",
            f"/families/{case.fid}/memberships/{case.uid}",
            token=case.manager_token,
            payload={"role": "viewer"},
        )

    async def witness():
        await gate.arrived.wait()
        allow_answer.set()
        try:
            await arrivals["generation"].wait()
            await pg_race.assert_blocked(pids["generation"], pids["demote"])
        finally:
            gate.release.set()

    response, demoted, _ = await pg_race.run(generate, demote, witness)
    assert demoted.status_code == 200, demoted.text
    assert "MUST NOT RELEASE AFTER DEMOTION" not in response.text
    if endpoint == "chat":
        assert response.status_code == 404
    else:
        assert _sse_events(response.text) == [
            {
                "type": "error",
                "code": "conversation_unavailable",
                "message": threads.UNAVAILABLE_MESSAGE,
            }
        ]
    async with pg_race.observer() as observer:
        assert await message_count(observer, case.tid) == 2
    assert (await pg_client.get("/me", headers=_auth(case.token))).status_code == 200


async def test_durable_dependency_checkpoint_survives_session_loss_and_erasure_before_resume(
    pg_client,
    pg_race,
    synthetic_provider,
    frozen_app_clock,
):
    from fastapi import HTTPException

    from app.deps import CurrentUser
    from app.models.user import User
    from app.security.principal import Principal

    case = await assistant_case(pg_client, source=True)
    req = api.AssistantRequest(question="Reserved before process loss", member_id=case.mid)
    # Execute the actual preparation transaction, then discard its session without
    # entering a provider/finalizer. This is the process-loss seam, not cancellation.
    async with db.SessionLocal() as session:
        user = await session.get(User, case.uid)
        current = CurrentUser(user=user, principal=Principal.user(str(case.uid)))
        await api._chat_preflight(session, case.fid, current, req)
        await session.commit()
        query = await api.prepare_retrieval_query(req.question)
        thread = await api._resolve_chat_thread(session, case.fid, current, req)
        tid = thread.id
        await api._prepare_exchange(session, case.fid, current, req, thread, query)
    async with pg_race.observer() as observer:
        assert (await observer.get(AssistantThread, tid)).provenance_complete is True
        assert await message_count(observer, tid) == 0
        assert (
            await observer.scalar(
                select(AssistantThreadSubject.id).where(
                    AssistantThreadSubject.thread_id == tid,
                    AssistantThreadSubject.member_id == case.mid,
                )
            )
            is not None
        )
        assert (
            await observer.scalar(
                select(AssistantThreadSource.id).where(
                    AssistantThreadSource.thread_id == tid,
                    AssistantThreadSource.source_id == case.sid,
                )
            )
            is not None
        )
    async with db.SessionLocal() as session:
        await cut.cut_person(
            session,
            case.fid,
            member_id=case.mid,
            stays="placeholder",
            new_owner_user_id=None,
            via="owner",
            actor_id=str(case.uid),
            detach=False,
        )
        await session.commit()
    async with db.SessionLocal() as session:
        await sweep.sweep_person(session, case.fid, case.mid, stays="placeholder")
        await session.commit()
    # A fresh generation worker/session must re-load; it cannot save through the old object.
    async with db.SessionLocal() as session:
        user = await session.get(User, case.uid)
        current = CurrentUser(user=user, principal=Principal.user(str(case.uid)))
        with pytest.raises(HTTPException) as refused:
            await api._finish_exchange(session, case.fid, tid, current, req, "NEVER SAVE", [])
        assert refused.value.status_code == 404
    async with pg_race.observer() as observer:
        assert await observer.get(AssistantThread, tid) is None
        assert await message_count(observer, tid) == 0
        assert (
            await observer.scalar(
                select(func.count())
                .select_from(AssistantThreadSubject)
                .where(AssistantThreadSubject.thread_id == tid)
            )
            == 0
        )
        assert (
            await observer.scalar(
                select(func.count())
                .select_from(AssistantThreadSource)
                .where(AssistantThreadSource.thread_id == tid)
            )
            == 0
        )


async def test_cancelled_reservation_cannot_delete_a_successful_later_exchange(
    pg_client,
    pg_race,
    monkeypatch,
    synthetic_provider,
    frozen_app_clock,
):
    case = await assistant_case(pg_client, source=True)
    ready = asyncio.Event()

    async def answer(question, *args, **kwargs):
        if question == "Cancelled generation":
            ready.set()
            await asyncio.Event().wait()
        return "Successful later exchange"

    monkeypatch.setattr(api, "_ai_chat", answer)
    earlier = asyncio.create_task(
        request_as(
            pg_client,
            "cancelled",
            "POST",
            f"/families/{case.fid}/assistant/chat",
            token=case.token,
            payload={"member_id": str(case.mid), "question": "Cancelled generation"},
        )
    )
    try:
        async with asyncio.timeout(pg_race.watchdog_seconds):
            await ready.wait()
            async with pg_race.observer() as observer:
                tid = await observer.scalar(
                    select(AssistantThread.id).where(
                        AssistantThread.family_id == case.fid, AssistantThread.id != case.tid
                    )
                )
                assert tid is not None
                assert await message_count(observer, tid) == 0
                assert (
                    await observer.scalar(
                        select(AssistantThreadSource.id).where(
                            AssistantThreadSource.thread_id == tid,
                            AssistantThreadSource.source_id == case.sid,
                        )
                    )
                    is not None
                )
            completed = await pg_client.post(
                f"/families/{case.fid}/assistant/chat",
                headers=_auth(case.token),
                json={"thread_id": str(tid), "question": "Later generation"},
            )
            assert completed.status_code == 200, completed.text
            earlier.cancel()
            result = await asyncio.gather(earlier, return_exceptions=True)
            assert isinstance(result[0], asyncio.CancelledError)
        async with pg_race.observer() as observer:
            assert await observer.get(AssistantThread, tid) is not None
            assert await message_count(observer, tid) == 2
        detail = await pg_client.get(
            f"/families/{case.fid}/assistant/threads/{tid}", headers=_auth(case.token)
        )
        assert detail.status_code == 200
        assert [message["content"] for message in detail.json()["messages"]] == [
            "Later generation",
            "Successful later exchange",
        ]
    finally:
        if not earlier.done():
            earlier.cancel()
        await asyncio.gather(earlier, return_exceptions=True)


@pytest.mark.parametrize(
    "instant",
    [
        "2026-03-29T00:30:00Z",
        "2026-03-29T01:30:00Z",
        "2026-10-25T00:30:00Z",
        "2026-10-25T01:30:00Z",
        "2026-10-18T00:15:00+05:45",
    ],
)
async def test_native_timezone_measurement_provenance_preserves_instants_and_sent_at(
    pg_client,
    pg_race,
    synthetic_provider,
    frozen_app_clock,
    instant,
):
    case = await assistant_case(pg_client)
    expected = datetime.datetime.fromisoformat(instant.replace("Z", "+00:00"))
    assert expected < frozen_app_clock
    measured = await pg_client.post(
        f"/families/{case.fid}/measurements",
        headers=_auth(case.token),
        json={
            "member_id": str(case.mid),
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 61,
            "measured_at": instant,
        },
    )
    assert measured.status_code == 201, measured.text
    source_id = uuid.UUID(measured.json()["id"])
    answer = await pg_client.post(
        f"/families/{case.fid}/assistant/chat",
        headers=_auth(case.token),
        json={"thread_id": str(case.tid), "question": "Summarize the synthetic measurement"},
    )
    assert answer.status_code == 200, answer.text
    async with pg_race.observer() as observer:
        stored = (await observer.get(Measurement, source_id)).measured_at
        assert stored.tzinfo is not None  # Real TIMESTAMPTZ: no SQLite timezone substitution.
        assert stored.astimezone(datetime.UTC) == expected.astimezone(datetime.UTC)
        reference = (
            await observer.execute(
                select(AssistantThreadSource).where(
                    AssistantThreadSource.thread_id == case.tid,
                    AssistantThreadSource.source_kind == "measurements",
                    AssistantThreadSource.source_id == source_id,
                )
            )
        ).scalar_one()
        assert reference.family_id == case.fid and reference.member_id == case.mid
        assert (
            await observer.scalar(
                select(AssistantThreadSubject.id).where(
                    AssistantThreadSubject.thread_id == case.tid,
                    AssistantThreadSubject.member_id == case.mid,
                )
            )
            is not None
        )
        sent = list(
            await observer.scalars(
                select(AssistantMessage.sent_at).where(AssistantMessage.thread_id == case.tid)
            )
        )
        assert len(sent) == 4
        assert all(
            value.tzinfo is not None and value.astimezone(datetime.UTC) == frozen_app_clock
            for value in sent
        )
    if instant.startswith("2026-10-25"):
        local = stored.astimezone(ZoneInfo("Europe/London"))
        assert local.hour == 1
        assert local.fold == int(instant == "2026-10-25T01:30:00Z")
    if instant.startswith("2026-03-29"):
        assert stored.astimezone(ZoneInfo("Europe/London")).hour == (
            0 if instant == "2026-03-29T00:30:00Z" else 2
        )
    if "+05:45" in instant:
        assert stored.astimezone(datetime.UTC) == datetime.datetime(
            2026, 10, 17, 18, 30, tzinfo=datetime.UTC
        )
        assert stored.astimezone(ZoneInfo("Asia/Kathmandu")).hour == 0
