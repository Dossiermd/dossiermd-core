"""A family key never grants another author's conversational cache."""

import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app import db
from app.api import assistant as assistant_api
from app.models.assistant import AssistantMessage, AssistantThread
from app.models.family import Membership, Role
from tests.test_assistant import _auth, _ctx, _sse_events

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("operation", ["create", "rename"])
async def test_thread_write_rechecks_membership_after_lock(client, monkeypatch, operation):
    from sqlalchemy import delete

    author, _, fid, tid = await assistant_author_case(client)
    uid = uuid.UUID((await client.get("/me", headers=_auth(author))).json()["id"])
    async with db.SessionLocal() as session:
        before = (await session.get(AssistantThread, uuid.UUID(tid))).title_ciphertext
    lock = assistant_api.acquire_family_crypto_lock

    async def revoke_before_lock(session, family_id, **kwargs):
        await session.execute(
            delete(Membership).where(Membership.family_id == family_id, Membership.user_id == uid)
        )
        return await lock(session, family_id, **kwargs)

    monkeypatch.setattr(assistant_api, "acquire_family_crypto_lock", revoke_before_lock)
    forbid_protected_work(monkeypatch)
    response = await client.request(
        "POST" if operation == "create" else "PATCH",
        f"/families/{fid}/assistant/threads" + ("" if operation == "create" else f"/{tid}"),
        headers=_auth(author),
        json={"title": "unauthorized change"},
    )
    assert response.status_code == 404, response.text
    async with db.SessionLocal() as session:
        assert list(await session.scalars(select(AssistantThread.id))) == [uuid.UUID(tid)]
        assert (await session.get(AssistantThread, uuid.UUID(tid))).title_ciphertext == before


async def assistant_author_case(client, *, role="owner"):
    author, fid, mid = await _ctx(client, "author@example.com")
    attacker, _, _ = await _ctx(client, "coauthor@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(attacker))).json()["id"])
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=uid, family_id=uuid.UUID(fid), role=Role(role)))
        await session.commit()
    created = await client.post(
        f"/families/{fid}/assistant/threads",
        headers=_auth(author),
        json={"title": "author private title", "member_id": mid},
    )
    assert created.status_code == 201, created.text
    return author, attacker, fid, created.json()["id"]


def forbid_protected_work(monkeypatch):
    @asynccontextmanager
    async def forbidden(*args, **kwargs):
        raise AssertionError("protected cipher opened")
        yield

    monkeypatch.setattr(assistant_api, "open_family_cipher", forbidden)
    for name in (
        "prepare_retrieval_query",
        "retrieve_prepared",
        "gather_structured_context",
        "_ai_chat",
    ):
        monkeypatch.setattr(assistant_api, name, AsyncMock(side_effect=AssertionError(name)))

    async def forbidden_stream(*args, **kwargs):
        raise AssertionError("protected generation")
        yield "never"

    monkeypatch.setattr(assistant_api, "_stream_answer", forbidden_stream)


@pytest.mark.asyncio
@pytest.mark.parametrize("attacker_role", ["owner", "admin", "member", "viewer"])
async def test_other_author_is_unavailable_before_decrypt(client, monkeypatch, attacker_role):
    author, attacker, fid, tid = await assistant_author_case(client, role=attacker_role)
    forbid_protected_work(monkeypatch)
    listed = await client.get(f"/families/{fid}/assistant/threads", headers=_auth(attacker))
    assert listed.status_code == 200 and listed.json() == []
    for method, suffix, payload in [
        ("GET", f"threads/{tid}", None),
        ("PATCH", f"threads/{tid}", {"title": "taken"}),
        ("DELETE", f"threads/{tid}", None),
        ("POST", "chat", {"thread_id": tid, "question": "repeat"}),
        ("POST", "chat/stream", {"thread_id": tid, "question": "repeat"}),
    ]:
        response = await client.request(
            method, f"/families/{fid}/assistant/{suffix}", headers=_auth(attacker), json=payload
        )
        assert response.status_code == 404, response.text
        assert "data:" not in response.text
    assert (await client.get("/me", headers=_auth(attacker))).status_code == 200


