"""Decrypted text sent to the AI service reaches only the address the egress check resolved.

Every call to ``DM_AI_SERVICE_URL`` goes through ``ai_service_client`` / ``ai_client_for``: a
DNS answer that changes between the check and the connect (rebinding) must not carry chat
context, audio, page images, meal photos or chunk text to another host.
"""

from __future__ import annotations

import ast
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from app.rag.embeddings import RemoteEmbedder
from app.services import ai_egress
from app.services.ai_egress import EgressVerdict

ROOT = Path(__file__).resolve().parents[1]
# The modules that send decrypted text to the AI service.
AI_CALLERS = (
    "app/api/assistant.py",
    "app/api/voice.py",
    "app/services/documents.py",
    "app/services/food_estimate.py",
    "app/rag/embeddings.py",
    "app/services/extract_llm.py",
    "app/services/inbound_mail/appointments.py",
)


@pytest.mark.parametrize("path", AI_CALLERS)
def test_ai_callers_never_open_an_unpinned_client(path: str) -> None:
    """No ``httpx.AsyncClient(...)``/``httpx.post(...)`` in these modules: every client,
    the ``/health`` probes included, comes from the pinned helpers."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if (
            isinstance(fn, ast.Attribute)
            and isinstance(fn.value, ast.Name)
            and fn.value.id == "httpx"
            and fn.attr in {"AsyncClient", "Client", "post", "stream", "request"}
        ):
            offenders.append(node.lineno)
    assert offenders == []


class _Embed(BaseHTTPRequestHandler):
    #: (batch size, Authorization header) per request, across the test.
    seen: list[tuple[int, str | None]] = []

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        size = int(self.headers.get("content-length", "0"))
        texts = json.loads(self.rfile.read(size))["texts"]
        _Embed.seen.append((len(texts), self.headers.get("authorization")))
        body = json.dumps({"vectors": [[0.5] * 4 for _ in texts]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return None


@pytest.fixture
def embed_server():
    server = HTTPServer(("127.0.0.1", 0), _Embed)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()


def test_embedder_connects_to_the_checked_address_after_dns_changes(
    embed_server: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"http://ai.rebind.example:{embed_server}"
    # The check resolved the host to the in-deployment address ...
    monkeypatch.setitem(
        ai_egress._EGRESS_CACHE, url, (float("inf"), EgressVerdict(False, ("127.0.0.1",)))
    )

    # ... and any later lookup answers elsewhere (here: nowhere at all).
    def rebound(*_a: object, **_k: object) -> list[object]:
        raise socket.gaierror("rebound")

    monkeypatch.setattr(socket, "getaddrinfo", rebound)
    assert RemoteEmbedder(url, dim=4, timeout=5).embed_many(["chunk"]) == [[0.5] * 4]


def test_embedder_sends_nothing_to_a_blocked_address(
    embed_server: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.rag.embeddings import EmbeddingUnavailable

    url = f"http://ai.blocked.example:{embed_server}"
    monkeypatch.setitem(ai_egress._EGRESS_CACHE, url, (float("inf"), EgressVerdict(True, ())))
    with pytest.raises(EmbeddingUnavailable):
        RemoteEmbedder(url, dim=4, timeout=5).embed_many(["chunk"])


async def test_assistant_answers_extractively_for_a_blocked_ai_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sidecar host that does not resolve, or resolves to an address never used for a
    provider, gets no context even with external AI on: the answer is extractive."""
    import uuid

    from app.api import assistant
    from app.config import get_settings

    url = "http://ai.blocked.example:8001"
    monkeypatch.setattr(get_settings(), "ai_service_url", url)
    monkeypatch.setattr(get_settings(), "ai_external_enabled", True)
    monkeypatch.setitem(ai_egress._EGRESS_CACHE, url, (float("inf"), EgressVerdict(True, ())))
    allowed = await assistant._allow_ai_chat({}, None, uuid.uuid4(), None)  # type: ignore[arg-type]
    assert allowed is None
    assert await ai_egress.ai_service_client(5) is None


def test_embedder_sends_the_service_token_only_to_the_sidecar_in_bounded_batches(
    embed_server: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sidecar refuses every call without DM_AI_SERVICE_TOKEN and more than 256 texts per
    call: the embedder presents the token to the sidecar's origin, and to no other AI URL,
    and splits a large index batch."""
    from pydantic import SecretStr

    from app.config import get_settings
    from app.rag.embeddings import EMBED_BATCH

    sidecar = f"http://ai.sidecar.example:{embed_server}"
    other = f"http://ai.other.example:{embed_server}"
    for url in (sidecar, other):
        monkeypatch.setitem(
            ai_egress._EGRESS_CACHE, url, (float("inf"), EgressVerdict(False, ("127.0.0.1",)))
        )
    monkeypatch.setattr(get_settings(), "ai_service_url", sidecar)
    monkeypatch.setattr(get_settings(), "ai_service_token", SecretStr("s" * 40))
    _Embed.seen = []
    texts = [f"chunk {i}" for i in range(EMBED_BATCH * 2 + 1)]
    assert len(RemoteEmbedder(sidecar, dim=4, timeout=5).embed_many(texts)) == len(texts)
    assert _Embed.seen == [
        (EMBED_BATCH, f"Bearer {'s' * 40}"),
        (EMBED_BATCH, f"Bearer {'s' * 40}"),
        (1, f"Bearer {'s' * 40}"),
    ]
    _Embed.seen = []
    RemoteEmbedder(other, dim=4, timeout=5).embed_many(["chunk"])
    assert _Embed.seen == [(1, None)]
