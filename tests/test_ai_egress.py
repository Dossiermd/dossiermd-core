"""Chat context stays local unless the effective AI hosts are permitted."""

from __future__ import annotations

import json
import logging
import socket
import uuid

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.config import get_settings
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import AuditAction, AuditLog
from app.services import ai_egress as egress
from app.services import pinned_http
from app.services.instance_settings import AI_CHAT_KEY, get_setting, set_setting
from tests.test_admin import _admin_login, _seed_admin
from tests.test_assistant import _auth, _ctx, _sse_events


@pytest.fixture
def ai_hosts(monkeypatch):
    def resolve(host, port, **kwargs):
        if host == "unresolved.invalid":
            raise socket.gaierror("not resolved")
        addresses = {
            "private.test": ["10.0.0.2", "fd00::2"],
            "mixed.test": ["10.0.0.2", "8.8.8.8"],
            "external.test": ["8.8.8.8"],
            "metadata.test": ["169.254.169.254"],
            "mapped-public.test": ["::ffff:8.8.8.8"],
            "mapped-metadata.test": ["::ffff:169.254.169.254"],
            "mapped-private.test": ["::ffff:10.0.0.3"],
            "public-and-metadata.test": ["8.8.8.8", "169.254.169.254"],
            "reserved.test": ["240.0.0.1"],
            "ec2-metadata-v6.test": ["fd00:ec2::254"],
        }.get(host, [host])  # an IP literal resolves to itself
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    egress.reset_egress_cache()
    yield
    egress.reset_egress_cache()


@pytest.mark.parametrize(
    ("url", "external"),
    [
        ("https://external.test/v1", True),
        ("http://mixed.test/v1", True),
        ("http://unresolved.invalid/v1", True),
        ("http://private.test/v1", False),
        ("http://127.0.0.1:8001", False),
        ("", True),
    ],
)
def test_host_classification_fails_closed(ai_hosts, url, external):
    assert egress._is_external_host(url) is external


@pytest.mark.parametrize(
    ("url", "external", "addresses"),
    [
        # IPv4-mapped IPv6 answers are judged as the IPv4 address they carry: a mapped public
        # address is external, never "reserved, so in the deployment".
        ("http://mapped-public.test/v1", True, ("8.8.8.8",)),
        ("http://[::ffff:8.8.8.8]/v1", True, ("8.8.8.8",)),
        ("http://mapped-private.test/v1", False, ("10.0.0.3",)),
        # An external verdict is pinned too.
        ("https://external.test/v1", True, ("8.8.8.8",)),
        ("http://mixed.test/v1", True, ("10.0.0.2", "8.8.8.8")),
        # Metadata, link-local and reserved answers block the host, mapped or not, and
        # whatever else it resolves to.
        ("http://metadata.test/latest", True, ()),
        ("http://mapped-metadata.test/latest", True, ()),
        ("http://[::ffff:169.254.169.254]/latest", True, ()),
        ("http://public-and-metadata.test/v1", True, ()),
        ("http://reserved.test/v1", True, ()),
        # The EC2 IPv6 metadata address is unique-local, but never "in the deployment".
        ("http://ec2-metadata-v6.test/latest", True, ()),
        ("http://[fd00:ec2::254]/latest", True, ()),
        ("http://unresolved.invalid/v1", True, ()),
    ],
)
def test_mapped_and_metadata_answers_are_classified_and_pinned(ai_hosts, url, external, addresses):
    verdict = egress._classify(url)
    assert verdict.external is external
    assert verdict.addresses == addresses
    assert verdict.blocked is (addresses == ())


def test_invalid_idna_hostname_classification_fails_closed():
    assert egress._is_external_host(f"http://{'a' * 64}.test/v1") is True


