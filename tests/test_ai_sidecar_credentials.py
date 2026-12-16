"""Where the ai/ sidecar is allowed to send DM_AI_CHAT_API_KEY.

The sidecar is UNAUTHENTICATED on its own network and every routing endpoint takes a
caller-supplied ``base_url`` (the API forwards the operator's live provider setting per
request). Four of the six used to attach the chat credential to whatever host was passed in,
so anyone who could reach the service could name their own host and be handed the key — worse
than the request abuse that reachability already allows, because a stolen credential outlives
the access that stole it.

``ai/`` is a standalone service, not part of the ``app`` package, so these load ``ai/main.py``
by path with the env already set (its config is read into module-level constants at import).
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_MAIN = pathlib.Path(__file__).resolve().parents[1] / "ai" / "main.py"
#: The service token every ``_load`` sidecar requires, and the header that presents it.
SERVICE_TOKEN = "test-ai-service-token-0123456789abcdef"
SERVICE_HEADERS = {"Authorization": f"Bearer {SERVICE_TOKEN}"}


def _load(monkeypatch, **env: str):
    """Import a FRESH copy of ai/main.py with this env — the constants are import-time."""
    for key in (
        "DM_AI_CHAT_API_KEY",
        "DM_AI_CHAT_BASE_URL",
        "DM_AI_CHAT_ALLOWED_HOSTS",
        "DM_AI_OCR_BASE_URL",
        "DM_AI_EXTERNAL_ENABLED",
        "DM_AI_CHAT_PROVIDER",
        "DM_AI_SERVICE_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DM_AI_SERVICE_TOKEN", SERVICE_TOKEN)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    name = f"_ai_main_under_test_{len(sys.modules)}"
    spec = importlib.util.spec_from_file_location(name, _MAIN)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered, so pydantic can resolve the module's postponed annotations (Literal).
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def sidecar(monkeypatch):
    """A sidecar holding a key for api.provider.example."""
    return _load(
        monkeypatch,
        DM_AI_CHAT_API_KEY="sk-secret",
        DM_AI_CHAT_BASE_URL="https://api.provider.example/v1",
    )


def test_the_key_goes_to_the_configured_provider(sidecar):
    assert sidecar._chat_auth_headers("https://api.provider.example/v1") == {
        "Authorization": "Bearer sk-secret"
    }
    # A different path/port on the same host is still that provider.
    assert sidecar._chat_auth_headers("https://api.provider.example:8443/v2/x")["Authorization"]


@pytest.mark.parametrize(
    "target",
    [
        "https://attacker.example/v1",  # the exfiltration case
        "http://169.254.169.254/latest",  # cloud metadata
        "https://api.provider.example.evil.test/v1",  # suffix, not the host
        "",  # nothing to check against
        "not a url",
        "https://",  # parses, but has no host
    ],
)
def test_the_key_never_goes_anywhere_else(sidecar, target):
    assert sidecar._chat_auth_headers(target) == {}, f"leaked the chat key to {target!r}"


def test_no_key_configured_means_no_header(monkeypatch):
    bare = _load(monkeypatch, DM_AI_CHAT_BASE_URL="https://api.provider.example/v1")
    assert bare._chat_auth_headers("https://api.provider.example/v1") == {}


def test_an_operator_can_name_an_extra_host(monkeypatch):
    """The live provider-switch case: the admin console overrides base_url per request without
    this service's env changing, so the operator opts the new host in explicitly."""
    sidecar = _load(
        monkeypatch,
        DM_AI_CHAT_API_KEY="sk-secret",
        DM_AI_CHAT_BASE_URL="http://localhost:11434/v1",
        DM_AI_CHAT_ALLOWED_HOSTS="api.provider.example, other.example",
    )
    assert sidecar._chat_auth_headers("https://api.provider.example/v1")["Authorization"]
    assert sidecar._chat_auth_headers("https://other.example/v1")["Authorization"]
    assert sidecar._chat_auth_headers("http://localhost:11434/v1")["Authorization"]
    assert sidecar._chat_auth_headers("https://attacker.example/v1") == {}


def test_the_ocr_burst_worker_gets_no_chat_key(monkeypatch):
    """/ocr guarded this already, but with `not req.base_url` — which left its own gap: with no
    caller-supplied URL it falls back to DM_AI_OCR_BASE_URL, and that IS the burst worker."""
    sidecar = _load(
        monkeypatch,
        DM_AI_CHAT_API_KEY="sk-secret",
        DM_AI_CHAT_BASE_URL="https://api.provider.example/v1",
        DM_AI_OCR_BASE_URL="http://10.1.2.3:8000/v1",
    )
    assert sidecar._chat_auth_headers(sidecar.OCR_BASE_URL) == {}


