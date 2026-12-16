"""Web voice checks its transcription tier before opening the microphone."""

import logging
import socket
import sys
import threading
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from app.api import voice
from app.config import get_settings
from app.services.ai_egress import reset_egress_cache
from tests.conftest import client as authenticated_client  # noqa: F401
from tests.test_ai_sidecar_credentials import SERVICE_TOKEN, _load


@pytest.fixture
def client():
    """Exercise the voice HTTP boundary without the suite's SQLite worker thread."""
    app = FastAPI()
    app.include_router(voice.router)
    current = SimpleNamespace(user=SimpleNamespace(id=uuid.uuid4()))

    async def user():
        return current

    async def unused():
        return None

    for route in voice.router.routes:
        for dependency in route.dependant.dependencies:
            if dependency.name == "current":
                app.dependency_overrides[dependency.call] = user
    app.dependency_overrides[voice.get_session] = unused
    app.dependency_overrides[voice.get_redis] = unused
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.parametrize(
    ("addresses", "available"),
    [
        (["10.0.0.3"], True),
        (["10.0.0.3", "fd00::3"], True),
        (["8.8.8.8"], False),
        (["10.0.0.3", "8.8.8.8"], False),
        ([], False),
    ],
)
async def test_voice_status_applies_the_transcription_egress_gate(
    client, monkeypatch, addresses, available
):
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://ai:8001")
    monkeypatch.setattr(get_settings(), "ai_external_enabled", False)

    def resolve(host, port, **kwargs):
        assert host == "ai"
        if not addresses:
            raise socket.gaierror("unresolved")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    reset_egress_cache()  # each case resolves afresh, as a new minute would
    original = httpx.AsyncClient
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={"transcription": True})

    monkeypatch.setattr(
        voice.httpx,
        "AsyncClient",
        # The pinned client's own transport is swapped for the mock; the egress check still runs.
        lambda **kwargs: original(**{**kwargs, "transport": httpx.MockTransport(handle)}),
    )
    response = await client.get("/voice/status")
    assert response.status_code == 200, response.text
    assert response.json() is available
    assert len(calls) == int(available)
    if calls:
        assert str(calls[0].url) == "http://ai:8001/health"


@pytest.mark.parametrize("health", [{"transcription": False}, {}, {"transcription": True}])
async def test_voice_status_reads_transcription_capability(client, monkeypatch, health):
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    original = httpx.AsyncClient
    monkeypatch.setattr(
        voice.httpx,
        "AsyncClient",
        lambda **kwargs: original(
            **{
                **kwargs,
                "transport": httpx.MockTransport(lambda _: httpx.Response(200, json=health)),
            }
        ),
    )
    response = await client.get("/voice/status")
    assert response.status_code == 200
    # A sidecar from before the `transcription` field still transcribes: missing means available.
    assert response.json() is health.get("transcription", True)


async def test_voice_status_without_service_offers_typing(client):
    response = await client.get("/voice/status")
    assert response.status_code == 200
    assert response.json() is False


async def test_voice_status_recovers_after_a_transient_model_load_failure(client, monkeypatch):
    sidecar = _load(monkeypatch)
    now = [1000.0]
    monkeypatch.setattr(sidecar, "monotonic", lambda: now[0], raising=False)
    loaded = threading.Event()
    attempts = []

    def model(*args, **kwargs):
        attempts.append(now[0])
        if len(attempts) == 1:
            raise RuntimeError("temporary load failure")
        loaded.set()
        return object()

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=model))
    with pytest.raises(RuntimeError):
        sidecar._whisper()
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(get_settings(), "ai_service_token", SecretStr(SERVICE_TOKEN))
    original = httpx.AsyncClient
    monkeypatch.setattr(
        voice.httpx,
        "AsyncClient",
        lambda **kwargs: original(**{**kwargs, "transport": httpx.ASGITransport(app=sidecar.app)}),
    )
    for at in (1000.0, 1059.9):
        now[0] = at
        response = await client.get("/voice/status")
        assert response.status_code == 200
        assert response.json() is False
    assert attempts == [1000.0]
    now[0] = 1060.0
    await client.get("/voice/status")
    assert loaded.wait(1), "availability checks must retry after the backoff"
    response = await client.get("/voice/status")
    assert response.status_code == 200
    assert response.json() is True
    assert attempts == [1000.0, 1060.0]


async def test_transcribe_logs_failure_category_without_audio_or_hints(
    authenticated_client,  # noqa: F811 — imported pytest fixture
    monkeypatch,
    caplog,
):
    from tests.test_voice import _auth, _unit

    token, family_id, _ = await _unit(authenticated_client, "voice-log@example.com")
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    original = httpx.AsyncClient

    async def _failing(timeout):
        return original(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(502, text="SECRET-UPSTREAM-ERROR")
            ),
            timeout=timeout,
        )

    monkeypatch.setattr(voice, "ai_service_client", _failing)
    with caplog.at_level(logging.WARNING, logger="app.api.voice"):
        response = await authenticated_client.post(
            "/voice/transcribe",
            params={"family_id": family_id},
            files={"file": ("clip.webm", b"SECRET-AUDIO", "audio/webm")},
            headers=_auth(token),
        )
    assert response.status_code == 503
    assert "upstream_status=502" in caplog.text
    assert "SECRET" not in caplog.text