async def _chat_context(client, monkeypatch, *, base_url, provider="openai"):
    import app.api.assistant as assistant

    async def no_vectors(*args, **kwargs):
        return []

    monkeypatch.setattr(assistant, "retrieve_prepared", no_vectors)
    token, family, member = await _ctx(client, "egress@example.com")
    for private, name in [(False, "EGRESS-METFORMIN"), (True, "PRIVATE-REGIMEN")]:
        response = await client.post(
            f"/families/{family}/supplements",
            headers=_auth(token),
            json={
                "member_id": member,
                "kind": "medication",
                "name": name,
                "frequency": "daily",
                "exclude_from_processing": private,
            },
        )
        assert response.status_code == 201, response.text
    if base_url is not None:
        async with db.SessionLocal() as session:
            await set_setting(
                session, AI_CHAT_KEY, {"provider": provider, "base_url": base_url, "model": "test"}
            )
            await session.commit()
    return token, family


def _sidecar(monkeypatch, *, disclosed_host=None):
    original = httpx.AsyncClient
    calls = []

    async def handle(request):
        if request.method == "GET":
            return httpx.Response(200, json={"embed_model": "local", "chat_provider": "openai"})
        calls.append(json.loads(request.content))
        if disclosed_host:
            # The disclosure must survive a dropped stream or failed response persistence.
            async with db.SessionLocal() as session:
                rows = list((await session.scalars(select(AuditLog))).all())
                assert any(
                    row.action == AuditAction.rag_query and row.reason == "external_ai_disclosure"
                    for row in rows
                ), "disclosure was not audited before sending the context"
        if request.url.path.endswith("/stream"):
            return httpx.Response(200, text="Grounded model answer")
        return httpx.Response(200, json={"answer": "Grounded model answer"})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs),
    )
    # The sidecar client is pinned to the checked address; keep the fake transport for it.
    monkeypatch.setattr(
        pinned_http,
        "pinned_client",
        lambda url, addresses, **kwargs: original(
            transport=httpx.MockTransport(handle), follow_redirects=False, **kwargs
        ),
    )
    return calls


