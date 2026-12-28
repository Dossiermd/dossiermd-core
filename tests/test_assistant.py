"""AI assistant fallbacks — verifiable without the AI microservice or Postgres.

The vector retrieval itself needs Postgres (skipped in the SQLite suite), so these
cover the graceful-degradation paths that must hold when the AI service is absent.
"""

from __future__ import annotations

from app.api.assistant import _extractive
from app.rag.embeddings import RemoteEmbedder, StubEmbedder, get_embedder
from app.rag.retrieval import RetrievedChunk
from tests.account_acceptance import valid_acceptance


def test_extractive_empty():
    msg = _extractive("anything", [])
    assert "couldn't find" in msg.lower()


def test_extractive_surfaces_sources():
    chunks = [
        RetrievedChunk(
            text="HbA1c 6.1%",
            source="Record: Lab (2025-01-02)",
            kind="record",
            source_id=__import__("uuid").uuid4(),
            distance=0.1,
        ),
    ]
    out = _extractive("a1c?", chunks)
    assert "Record: Lab" in out
    assert "HbA1c" in out
    assert "clinician" in out.lower()  # the safety reminder


def test_remote_embedder_falls_back_when_unreachable():
    # QUERY path (single text): must degrade to the stub (right dim), never raise —
    # a request shouldn't hard-fail because the AI sidecar is down.
    emb = RemoteEmbedder("http://127.0.0.1:9", dim=384, timeout=0.2)
    vec = emb.embed("hello")
    assert len(vec) == 384


def test_remote_embedder_refuses_to_index_stub_vectors():
    # INDEX path (batch): must RAISE so the ARQ job fails visibly — silently storing
    # stub vectors would permanently poison the vector store.
    import pytest

    from app.rag.embeddings import EmbeddingUnavailable

    emb = RemoteEmbedder("http://127.0.0.1:9", dim=384, timeout=0.2)
    with pytest.raises(EmbeddingUnavailable):
        emb.embed_many(["a", "b"])
    assert emb.embed_many([]) == []  # empty batch is a no-op, not a failure