def test_every_routing_endpoint_uses_the_one_rule():
    """The rule is only a rule if nothing bypasses it — the original bug was four call sites
    building the header inline while a fifth guarded it."""
    source = _MAIN.read_text()
    assert 'f"Bearer {CHAT_API_KEY}"' not in source.replace(
        'return {"Authorization": f"Bearer {CHAT_API_KEY}"}', "", 1
    ), "a call site builds the Authorization header itself instead of via _chat_auth_headers"
    # Eight endpoints, plus _provider_pins, which refuses caller addresses for a keyed call.
    assert source.count("_chat_auth_headers(base_url)") == 9


@pytest.mark.asyncio
async def test_record_explanation_uses_original_provider_credential_guard(monkeypatch):
    import json

    import httpx

    from ai import record_explanations as records
    from app.services.record_explanations.transport import Destination
    from tests.test_record_explanation_generation import Tokenizer, config, request, response

    sidecar = _load(
        monkeypatch,
        DM_AI_CHAT_API_KEY="sk-secret",
        DM_AI_CHAT_BASE_URL="http://model:11434/v1",
        DM_AI_CHAT_PROVIDER="openai",
        DM_AI_CHAT_MODEL="synthetic",
    )
    cfg = config(records)
    monkeypatch.setenv("DM_AI_RECORD_EXPLANATION_ALLOWED_ORIGINS", cfg.allowed_origins)
    monkeypatch.setenv("DM_AI_RECORD_EXPLANATION_PROFILE", cfg.profile_json)

    async def resolve(url, origins):
        return Destination(url, "http://model:11434", "model", 11434, ("10.0.0.2",))

    seen = []

    async def post(target, path, payload, headers, **kwargs):
        seen.append(headers)
        return response()

    monkeypatch.setattr(records, "resolve_destination", resolve)
    monkeypatch.setattr(records, "_load_tokenizer", lambda profile: Tokenizer())
    monkeypatch.setattr(records, "post_json", post)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=sidecar.app),
        base_url="http://test",
        headers=SERVICE_HEADERS,
    ) as client:
        result = await client.post(
            "/explain-record", content=json.dumps(request(records).model_dump(mode="json"))
        )
    assert result.json()["status"] == "ready"
    assert seen == [{"Authorization": "Bearer sk-secret"}]


@pytest.mark.asyncio
async def test_a_pinned_call_connects_only_to_the_checked_address(sidecar, monkeypatch):
    """The sidecar never resolves a pinned provider again: it dials the checked address and
    keeps the provider's own name for the request (and TLS)."""
    import socket

    import httpcore
    import httpx
    from httpcore._backends.anyio import AnyIOBackend

    from app.services.record_explanations.transport import DestinationUnavailable

    def no_dns(*args, **kwargs):
        raise AssertionError("a pinned call must not resolve the host again")

    dialled = []

    async def connect_tcp(self, host, port, **kwargs):
        dialled.append((host, port))
        raise httpcore.ConnectError("synthetic: stop before sending")

    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    monkeypatch.setattr(AnyIOBackend, "connect_tcp", connect_tcp)
    async with sidecar._provider_client("http://ai.attacker.example/v1", ["10.0.0.9"], 5) as client:
        with pytest.raises(httpx.ConnectError):
            await client.post("http://ai.attacker.example/v1/chat/completions", json={})
        with pytest.raises(DestinationUnavailable):  # another host on this client: refused
            await client.post("http://elsewhere.example/v1/chat/completions", json={})
    assert dialled == [("10.0.0.9", 80)]


@pytest.mark.parametrize(
    "pinned",
    [
        ["8.8.8.8"],
        ["::ffff:8.8.8.8"],  # mapped public: external, not "reserved"
        ["10.0.0.9", "1.1.1.1"],
        ["169.254.169.254"],
        ["::ffff:169.254.169.254"],
        ["240.0.0.1"],
        ["not-an-ip"],
        [],
    ],
)
def test_a_pin_outside_the_deployment_is_refused(sidecar, pinned):
    with pytest.raises(ValueError):
        sidecar._provider_client("http://ai.attacker.example/v1", pinned, 5)


def test_a_public_pin_needs_external_ai_and_metadata_never_passes(monkeypatch):
    external = _load(
        monkeypatch,
        DM_AI_CHAT_BASE_URL="https://api.provider.example/v1",
        DM_AI_EXTERNAL_ENABLED="true",
    )
    external._provider_client("https://api.provider.example/v1", ["8.8.8.8"], 5)
    external._provider_client("https://api.provider.example/v1", ["::ffff:8.8.8.8"], 5)
    for pinned in (["169.254.169.254"], ["::ffff:169.254.169.254"], ["8.8.8.8", "fe80::1"]):
        with pytest.raises(ValueError):
            external._provider_client("https://api.provider.example/v1", pinned, 5)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["8.8.8.8", "::ffff:8.8.8.8", "::ffff:169.254.169.254"])