def _answer(response, endpoint):
    assert response.status_code == 200, response.text
    if endpoint == "chat":
        return response.json()["answer"]
    events = _sse_events(response.text)
    assert any(event["type"] == "done" for event in events), response.text
    assert not any(event["type"] == "error" for event in events), response.text
    return "".join(event["text"] for event in events if event["type"] == "token")


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize(
    ("service_url", "base_url", "provider"),
    [
        ("http://127.0.0.1:8001", "https://external.test/v1?secret=URL-SECRET", "openai"),
        ("http://127.0.0.1:8001", "https://unresolved.invalid/v1", "openai"),
        # A mapped public address is external; a mapped metadata address is never a provider.
        ("http://127.0.0.1:8001", "http://mapped-public.test/v1", "openai"),
        ("http://127.0.0.1:8001", "http://[::ffff:8.8.8.8]/v1", "openai"),
        ("http://127.0.0.1:8001", "http://mapped-metadata.test/v1", "openai"),
        ("https://external.test", "http://private.test/v1", "openai"),
        ("https://external.test", "", "openai"),
    ],
)
async def test_chat_blocks_external_context_and_returns_excerpts(
    client, monkeypatch, ai_hosts, caplog, endpoint, service_url, base_url, provider
):
    token, family = await _chat_context(client, monkeypatch, base_url=base_url, provider=provider)
    monkeypatch.setattr(get_settings(), "ai_service_url", service_url)
    monkeypatch.setattr(get_settings(), "ai_external_enabled", False)
    calls = _sidecar(monkeypatch)
    thread = await client.post(
        f"/families/{family}/assistant/threads", headers=_auth(token), json={}
    )
    assert thread.status_code == 201, thread.text
    with caplog.at_level(logging.WARNING, logger="app.api.assistant"):
        response = await client.post(
            f"/families/{family}/assistant/{endpoint}",
            headers=_auth(token),
            json={
                "question": "QUESTION-PHI medications",
                "thread_id": thread.json()["id"],
                "history": [{"role": "user", "content": "HISTORY-PHI"}],
            },
        )
    answer = _answer(response, endpoint)
    assert calls == [], "decrypted context reached the sidecar with external AI disabled"
    assert "Here's what I found" in answer and "EGRESS-METFORMIN" in answer
    assert "PRIVATE-REGIMEN" not in answer
    assert any(record.levelno == logging.WARNING for record in caplog.records)
    for sensitive in ("QUESTION-PHI", "HISTORY-PHI", "EGRESS-METFORMIN", "URL-SECRET"):
        assert sensitive not in caplog.text
    async with db.SessionLocal() as session:
        assert not any(
            "assistant external disclosure" in (row.reason or "")
            for row in (await session.scalars(select(AuditLog))).all()
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize(
    ("service_url", "base_url", "host"),
    [
        ("http://127.0.0.1:8001", "https://external.test/v1?secret=URL-SECRET", "external.test"),
        ("https://external.test", "http://private.test/v1", "external.test"),
    ],
)
async def test_chat_allowed_external_disclosure_is_audited_before_send(
    client, monkeypatch, ai_hosts, endpoint, service_url, base_url, host
):
    token, family = await _chat_context(client, monkeypatch, base_url=base_url)
    monkeypatch.setattr(get_settings(), "ai_service_url", service_url)
    monkeypatch.setattr(get_settings(), "ai_external_enabled", True)
    calls = _sidecar(monkeypatch, disclosed_host=host)
    response = await client.post(
        f"/families/{family}/assistant/{endpoint}",
        headers=_auth(token),
        json={"question": "What medications am I taking?"},
    )
    assert _answer(response, endpoint) == "Grounded model answer"
    assert len(calls) == 1
    assert "EGRESS-METFORMIN" in json.dumps(calls[0]["context"])
    assert "PRIVATE-REGIMEN" not in json.dumps(calls[0])
    assert calls[0]["base_url"] == base_url
    async with db.SessionLocal() as session:
        rows = [
            row
            for row in (await session.scalars(select(AuditLog))).all()
            if row.action == AuditAction.rag_query
        ]
        assert len(rows) == 1
        assert rows[0].family_id == uuid.UUID(family)
        assert rows[0].action == AuditAction.rag_query
        assert rows[0].reason == "external_ai_disclosure"
        assert "URL-SECRET" not in str(rows[0].resource)


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize("external_enabled", [False, True])
async def test_chat_deployment_defaults_work_without_saved_settings(
    client, monkeypatch, ai_hosts, endpoint, external_enabled
):
    token, family = await _chat_context(client, monkeypatch, base_url=None)
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(get_settings(), "ai_external_enabled", external_enabled)
    calls = _sidecar(monkeypatch)
    async with db.SessionLocal() as session:
        assert await get_setting(session, AI_CHAT_KEY) is None
    status = await client.get(f"/families/{family}/assistant/status", headers=_auth(token))
    assert status.status_code == 200, status.text
    assert status.json()["chat_provider"] == "openai"
    assert status.json()["reachable"] is True
    response = await client.post(
        f"/families/{family}/assistant/{endpoint}", headers=_auth(token), json={"question": "meds?"}
    )
    assert _answer(response, endpoint) == "Grounded model answer"
    assert len(calls) == 1
    assert calls[0]["base_url"] is None and calls[0]["provider"] is None
    assert "EGRESS-METFORMIN" in json.dumps(calls[0]["context"])
    assert "PRIVATE-REGIMEN" not in json.dumps(calls[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize("external_enabled", [False, True])
async def test_chat_invalid_legacy_idna_url_returns_excerpts(
    client, monkeypatch, ai_hosts, endpoint, external_enabled
):
    token, family = await _chat_context(client, monkeypatch, base_url=f"http://{'a' * 64}.test/v1")
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(get_settings(), "ai_external_enabled", external_enabled)
    calls = _sidecar(monkeypatch)
    response = await client.post(
        f"/families/{family}/assistant/{endpoint}", headers=_auth(token), json={"question": "meds?"}
    )
    assert "EGRESS-METFORMIN" in _answer(response, endpoint)
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_chat_private_provider_does_not_require_external_ai(
    client, monkeypatch, ai_hosts, endpoint
):
    token, family = await _chat_context(client, monkeypatch, base_url="http://private.test/v1")
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(get_settings(), "ai_external_enabled", False)
    calls = _sidecar(monkeypatch)
    response = await client.post(
        f"/families/{family}/assistant/{endpoint}", headers=_auth(token), json={"question": "meds?"}
    )
    assert _answer(response, endpoint) == "Grounded model answer"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_ai_settings_write_requires_super_admin(client):
    admin_id = await _seed_admin()
    async with db.SessionLocal() as session:
        admin = await session.get(AdminUser, admin_id)
        admin.role = AdminRole.admin
        await session.commit()
    token = await _admin_login(client)
    response = await client.put(
        "/admin/ai-settings", headers=_auth(token), json={"provider": "extractive"}
    )
    assert response.status_code == 403
    assert (await client.get("/admin/ai-settings", headers=_auth(token))).status_code == 200
    async with db.SessionLocal() as session:
        assert await get_setting(session, AI_CHAT_KEY) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "base_url",
    ["https://external.test/v1", "http://mixed.test/v1", "http://mapped-public.test/v1"],
)
async def test_ai_settings_reject_external_host_when_disabled(
    client, monkeypatch, ai_hosts, base_url
):
    await _seed_admin()
    token = await _admin_login(client)
    monkeypatch.setattr(get_settings(), "ai_external_enabled", False)
    response = await client.put(
        "/admin/ai-settings",
        headers=_auth(token),
        json={"provider": "openai", "base_url": base_url},
    )
    assert response.status_code == 422, response.text
    assert isinstance(response.json()["detail"], str)
    assert "external AI" in response.json()["detail"]
    async with db.SessionLocal() as session:
        assert await get_setting(session, AI_CHAT_KEY) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "POST"])