def test_get_embedder_stub_when_no_service(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("DM_EMBEDDING_BACKEND", "local-stub")
    monkeypatch.setenv("DM_AI_SERVICE_URL", "")
    get_settings.cache_clear()
    try:
        assert isinstance(get_embedder(), StubEmbedder)
    finally:
        get_settings.cache_clear()


def test_get_embedder_remote_when_configured(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("DM_EMBEDDING_BACKEND", "remote")
    monkeypatch.setenv("DM_AI_SERVICE_URL", "http://127.0.0.1:8001")
    get_settings.cache_clear()
    try:
        assert isinstance(get_embedder(), RemoteEmbedder)
    finally:
        get_settings.cache_clear()


def test_phi_paths_fail_closed_on_a_host_that_cannot_be_resolved(monkeypatch):
    """An AI host we cannot prove is in-deployment counts as external: with external AI off,
    embeddings, the LLM second reader, the voice LLM tier and vision OCR all stay local."""
    import socket

    from app.api import voice
    from app.config import get_settings
    from app.services import documents, extract_llm

    def _unresolvable(*_a, **_kw):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", _unresolvable)
    monkeypatch.setenv("DM_EMBEDDING_BACKEND", "remote")
    monkeypatch.setenv("DM_AI_SERVICE_URL", "http://ai-sidecar.example:8001")
    monkeypatch.setenv("DM_AI_EXTERNAL_ENABLED", "false")
    monkeypatch.setenv("DM_AI_OCR_MODEL", "some-vlm")
    get_settings.cache_clear()
    try:
        assert isinstance(get_embedder(), StubEmbedder)
        assert extract_llm.llm_second_read_enabled() is False
        assert voice._llm_egress_ok() is False
        assert documents.vision_ocr_available() is False
    finally:
        get_settings.cache_clear()


# --- persisted conversations (thread CRUD; no Postgres needed) -----------------------------

import pytest  # noqa: E402


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit, self_id


@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize("existing", [False, True])
async def test_chat_embeds_before_decryption_and_thread_writes(
    client, monkeypatch, endpoint, existing
):
    import uuid
    from contextlib import asynccontextmanager

    from sqlalchemy import func, select

    import app.api.assistant as assistant
    import app.rag.retrieval as retrieval
    import app.rag.structured as structured
    from app import db
    from app.models.assistant import AssistantThread

    token, unit, member = await _ctx(client, "embed-order@example.com")
    from app.models.record import RecordType
    from app.security.principal import Principal
    from app.services.records import create_record

    async with db.SessionLocal() as session:
        await create_record(
            session,
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            record_type=RecordType.allergy,
            title="Synthetic allergy",
            principal=Principal.worker("crypto-write-test"),
        )
        await session.commit()
    thread_id = None
    if existing:
        response = await client.post(
            f"/families/{unit}/assistant/threads",
            headers=_auth(token),
            json={"title": "Synthetic", "member_id": member},
        )
        assert response.status_code == 201
        thread_id = response.json()["id"]
    opens = []
    real_open = assistant.open_family_cipher

    @asynccontextmanager
    async def observed_open(*args, **kwargs):
        opens.append(kwargs["reason"])
        async with real_open(*args, **kwargs) as cipher:
            yield cipher

    for module in (assistant, retrieval, structured):
        monkeypatch.setattr(module, "open_family_cipher", observed_open)
    embeds = []
    real_embed = StubEmbedder.aembed

    async def embed(self, text):
        assert opens == []
        async with db.SessionLocal() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(AssistantThread)
                .where(AssistantThread.family_id == uuid.UUID(unit))
            )
        assert count == int(existing)
        embeds.append(text)
        return await real_embed(self, text)

    monkeypatch.setattr(StubEmbedder, "aembed", embed)

    async def model(*args, **kwargs):
        assert not kwargs["session"].in_transaction()
        return "Synthetic answer"

    async def stream(*args, **kwargs):
        assert not kwargs["session"].in_transaction()
        yield "Synthetic answer"

    monkeypatch.setattr(assistant, "_ai_chat", model)
    monkeypatch.setattr(assistant, "_stream_answer", stream)
    response = await client.post(
        f"/families/{unit}/assistant/{endpoint}",
        headers=_auth(token),
        json={"question": "Synthetic question", "member_id": member, "thread_id": thread_id},
    )
    assert response.status_code == 200, response.text
    assert "Synthetic answer" in response.text
    assert embeds == ["Synthetic question"]


@pytest.mark.asyncio
async def test_assistant_thread_crud(client):
    token, unit, me = await _ctx(client, "thread@example.com")

    created = await client.post(
        f"/families/{unit}/assistant/threads",
        json={"title": "My questions", "member_id": me},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    tid = created.json()["id"]
    assert created.json()["title"] == "My questions"
    assert created.json()["member_id"] == me

    listed = await client.get(f"/families/{unit}/assistant/threads", headers=_auth(token))
    assert listed.status_code == 200
    assert any(t["id"] == tid and t["title"] == "My questions" for t in listed.json())

    detail = await client.get(f"/families/{unit}/assistant/threads/{tid}", headers=_auth(token))
    assert detail.status_code == 200
    assert detail.json()["messages"] == []

    renamed = await client.patch(
        f"/families/{unit}/assistant/threads/{tid}",
        json={"title": "Renamed"},
        headers=_auth(token),
    )
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Renamed"

    gone = await client.delete(f"/families/{unit}/assistant/threads/{tid}", headers=_auth(token))
    assert gone.status_code == 204
    after = await client.get(f"/families/{unit}/assistant/threads", headers=_auth(token))
    assert all(t["id"] != tid for t in after.json())


@pytest.mark.asyncio
async def test_assistant_thread_isolation(client):
    a_token, a_unit, _ = await _ctx(client, "owner-a@example.com")
    b_token, _, _ = await _ctx(client, "owner-b@example.com")
    created = await client.post(
        f"/families/{a_unit}/assistant/threads",
        json={"title": "private"},
        headers=_auth(a_token),
    )
    tid = created.json()["id"]
    # B is not a member of A's family — must not reach A's thread.
    leaked = await client.get(f"/families/{a_unit}/assistant/threads/{tid}", headers=_auth(b_token))
    assert leaked.status_code in (403, 404)


@pytest.mark.asyncio
async def test_chat_grounds_in_structured_snapshot(client, monkeypatch):
    """Tier-A: even with NO vector hits, the chat answer is grounded in the person's structured
    health data (here, a medication) via the snapshot pre-pass."""
    import app.api.assistant as assistant_api

    async def _no_vectors(*args, **kwargs):
        return []

    monkeypatch.setattr(assistant_api, "retrieve_prepared", _no_vectors)

    token, unit, me = await _ctx(client, "snapshot@example.com")
    add = await client.post(
        f"/families/{unit}/supplements",
        json={
            "member_id": me,
            "kind": "medication",
            "name": "Metformin",
            "dose": 500,
            "dose_unit": "mg",
            "frequency": "daily",
        },
        headers=_auth(token),
    )
    assert add.status_code == 201, add.text

    chat = await client.post(
        f"/families/{unit}/assistant/chat",
        json={"question": "What medications am I taking?"},
        headers=_auth(token),
    )
    assert chat.status_code == 200, chat.text
    body = chat.json()
    assert "Metformin" in body["answer"]
    assert body["used_context"] is True
    assert any(c["kind"] == "medication" for c in body["citations"])


def _sse_events(body: str) -> list[dict]:
    import json

    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize("existing_thread", [False, True])
async def test_chat_rejects_explicit_pending_person_without_persisting(
    client, endpoint, existing_thread
):
    from sqlalchemy import select

    from app import db
    from app.models.assistant import AssistantMessage, AssistantThread
    from app.models.family import FamilyMember

    token, unit, me = await _ctx(client, "pending-chat@example.com")
    payload = {"question": "How am I doing?", "member_id": me}
    thread_ids = []
    if existing_thread:
        created = await client.post(
            f"/families/{unit}/assistant/threads",
            json={"member_id": me, "title": "My questions"},
            headers=_auth(token),
        )
        assert created.status_code == 201, created.text
        payload["thread_id"] = created.json()["id"]
        thread_ids = [uuid.UUID(created.json()["id"])]
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(me))
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()

    response = await client.post(
        f"/families/{unit}/assistant/{endpoint}", json=payload, headers=_auth(token)
    )
    async with db.SessionLocal() as session:
        assert list((await session.scalars(select(AssistantThread.id))).all()) == thread_ids
        assert list((await session.scalars(select(AssistantMessage.id))).all()) == []
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "conversation not found"


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize("fails_in", ["_prepare_exchange", "_persist_exchange"])
async def test_a_failed_answer_keeps_the_log_of_every_key_use(
    client, monkeypatch, endpoint, fails_in
):
    from fastapi import HTTPException
    from sqlalchemy import select

    from app import db
    from app.api import assistant
    from app.models.audit import AuditAction, AuditLog

    token, unit, _ = await _ctx(client, "chat-key-log@example.com")
    real = getattr(assistant, fails_in)
    opened = []

    async def then_fail(session, *args, **kwargs):
        await real(session, *args, **kwargs)
        opened.extend(entry[1] for entry in session.info["mm_key_unwrap_agg"].values())
        raise HTTPException(409, "refused")

    async def key_uses() -> dict[uuid.UUID, int]:
        async with db.SessionLocal() as session:
            rows = await session.execute(
                select(AuditLog.id, AuditLog.reason).where(
                    AuditLog.family_id == uuid.UUID(unit),
                    AuditLog.action == AuditAction.key_unwrap,
                )
            )
            return {row.id: int(row.reason.split()[0]) for row in rows}

    before = await key_uses()
    monkeypatch.setattr(assistant, fails_in, then_fail)
    response = await client.post(
        f"/families/{unit}/assistant/{endpoint}",
        json={"question": "How am I doing?"},
        headers=_auth(token),
    )
    assert response.status_code == (200 if endpoint == "chat/stream" else 409), response.text
    assert opened and opened[0] >= 1
    kept = [count for row, count in (await key_uses()).items() if row not in before]
    assert opened[0] in kept


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize("existing_thread", [False, True])
async def test_chat_with_active_person_persists_exchange(client, endpoint, existing_thread):
    token, unit, me = await _ctx(client, "active-chat@example.com")
    payload = {"question": "How am I doing?", "member_id": me}
    if existing_thread:
        created = await client.post(
            f"/families/{unit}/assistant/threads",
            json={"member_id": me},
            headers=_auth(token),
        )
        assert created.status_code == 201, created.text
        payload["thread_id"] = created.json()["id"]

    response = await client.post(
        f"/families/{unit}/assistant/{endpoint}", json=payload, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    if endpoint == "chat":
        tid = response.json()["thread_id"]
    else:
        events = _sse_events(response.text)
        assert not any(e["type"] == "error" for e in events), response.text
        done = [e for e in events if e["type"] == "done"]
        assert len(done) == 1, response.text
        tid = done[0]["thread_id"]
    if existing_thread:
        assert tid == payload["thread_id"]
    detail = await client.get(f"/families/{unit}/assistant/threads/{tid}", headers=_auth(token))
    assert detail.status_code == 200, detail.text
    assert detail.json()["member_id"] == me
    assert [m["role"] for m in detail.json()["messages"]] == ["user", "assistant"]
    assert detail.json()["messages"][0]["content"] == payload["question"]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_chat_addressed_only_by_thread_refuses_pending_person_exchange(client, endpoint):
    from app import db
    from app.models.family import FamilyMember

    token, unit, me = await _ctx(client, "thread-only-chat@example.com")
    created = await client.post(
        f"/families/{unit}/assistant/threads", json={"member_id": me}, headers=_auth(token)
    )
    assert created.status_code == 201, created.text
    tid = created.json()["id"]
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(me))
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()

    response = await client.post(
        f"/families/{unit}/assistant/{endpoint}",
        json={"question": "How am I doing?", "thread_id": tid},
        headers=_auth(token),
    )
    assert response.status_code == 404, response.text
    detail = await client.get(f"/families/{unit}/assistant/threads/{tid}", headers=_auth(token))
    assert detail.status_code == 404, detail.text
    from sqlalchemy import select

    from app.models.assistant import AssistantMessage

    async with db.SessionLocal() as session:
        assert list(await session.scalars(select(AssistantMessage.id))) == []


@pytest.mark.asyncio
async def test_a_stream_that_fails_mid_answer_leaves_no_thread(client, monkeypatch):
    """A stream that dies before an answer is saved (Stop, dropped connection, LLM error)
    must not leave an empty "New conversation" in History — the thread is created only when
    the exchange is persisted."""
    import app.api.assistant as assistant_api

    async def _broken(*args, **kwargs):
        yield "Partial"
        raise RuntimeError("upstream dropped")

    monkeypatch.setattr(assistant_api, "_stream_answer", _broken)

    token, unit, _me = await _ctx(client, "stream-fail@example.com")
    resp = await client.post(
        f"/families/{unit}/assistant/chat/stream",
        json={"question": "How am I doing?"},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    assert any(e["type"] == "error" for e in _sse_events(resp.text))

    listed = await client.get(f"/families/{unit}/assistant/threads", headers=_auth(token))
    assert listed.status_code == 200
    assert listed.json() == []


@pytest.mark.asyncio
async def test_a_completed_stream_creates_exactly_one_thread(client, monkeypatch):
    import app.api.assistant as assistant_api

    async def _ok(*args, **kwargs):
        yield "Hello "
        yield "there"

    monkeypatch.setattr(assistant_api, "_stream_answer", _ok)

    token, unit, _me = await _ctx(client, "stream-ok@example.com")
    resp = await client.post(
        f"/families/{unit}/assistant/chat/stream",
        json={"question": "How am I doing?"},
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    done = [e for e in _sse_events(resp.text) if e["type"] == "done"]
    assert len(done) == 1, resp.text
    tid = done[0]["thread_id"]

    listed = (await client.get(f"/families/{unit}/assistant/threads", headers=_auth(token))).json()
    assert [t["id"] for t in listed] == [tid]
    assert listed[0]["message_count"] == 2


@pytest.mark.asyncio
async def test_an_untitled_legacy_thread_is_unavailable_without_adoption(client):
    """Before the fix, a failed stream committed a thread with an EMPTY title blob. Those rows
    are still in existing databases; decrypting b"" raised, so ONE of them 500'd the whole
    History list (and its detail view)."""
    import app.db as _db
    from app.models.assistant import AssistantThread

    token, unit, me = await _ctx(client, "orphan@example.com")
    async with _db.SessionLocal() as session:
        me_row = (await client.get("/me", headers=_auth(token))).json()
        orphan = AssistantThread(
            family_id=uuid.UUID(unit),
            created_by=uuid.UUID(me_row["id"]),
            member_id=uuid.UUID(me),
            title_ciphertext=b"",
        )
        session.add(orphan)
        await session.commit()
        tid = str(orphan.id)

    listed = await client.get(f"/families/{unit}/assistant/threads", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    assert listed.json() == []
    detail = await client.get(f"/families/{unit}/assistant/threads/{tid}", headers=_auth(token))
    assert detail.status_code == 404, detail.text


# --- structured snapshot: the diary domains (sleep / workouts / nutrition) -----------------
#
# These call `gather_structured_context` directly (the chat endpoint's own pre-pass) so the
# assertions are about the snapshot itself, not the answer wording.

import datetime  # noqa: E402
import uuid  # noqa: E402


async def _snapshot(client, token: str, unit: str):
    import app.db as _db
    from app.rag.structured import gather_structured_context
    from app.security.principal import Principal

    me = (await client.get("/me", headers=_auth(token))).json()
    async with _db.SessionLocal() as session:
        return await gather_structured_context(
            session,
            uuid.UUID(unit),
            Principal.user(me["id"]),
            user_id=uuid.UUID(me["id"]),
        )


def _texts(chunks) -> str:
    return " || ".join(c.text for c in chunks)


@pytest.mark.asyncio
async def test_snapshot_includes_sleep_workouts_and_nutrition(client, frozen_app_clock):
    token, unit, me = await _ctx(client, "diary@example.com")
    today = frozen_app_clock.date()

    for i in range(3):
        resp = await client.post(
            f"/families/{unit}/sleep-entries",
            json={
                "member_id": me,
                "night_of": (today - datetime.timedelta(days=i)).isoformat(),
                "duration_min": 420 + i * 30,
                "quality": 4,
            },
            headers=_auth(token),
        )
        assert resp.status_code == 201, resp.text

    resp = await client.post(
        f"/families/{unit}/workout-sessions",
        json={
            "member_id": me,
            "performed_on": (today - datetime.timedelta(days=1)).isoformat(),
            "activity_type": "running",
            "title": "Tempo run",
            "duration_min": 45,
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text

    resp = await client.post(
        f"/families/{unit}/food-entries",
        json={
            "member_id": me,
            "logged_on": today.isoformat(),
            "meal": "breakfast",
            "name": "Porridge",
            "nutrients": {"calories": 350, "protein_g": 12, "carbs_g": 60, "fat_g": 7},
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text

    chunks = await _snapshot(client, token, unit)
    kinds = {c.kind for c in chunks}
    assert {"sleep", "workout", "nutrition"} <= kinds
    blob = _texts(chunks)
    assert "7h00m" in blob  # 420 min, the oldest of the three nights
    assert "quality 4/5" in blob
    assert "Tempo run" in blob and "running" in blob
    assert "45 min" in blob
    assert "350 kcal" in blob  # a DAILY total, not a per-food row
    assert "Porridge" not in blob  # individual foods are aggregated away


@pytest.mark.asyncio
async def test_snapshot_holds_the_text_cap_under_heavy_logging(client, frozen_app_clock):
    """Far more rows than the snapshot allows must not grow a chunk past _MAX_TEXT."""
    from app.rag.structured import _MAX_TEXT

    token, unit, me = await _ctx(client, "heavy@example.com")
    today = frozen_app_clock.date()

    for i in range(30):  # 30 nights + 30 sessions — both windows/caps are narrower
        day = (today - datetime.timedelta(days=i)).isoformat()
        assert (
            await client.post(
                f"/families/{unit}/sleep-entries",
                json={"member_id": me, "night_of": day, "duration_min": 400 + i, "quality": 3},
                headers=_auth(token),
            )
        ).status_code == 201
        assert (
            await client.post(
                f"/families/{unit}/workout-sessions",
                json={
                    "member_id": me,
                    "performed_on": day,
                    "activity_type": "strength_training",
                    "title": f"Session number {i} with a deliberately long title",
                    "duration_min": 60,
                },
                headers=_auth(token),
            )
        ).status_code == 201
    for i in range(40):  # ~6 foods a day across the nutrition window
        assert (
            await client.post(
                f"/families/{unit}/food-entries",
                json={
                    "member_id": me,
                    "logged_on": (today - datetime.timedelta(days=i % 7)).isoformat(),
                    "meal": "snack",
                    "name": f"Food {i}",
                    "nutrients": {"calories": 100, "protein_g": 5, "carbs_g": 10, "fat_g": 3},
                },
                headers=_auth(token),
            )
        ).status_code == 201

    chunks = await _snapshot(client, token, unit)
    assert {"sleep", "workout", "nutrition"} <= {c.kind for c in chunks}
    for c in chunks:
        assert len(c.text) <= _MAX_TEXT, f"{c.kind} chunk overflowed: {len(c.text)}"


@pytest.mark.asyncio
async def test_snapshot_excludes_tier2_rows(client):
    """`exclude_from_processing` holds on every egress — including this one."""
    token, unit, me = await _ctx(client, "tier2@example.com")

    for private, name in ((False, "Visiblatide"), (True, "Secretamine")):
        resp = await client.post(
            f"/families/{unit}/supplements",
            json={
                "member_id": me,
                "kind": "medication",
                "name": name,
                "frequency": "daily",
                "exclude_from_processing": private,
            },
            headers=_auth(token),
        )
        assert resp.status_code == 201, resp.text
    resp = await client.post(
        f"/families/{unit}/records",
        json={
            "member_id": me,
            "record_type": "allergy",
            "title": "Secretpollen",
            "exclude_from_processing": True,
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text

    blob = _texts(await _snapshot(client, token, unit))
    assert "Visiblatide" in blob
    assert "Secretamine" not in blob
    assert "Secretpollen" not in blob


@pytest.mark.asyncio
async def test_snapshot_excludes_vaccinations_linked_to_private_records(client, monkeypatch):
    from app.rag import structured

    token, unit, member = await _ctx(client, "private-vaccination@example.com")
    event_ids = {}
    for private, title in ((False, "Public vaccination"), (True, "Private vaccination")):
        record = await client.post(
            f"/families/{unit}/records",
            json={
                "member_id": member,
                "record_type": "immunization",
                "title": "Synthetic immunization record",
                "exclude_from_processing": private,
            },
            headers=_auth(token),
        )
        assert record.status_code == 201, record.text
        event = await client.post(
            f"/families/{unit}/events",
            json={
                "member_id": member,
                "record_id": record.json()["id"],
                "event_type": "vaccination",
                "title": title,
                "scheduled_for": (
                    datetime.date.today() + datetime.timedelta(days=int(private))
                ).isoformat(),
            },
            headers=_auth(token),
        )
        assert event.status_code == 201, event.text
        event_ids[private] = event.json()["id"]
    # The newer private event must be removed in SQL before the snapshot's row cap.
    monkeypatch.setattr(structured, "_PER_DOMAIN", 1)
    blob = _texts(await _snapshot(client, token, unit))
    assert "Public vaccination" in blob
    assert "Private vaccination" not in blob
    session_events = await client.get(f"/families/{unit}/events", headers=_auth(token))
    assert session_events.status_code == 200, session_events.text
    assert {e["id"] for e in session_events.json()} == set(event_ids.values())


@pytest.mark.asyncio
async def test_snapshot_never_includes_the_journal(client, frozen_app_clock):
    """Regression guard: journal entries never ride a report/share or the assistant index."""
    token, unit, me = await _ctx(client, "journal-snap@example.com")
    today = frozen_app_clock.date()

    resp = await client.put(
        f"/families/{unit}/journal-entries",
        json={
            "member_id": me,
            "entry_date": today.isoformat(),
            "text": "Diarysecretphrase — how I actually felt today.",
            "mood": 2,
            "tags": ["diarysecrettag"],
        },
        headers=_auth(token),
    )
    assert resp.status_code == 200, resp.text
    # A sleep entry's own free-text night journal is equally excluded.
    resp = await client.post(
        f"/families/{unit}/sleep-entries",
        json={
            "member_id": me,
            "night_of": today.isoformat(),
            "duration_min": 400,
            "quality": 3,
            "journal": "Nightsecretphrase",
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text

    chunks = await _snapshot(client, token, unit)
    blob = _texts(chunks)
    assert "sleep" in {c.kind for c in chunks}  # the numbers DID make it in
    assert "journal" not in {c.kind for c in chunks}
    assert "Diarysecretphrase" not in blob
    assert "diarysecrettag" not in blob
    assert "Nightsecretphrase" not in blob


@pytest.mark.asyncio
async def test_snapshot_degrades_when_domains_are_absent(client):
    """No data at all → no chunks; one domain → that domain only, no empty headings."""
    token, unit, me = await _ctx(client, "sparse@example.com")
    assert await _snapshot(client, token, unit) == []

    resp = await client.post(
        f"/families/{unit}/sleep-entries",
        json={"member_id": me, "night_of": datetime.date.today().isoformat(), "quality": 5},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text

    chunks = await _snapshot(client, token, unit)
    assert [c.kind for c in chunks] == ["sleep"]
    blob = _texts(chunks)
    assert "quality 5/5" in blob
    assert "Recent workouts" not in blob
    assert "Recent nutrition" not in blob


@pytest.mark.asyncio
async def test_lab_panels_reach_the_model_oldest_first(client):
    """A falling HbA1c must not read as a rising list.

    The assistant told a type 2 diabetic his control was "worsening" while his HbA1c had
    fallen 8.4 → 6.8 over a year: the snapshot emitted panels newest-first and nothing said
    so, so reading top-to-bottom reported the fall as a rise. Five quarterly draws must all
    arrive, oldest-first, cited by the panel's own name.
    """
    token, unit, me = await _ctx(client, "labs-order@example.com")

    for collected_on, a1c in [
        ("2025-09-20", 8.4),
        ("2025-12-20", 8.0),
        ("2026-03-21", 7.6),
        ("2026-06-21", 7.1),
        ("2026-09-19", 6.8),
    ]:
        resp = await client.post(
            f"/families/{unit}/lab-panels",
            json={
                "member_id": me,
                "panel_type": "metabolic",
                "panel_name": "Diabetes review",
                "collected_on": collected_on,
                "results": [{"analyte": "hba1c", "value": a1c, "unit": "%"}],
            },
            headers=_auth(token),
        )
        assert resp.status_code == 201, resp.text

    chunks = await _snapshot(client, token, unit)
    panels = [c for c in chunks if c.kind == "lab_panel"]

    # All five are carried, not three.
    assert len(panels) == 5
    # They are emitted oldest-first, so reading positionally gives the true direction.
    assert [c.text.split("(")[1][:10] for c in panels] == [
        "2025-09-20",
        "2025-12-20",
        "2026-03-21",
        "2026-06-21",
        "2026-09-19",
    ]
    # The citation names the panel, not the Tier-0 catalog key.
    assert all("Diabetes review" in c.source for c in panels)
    assert not any("metabolic" in c.source for c in panels)
    # A per-analyte series exists and states values, never a direction adjective.
    trend = next(c for c in chunks if c.kind == "lab_trend")
    assert "HbA1c" in trend.text and "8.4" in trend.text and "6.8" in trend.text
    assert trend.text.index("8.4") < trend.text.index("6.8")
    for word in ("improving", "worsening", "increasing", "decreasing"):
        assert word not in trend.text.lower()


@pytest.mark.asyncio
async def test_every_carried_panel_keeps_all_its_analytes(client):
    """The result budget is sized for the panel cap, not left behind at the old one.

    `panel_results` fetches one bounded batch across all carried panels with no ordering, so
    if the budget is smaller than panels × analytes the surplus rows are dropped arbitrarily —
    a panel renders "no results" and the trend it should have fed loses its oldest points,
    which is the very harm this guards against."""
    token, unit, me = await _ctx(client, "labs-budget@example.com")
    analytes = ["hba1c"] + [f"marker{i:02d}" for i in range(10)]  # 11 per panel

    for month in range(1, 7):  # six panels = the full cap; 66 results in all
        resp = await client.post(
            f"/families/{unit}/lab-panels",
            json={
                "member_id": me,
                "panel_type": "metabolic",
                "panel_name": "Diabetes review",
                "collected_on": f"2026-0{month}-10",
                "results": [
                    {"analyte": a, "value": 1.0, "unit": "mg", "ref_high": 10.0} for a in analytes
                ],
            },
            headers=_auth(token),
        )
        assert resp.status_code == 201, resp.text

    chunks = await _snapshot(client, token, unit)
    panels = [c for c in chunks if c.kind == "lab_panel"]
    assert len(panels) == 6
    for chunk in panels:
        missing = [a for a in analytes if a not in chunk.text]
        assert not missing, f"{chunk.source} lost {missing}"
    # …and every analyte therefore trends across all six draws.
    trends = [c for c in chunks if c.kind == "lab_trend"]
    assert len(trends) == 11
    assert all(t.text.count("2026-0") == 6 for t in trends)