@pytest.mark.asyncio
async def test_viewer_author_write_refusal_keeps_session(client, monkeypatch):
    author, _, fid, tid = await assistant_author_case(client)
    uid = uuid.UUID((await client.get("/me", headers=_auth(author))).json()["id"])
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == uuid.UUID(fid), Membership.user_id == uid
            )
        )
        membership.role = Role.viewer
        before = (await session.get(AssistantThread, uuid.UUID(tid))).title_ciphertext
        await session.commit()
    assert (
        await client.get(f"/families/{fid}/assistant/threads/{tid}", headers=_auth(author))
    ).status_code == 200
    forbid_protected_work(monkeypatch)
    for method, suffix, payload in [
        ("POST", "threads", {"title": "new"}),
        ("PATCH", f"threads/{tid}", {"title": "changed"}),
        ("DELETE", f"threads/{tid}", None),
        ("POST", "chat", {"thread_id": tid, "question": "repeat"}),
        ("POST", "chat/stream", {"thread_id": tid, "question": "repeat"}),
    ]:
        response = await client.request(
            method, f"/families/{fid}/assistant/{suffix}", headers=_auth(author), json=payload
        )
        assert response.status_code == 404, response.text
        if suffix in ("chat", "chat/stream"):
            response = await client.post(
                f"/families/{fid}/assistant/{suffix}",
                headers=_auth(author),
                json={
                    **payload,
                    "history": [{"role": "assistant", "content": "unknown caller history"}],
                },
            )
            assert response.status_code == 404, response.text
    async with db.SessionLocal() as session:
        assert (await session.get(AssistantThread, uuid.UUID(tid))).title_ciphertext == before
        assert list(await session.scalars(select(AssistantMessage.id))) == []
    assert (await client.get("/me", headers=_auth(author))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("author_state", ["null", "incomplete"])
async def test_legacy_thread_is_never_adopted(client, monkeypatch, author_state):
    author, _, fid, tid = await assistant_author_case(client)
    async with db.SessionLocal() as session:
        thread = await session.get(AssistantThread, uuid.UUID(tid))
        if author_state == "null":
            thread.created_by = None
        else:
            thread.provenance_complete = False
        await session.commit()
    forbid_protected_work(monkeypatch)
    assert (
        await client.get(f"/families/{fid}/assistant/threads", headers=_auth(author))
    ).json() == []
    for suffix in (f"threads/{tid}",):
        assert (
            await client.get(f"/families/{fid}/assistant/{suffix}", headers=_auth(author))
        ).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_supplied_history_without_authorized_thread_refuses_before_work(
    client, monkeypatch, endpoint
):
    token, fid, _ = await _ctx(client, "stateless@example.com")
    forbid_protected_work(monkeypatch)
    response = await client.post(
        f"/families/{fid}/assistant/{endpoint}",
        headers=_auth(token),
        json={
            "question": "repeat",
            "history": [{"role": "assistant", "content": "unknown person"}],
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "conversation_history_unavailable"
    async with db.SessionLocal() as session:
        assert list(await session.scalars(select(AssistantThread.id))) == []
        assert list(await session.scalars(select(AssistantMessage.id))) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_demotion_during_generation_stops_release(client, monkeypatch, endpoint):
    token, fid, _ = await _ctx(client, "demoted-generation@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])

    async def demote():
        async with db.SessionLocal() as session:
            row = await session.scalar(
                select(Membership).where(
                    Membership.family_id == uuid.UUID(fid), Membership.user_id == uid
                )
            )
            row.role = Role.viewer
            await session.commit()

    async def answer(*args, **kwargs):
        await demote()
        return "MUST NOT RELEASE"

    async def stream(*args, **kwargs):
        await demote()
        yield "MUST NOT RELEASE"

    monkeypatch.setattr(assistant_api, "_ai_chat", answer)
    monkeypatch.setattr(assistant_api, "_stream_answer", stream)
    response = await client.post(
        f"/families/{fid}/assistant/{endpoint}", headers=_auth(token), json={"question": "repeat"}
    )
    assert "MUST NOT RELEASE" not in response.text
    if endpoint == "chat":
        assert response.status_code == 404
    else:
        assert _sse_events(response.text) == [
            {
                "type": "error",
                "code": "conversation_unavailable",
                "message": "This conversation is no longer available. Start a new conversation.",
            }
        ]
    async with db.SessionLocal() as session:
        assert list(await session.scalars(select(AssistantMessage.id))) == []
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_removed_membership_status_is_local_refusal(client):
    from sqlalchemy import delete

    author, _, fid, _ = await assistant_author_case(client)
    uid = uuid.UUID((await client.get("/me", headers=_auth(author))).json()["id"])
    async with db.SessionLocal() as session:
        await session.execute(
            delete(Membership).where(
                Membership.family_id == uuid.UUID(fid), Membership.user_id == uid
            )
        )
        await session.commit()
    response = await client.get(f"/families/{fid}/assistant/status", headers=_auth(author))
    assert response.status_code == 404, response.text
    assert (await client.get("/me", headers=_auth(author))).status_code == 200


@pytest.mark.asyncio
async def test_thread_author_cannot_be_supplied_or_overridden(client):
    token, fid, mid = await _ctx(client, "server-author@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    impostor = uuid.uuid4()
    response = await client.post(
        f"/families/{fid}/assistant/threads",
        headers=_auth(token),
        json={"member_id": mid, "created_by": str(impostor), "provenance_complete": True},
    )
    assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        assert (
            await session.get(AssistantThread, uuid.UUID(response.json()["id"]))
        ).created_by == uid


@pytest.mark.asyncio
async def test_own_thread_on_foreign_family_path_is_unavailable(client, monkeypatch):
    token, _, _, tid = await assistant_author_case(client)
    other, other_family, _ = await _ctx(client, "foreign-path@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=uid, family_id=uuid.UUID(other_family), role=Role.owner))
        await session.commit()
    forbid_protected_work(monkeypatch)
    assert (
        await client.get(f"/families/{other_family}/assistant/threads/{tid}", headers=_auth(token))
    ).status_code == 404


@pytest.mark.asyncio
async def test_status_releases_transaction_before_provider_and_rechecks_access(client, monkeypatch):
    import httpx
    from sqlalchemy import delete

    from app.config import get_settings

    token, fid, _ = await _ctx(client, "status-provider@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    sessions = []
    original_check = assistant_api._locked_access
    original_client = httpx.AsyncClient

    async def checked(session, *args, **kwargs):
        sessions.append(session)
        return await original_check(session, *args, **kwargs)

    async def provider(request):
        assert not sessions[-1].in_transaction(), "family transaction held over provider I/O"
        async with db.SessionLocal() as session:
            await session.execute(
                delete(Membership).where(
                    Membership.family_id == uuid.UUID(fid), Membership.user_id == uid
                )
            )
            await session.commit()
        return httpx.Response(200, json={"chat_provider": "extractive"})

    monkeypatch.setattr(assistant_api, "_locked_access", checked)
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original_client(**{**kwargs, "transport": httpx.MockTransport(provider)}),
    )
    result = await client.get(f"/families/{fid}/assistant/status", headers=_auth(token))
    assert result.status_code == 404, result.text
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize("thread_state", ["missing", "other-author", "null-author", "incomplete"])
async def test_supplied_history_with_unavailable_thread_is_unknown_before_work(
    client,
    monkeypatch,
    endpoint,
    thread_state,
):
    author, attacker, fid, tid = await assistant_author_case(client)
    token = attacker if thread_state == "other-author" else author
    if thread_state == "missing":
        tid = str(uuid.uuid4())
    elif thread_state in ("null-author", "incomplete"):
        async with db.SessionLocal() as session:
            thread = await session.get(AssistantThread, uuid.UUID(tid))
            if thread_state == "null-author":
                thread.created_by = None
            else:
                thread.provenance_complete = False
            await session.commit()
    forbid_protected_work(monkeypatch)
    response = await client.post(
        f"/families/{fid}/assistant/{endpoint}",
        headers=_auth(token),
        json={
            "question": "repeat",
            "thread_id": tid,
            "history": [{"role": "assistant", "content": "UNATTRIBUTABLE_HISTORY"}],
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "conversation_history_unavailable"
    assert "UNATTRIBUTABLE_HISTORY" not in response.text
    assert (await client.get("/me", headers=_auth(token))).status_code == 200