@pytest.mark.parametrize(
    "base_url",
    [
        "http://unresolved.invalid/v1",
        "http://mapped-metadata.test/latest",
        "http://public-and-metadata.test/v1",
    ],
)
async def test_ai_settings_refuse_a_host_that_cannot_be_a_provider(
    client, monkeypatch, ai_hosts, method, base_url
):
    await _seed_admin()
    token = await _admin_login(client)
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(get_settings(), "ai_external_enabled", True)
    calls = _sidecar(monkeypatch)
    response = await client.request(
        method,
        "/admin/ai-settings" + ("/test" if method == "POST" else ""),
        headers=_auth(token),
        json={"provider": "openai", "base_url": base_url},
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == "That address cannot be an AI provider."
    assert calls == []
    async with db.SessionLocal() as session:
        assert await get_setting(session, AI_CHAT_KEY) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "POST"])
@pytest.mark.parametrize(
    "base_url",
    [
        "ftp://private.test/v1",
        "https://user:URL-SECRET@private.test/v1",
        "https:///v1",
        "http://private.test:bad/v1",
        f"http://{'a' * 64}.test/v1",
    ],
)
async def test_ai_settings_validate_urls_before_save_or_test(client, monkeypatch, method, base_url):
    await _seed_admin()
    token = await _admin_login(client)
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(get_settings(), "ai_external_enabled", True)
    calls = _sidecar(monkeypatch)
    response = await client.request(
        method,
        "/admin/ai-settings" + ("/test" if method == "POST" else ""),
        headers=_auth(token),
        json={"provider": "openai", "base_url": base_url},
    )
    assert response.status_code == 422, response.text
    assert isinstance(response.json()["detail"], str)
    assert "URL-SECRET" not in response.text
    assert calls == []
    async with db.SessionLocal() as session:
        assert await get_setting(session, AI_CHAT_KEY) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "enabled", "host"),
    [
        ("http://private.test/v1", False, "private.test"),
        ("https://external.test/v1", True, "external.test"),
    ],
)
async def test_ai_settings_permitted_host_is_saved_and_audited(
    client, monkeypatch, ai_hosts, base_url, enabled, host
):
    await _seed_admin()
    token = await _admin_login(client)
    monkeypatch.setattr(get_settings(), "ai_external_enabled", enabled)
    body = {"provider": "openai", "base_url": f"  {base_url}  ", "model": "local"}
    # Where decrypted PHI goes needs a fresh step-up; without one nothing is saved.
    refused = await client.put("/admin/ai-settings", headers=_auth(token), json=body)
    assert refused.status_code == 403
    assert refused.json()["detail"] == "operator_step_up_required"
    async with db.SessionLocal() as session:
        assert await get_setting(session, AI_CHAT_KEY) is None
    from tests.operator_cases import with_step_up

    response = await client.put(
        "/admin/ai-settings",
        headers=await with_step_up(client, _auth(token), "destructive", "instance"),
        json=body,
    )
    assert response.status_code == 200, response.text
    assert response.json()["base_url"] == base_url
    async with db.SessionLocal() as session:
        rows = list(
            (
                await session.scalars(
                    select(AuditLog).where(AuditLog.action == AuditAction.instance_setting_set)
                )
            ).all()
        )
        assert len(rows) == 1
        assert rows[0].reason == "Action recorded."