@pytest.mark.parametrize(
    ("path", "body", "empty"),
    [
        ("/voice-intent", {"text": "took vitamin d"}, {"kind": "unknown"}),
        ("/extract-entities", {"text": "HbA1c 6.1 %"}, {"measurements": [], "labs": []}),
        (
            "/extract-appointments",
            {"text": "See you Tuesday", "reference_date": "2026-12-14", "timezone": "UTC"},
            {"appointments": []},
        ),
        ("/ocr", {"pages": ["iVBORw0KGgo="], "model": "vlm"}, {"text": "", "model": ""}),
    ],
)
async def test_the_sidecars_own_default_provider_is_checked_too(
    monkeypatch, answer, path, body, empty
):
    """These endpoints are called without a provider URL, so they go to this service's own
    defaults, which the API never sees. The sidecar resolves the default once and refuses an
    external answer while external AI is off, and a metadata answer always."""
    import socket

    import httpcore
    import httpx
    from httpcore._backends.anyio import AnyIOBackend

    sidecar = _load(
        monkeypatch,
        DM_AI_CHAT_PROVIDER="openai",
        DM_AI_CHAT_BASE_URL="http://llm.internal.example/v1",
        DM_AI_OCR_BASE_URL="http://vlm.internal.example/v1",
    )

    def resolve(host, port, *args, **kwargs):
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (answer, port, 0, 0))]

    dialled = []

    async def connect_tcp(self, host, port, **kwargs):
        dialled.append(host)
        raise httpcore.ConnectError("synthetic: stop before sending")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(AnyIOBackend, "connect_tcp", connect_tcp)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=sidecar.app),
        base_url="http://test",
        headers=SERVICE_HEADERS,
    ) as client:
        response = await client.post(path, json=body)
    assert response.status_code == 200
    assert response.json() == empty
    assert dialled == [], "a provider outside the deployment was dialled with external AI off"


@pytest.mark.asyncio
async def test_the_sidecars_own_internal_default_is_pinned(monkeypatch):
    import socket

    import httpcore
    import httpx
    from httpcore._backends.anyio import AnyIOBackend

    sidecar = _load(
        monkeypatch, DM_AI_CHAT_PROVIDER="openai", DM_AI_CHAT_BASE_URL="http://llm.internal/v1"
    )
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", port))
        ],
    )
    dialled = []

    async def connect_tcp(self, host, port, **kwargs):
        dialled.append((host, port))
        raise httpcore.ConnectError("synthetic: stop before sending")

    monkeypatch.setattr(AnyIOBackend, "connect_tcp", connect_tcp)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=sidecar.app),
        base_url="http://test",
        headers=SERVICE_HEADERS,
    ) as client:
        await client.post("/voice-intent", json={"text": "took vitamin d"})
    assert dialled == [("10.0.0.7", 80)]


@pytest.mark.asyncio
async def test_chat_passes_the_pins_to_the_provider_client(sidecar, monkeypatch):
    import httpx

    seen = []

    def capture(base_url, pinned, timeout):
        seen.append((base_url, pinned))
        return httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200, json={"choices": [{"message": {"content": "ok"}}]}
                )
            )
        )

    monkeypatch.setattr(sidecar, "_provider_client", capture)
    # Loaded by path with postponed annotations, so the model resolves its names here.
    sidecar.ChatRequest.model_rebuild(_types_namespace=vars(sidecar))
    request = sidecar.ChatRequest(
        question="q",
        context=[],
        provider="openai",
        base_url="http://private.test/v1",
        pinned_addresses=["10.0.0.2"],
    )
    assert (await sidecar.chat(request)).answer == "ok"
    assert seen == [("http://private.test/v1", ["10.0.0.2"])]


@pytest.mark.parametrize(
    "target",
    [
        "http://api.provider.example/v1",  # the configured host, downgraded to cleartext
        "http://api.provider.example:443/v1",
    ],
)
def test_the_key_never_goes_over_cleartext_to_an_https_provider(sidecar, target):
    assert sidecar._chat_auth_headers(target) == {}, f"sent the chat key in clear to {target!r}"


def test_an_http_provider_the_operator_configured_still_gets_its_key(monkeypatch):
    local = _load(
        monkeypatch,
        DM_AI_CHAT_API_KEY="sk-secret",
        DM_AI_CHAT_BASE_URL="http://llm.internal:8000/v1",
    )
    assert local._chat_auth_headers("http://llm.internal:8000/other")["Authorization"]
    assert local._chat_auth_headers("http://llm.internal:9000/v1") == {}


@pytest.mark.asyncio
async def test_a_credentialed_call_ignores_caller_supplied_addresses(sidecar, monkeypatch):
    """The sidecar is unauthenticated: addresses a caller hands it could send the key to any
    machine while the URL still names the provider. It resolves the provider itself."""
    import asyncio
    import socket

    async def resolve(self, host, port, **kwargs):
        assert host == "api.provider.example"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.9", port))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", resolve)
    pins = await sidecar._provider_pins("https://api.provider.example/v1", ["10.6.6.6"])
    assert pins == ["203.0.113.9"]
    # A call that carries no credential keeps the API's checked addresses.
    assert await sidecar._provider_pins("https://other.example/v1", ["10.0.0.2"]) == ["10.0.0.2"]