@pytest.mark.asyncio
async def test_ai_connection_test_needs_the_role_that_saves_a_provider(
    client, monkeypatch, ai_hosts
):
    admin_id = await _seed_admin()
    async with db.SessionLocal() as session:
        admin = await session.get(AdminUser, admin_id)
        admin.role = AdminRole.admin
        await session.commit()
    token = await _admin_login(client)
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    calls = _sidecar(monkeypatch)
    response = await client.post(
        "/admin/ai-settings/test",
        headers=_auth(token),
        json={"provider": "openai", "base_url": "http://private.test/v1"},
    )
    assert response.status_code == 403
    assert calls == []


@pytest.mark.asyncio
async def test_ai_connection_test_pins_refuses_metadata_and_hides_raw_errors(
    client, monkeypatch, ai_hosts
):
    from tests.operator_cases import with_step_up

    await _seed_admin()
    token = await _admin_login(client)
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    real_client = httpx.AsyncClient
    calls = _sidecar(monkeypatch)
    body = {"provider": "openai", "base_url": "http://private.test/v1"}
    # It points the sidecar at an address, so it takes the same fresh step-up as saving one.
    refused = await client.post("/admin/ai-settings/test", headers=_auth(token), json=body)
    assert refused.status_code == 403
    assert refused.json()["detail"] == "operator_step_up_required"
    assert calls == []

    async def stepped():
        return await with_step_up(client, _auth(token), "destructive", "instance")

    pinned = await client.post("/admin/ai-settings/test", headers=await stepped(), json=body)
    assert pinned.status_code == 200 and pinned.json()["ok"] is True
    assert calls[0]["pinned_addresses"] == ["10.0.0.2", "fd00::2"]

    for url in ("http://metadata.test/latest", "http://mapped-metadata.test/latest"):
        metadata = await client.post(
            "/admin/ai-settings/test",
            headers=_auth(token),
            json={"provider": "openai", "base_url": url},
        )
        assert metadata.status_code == 422
    assert len(calls) == 1

    async def leaky(request):
        return httpx.Response(502, text="internal-secret-banner")

    headers = await stepped()
    monkeypatch.setattr(
        pinned_http,
        "pinned_client",
        lambda url, addresses, **kwargs: real_client(
            transport=httpx.MockTransport(leaky), follow_redirects=False, **kwargs
        ),
    )
    failed = await client.post("/admin/ai-settings/test", headers=headers, json=body)
    assert failed.json() == {
        "ok": False,
        "answer": "",
        "code": "http_error",
        "error": "The AI service answered with an error.",
        "latency_ms": failed.json()["latency_ms"],
    }
    assert "internal-secret-banner" not in failed.text


@pytest.mark.asyncio
async def test_ai_connection_test_to_an_external_host_needs_external_ai(
    client, monkeypatch, ai_hosts
):
    from tests.operator_cases import with_step_up

    await _seed_admin()
    token = await _admin_login(client)
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(get_settings(), "ai_external_enabled", False)
    calls = _sidecar(monkeypatch)
    for url in ("https://external.test/v1", "http://mapped-public.test/v1"):
        refused = await client.post(
            "/admin/ai-settings/test",
            headers=await with_step_up(client, _auth(token), "destructive", "instance"),
            json={"provider": "openai", "base_url": url},
        )
        assert refused.status_code == 422, refused.text
        assert "external AI" in refused.json()["detail"]
    assert calls == []

    monkeypatch.setattr(get_settings(), "ai_external_enabled", True)
    response = await client.post(
        "/admin/ai-settings/test",
        headers=await with_step_up(client, _auth(token), "destructive", "instance"),
        json={"provider": "openai", "base_url": "https://external.test/v1"},
    )
    assert response.status_code == 200 and response.json()["ok"] is True
    assert len(calls) == 1
    assert "Connection test" in calls[0]["context"][0]["text"]
    assert calls[0]["history"] == []
    assert calls[0]["pinned_addresses"] == ["8.8.8.8"]  # an external provider is pinned too


@pytest.mark.asyncio
async def test_the_sidecar_is_pinned_to_the_addresses_the_gate_checked(
    client, monkeypatch, ai_hosts
):
    """DNS rebinding: the gate resolved the provider once and found it internal. The sidecar
    must connect to THOSE answers, never resolve again and reach whatever the host says now."""
    token, family = await _chat_context(client, monkeypatch, base_url="http://private.test/v1")
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(get_settings(), "ai_external_enabled", False)
    calls = _sidecar(monkeypatch)
    path = f"/families/{family}/assistant/chat"
    response = await client.post(path, headers=_auth(token), json={"question": "meds?"})
    assert _answer(response, "chat") == "Grounded model answer"
    assert calls[0]["base_url"] == "http://private.test/v1"
    assert calls[0]["pinned_addresses"] == ["10.0.0.2", "fd00::2"]

    def rebound(host, port, **kwargs):  # the attacker's DNS now answers a public address
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))]

    monkeypatch.setattr(socket, "getaddrinfo", rebound)
    response = await client.post(path, headers=_auth(token), json={"question": "meds?"})
    assert _answer(response, "chat") == "Grounded model answer"
    assert calls[1]["pinned_addresses"] == ["10.0.0.2", "fd00::2"]  # what was checked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "base_url", ["http://mapped-metadata.test/v1", "http://public-and-metadata.test/v1"]
)
async def test_a_metadata_answer_is_never_sent_context_even_with_external_ai(
    client, monkeypatch, ai_hosts, base_url
):
    token, family = await _chat_context(client, monkeypatch, base_url=base_url)
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(get_settings(), "ai_external_enabled", True)
    calls = _sidecar(monkeypatch)
    response = await client.post(
        f"/families/{family}/assistant/chat", headers=_auth(token), json={"question": "meds?"}
    )
    assert "EGRESS-METFORMIN" in _answer(response, "chat")  # the local excerpts
    assert calls == []


@pytest.mark.asyncio
async def test_an_allowed_external_provider_is_pinned_too(client, monkeypatch, ai_hosts):
    token, family = await _chat_context(client, monkeypatch, base_url="https://external.test/v1")
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(get_settings(), "ai_external_enabled", True)
    calls = _sidecar(monkeypatch)
    response = await client.post(
        f"/families/{family}/assistant/chat", headers=_auth(token), json={"question": "meds?"}
    )
    assert _answer(response, "chat") == "Grounded model answer"
    assert calls[0]["pinned_addresses"] == ["8.8.8.8"]
