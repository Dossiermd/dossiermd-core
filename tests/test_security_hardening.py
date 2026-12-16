"""Hardening guarantees that are easy to regress silently.

Each test here pins a property that only shows up under attack: a key that outlives its unit
of work, a secret reaching the parser sandbox, a Vault wrap that lost its family binding. None
of them need a database.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from app.security.envelope import FamilyCipher, generate_dek
from app.security.kms import LocalKMS, VaultKMS

# --- DEK zeroization -----------------------------------------------------------------------


def test_cipher_close_zeroes_the_key_buffer_in_place() -> None:
    """The DEK must not survive the unit of work in the heap.

    The old code did ``cipher._dek = b""``, which only drops a reference: ``bytes`` is
    immutable, so the plaintext key stayed in memory until that page happened to be reused —
    readable from a core dump or /proc/<pid>/mem long after the request finished.
    """
    dek = bytearray(generate_dek())
    buf = dek  # same object the cipher holds
    cipher = FamilyCipher(family_id="fam-1", _dek=dek)
    blob = cipher.encrypt(b"secret", context=b"record:1")
    assert cipher.decrypt(blob, context=b"record:1") == b"secret"
    assert any(buf), "sanity: key is non-zero before close"

    cipher.close()

    assert not any(buf), "the DEK buffer must be zeroed in place, not merely dereferenced"


def test_cipher_close_is_idempotent() -> None:
    cipher = FamilyCipher(family_id="fam-1", _dek=bytearray(generate_dek()))
    cipher.close()
    cipher.close()  # must not raise


@pytest.mark.anyio
async def test_boundary_zeroes_the_key_on_exit(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    """open_family_cipher must zero the DEK when the block ends, including on an exception."""
    from app.security import boundary
    from tests.crypto_write_cases import seed_crypto_family

    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    captured: dict[str, bytearray] = {}

    class _FakeKMS:
        def wrap(self, dek: bytes, *, aad: bytes, owner_id=None) -> bytes:  # pragma: no cover
            return dek

        def unwrap(self, wrapped: bytes, *, aad: bytes, owner_id=None) -> bytes:
            return bytes(range(32))

        async def unwrap_async(self, wrapped: bytes, *, aad: bytes, owner_id=None) -> bytes:
            return self.unwrap(wrapped, aad=aad)

    monkeypatch.setattr(boundary, "get_kms", lambda: _FakeKMS())
    monkeypatch.setattr(boundary, "record_audit", _noop_audit)

    with pytest.raises(RuntimeError):
        async with boundary.open_family_cipher(
            db_session, seed.family_id, _principal(), reason="test"
        ) as cipher:
            captured["dek"] = cipher._dek  # noqa: SLF001 - asserting the buffer is scrubbed
            assert any(captured["dek"])
            raise RuntimeError("boom")

    assert not any(captured["dek"]), "the DEK must be zeroed even when the block raises"


async def _noop_audit(*_a, **_k) -> None:
    return None


def _principal():
    from app.security.principal import Principal

    return Principal.worker("test")


# --- Parser sandbox ------------------------------------------------------------------------

_ROOT = pathlib.Path(__file__).resolve().parents[1]
#: Every sandbox child, and the app modules that one may import. Each parses
#: attacker-supplied bytes (documents / DICOM slices / uploaded meal photos / forwarded emails)
#: on behalf of a parent holding the master key, so they all live under the same rule.
_WORKERS: dict[str, set[str]] = {
    "app/services/sandbox_worker.py": {
        "app.services.extract",
        "app.services.zip_decode",
        "app.services.health_import",
        "app.services.import_issues",
        "app.services.route_import",
        "app.services.image_worker",
        "app.export.dicom_preview_worker",
    },
    "app/services/health_import.py": {
        "app.services.import_issues",
        "app.services.parser_limits",
        "app.services.zip_decode",
    },
    "app/services/route_import.py": {"app.services.parser_limits"},
    "app/services/parser_limits.py": set(),
    "app/services/import_issues.py": set(),
    "app/services/zip_decode.py": {"app.services.decrypt"},
    "app/services/decrypt.py": set(),
    "app/export/dicom_preview_worker.py": set(),
    "app/services/image_worker.py": set(),
    "app/services/mail_split_worker.py": {
        "app.services.inbound_mail.mime_split",
        "app.services.inbound_mail.ics",
    },
}


@pytest.mark.parametrize(("worker", "allowed"), sorted(_WORKERS.items()))
def test_sandbox_worker_never_imports_config_db_or_kms(worker: str, allowed: set[str]) -> None:
    """The sandbox is only as good as what the child pulls into its address space.

    Importing ``app.config`` would read DM_MASTER_KEY out of the environment; importing a
    session factory would hand an attacker a live database connection. This is a static check
    so it fails the moment someone adds a convenient import.
    """
    tree = ast.parse((_ROOT / worker).read_text())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)

    forbidden = {
        name
        for name in imported
        if name.startswith(("app.config", "app.db", "app.security", "app.models"))
    }
    assert not forbidden, f"{worker} must not import {forbidden}"
    # The only app imports it may make are the parsers it exists to run.
    assert {n for n in imported if n.startswith("app.")} <= allowed


def test_sandbox_child_env_carries_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """A full RCE in the parser must not be able to read secrets from /proc/self/environ."""
    from app.services.sandbox import _child_env

    for var in (
        "DM_MASTER_KEY",
        "DM_JWT_SECRET",
        "DM_VAULT_TOKEN",
        "DM_VAULT_SECRET_ID",
        "DM_DATABASE_URL",
        "AWS_SECRET_ACCESS_KEY",
        "POSTGRES_PASSWORD",
    ):
        monkeypatch.setenv(var, "super-secret")
    monkeypatch.setenv("PATH", "/usr/bin")

    env = _child_env()

    assert "super-secret" not in "".join(env.values())
    assert set(env) <= {
        "PATH",
        "LANG",
        "LC_ALL",
        "TESSDATA_PREFIX",
        "TMPDIR",
        "PYTHONPATH",
        "DM_KMS_BACKEND",
        "OMP_NUM_THREADS",
        "ORT_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
    }
    assert env["DM_KMS_BACKEND"] == "none"


def test_sandbox_child_pins_native_thread_pools_to_one() -> None:
    """Regression: RapidOCR's ONNX Runtime backend reserves a large VIRTUAL arena per worker
    thread. With the default thread count (= core count) that reservation exceeds the child's
    RLIMIT_AS and the process dies with SIGSEGV, so OCR silently returned "" for every scan.
    Pinning the native pools to one thread keeps it inside the existing address-space cap with
    no measurable speed loss. Loosening RLIMIT_AS instead would weaken the bomb protection."""
    from app.services.sandbox import _child_env

    env = _child_env()
    for var in ("OMP_NUM_THREADS", "ORT_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        assert env[var] == "1", f"{var} must be pinned to 1 or the OCR child segfaults"


def test_rapidocr_session_pins_onnx_runtime_threads_to_one(monkeypatch) -> None:
    """Regression: ONNX Runtime ignores ORT_NUM_THREADS, so RapidOCR's default (-1) started a
    thread per host core. On a 16-core host the OCR child hit the parser container's
    --pids-limit and aborted, and a scanned PDF parsed as an empty page. The thread counts
    must be set on the engine's own session options."""
    import sys
    import types

    from app.services import extract

    seen: list[dict] = []
    fake = types.ModuleType("rapidocr")
    fake.RapidOCR = lambda params=None: seen.append(params or {}) or object()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rapidocr", fake)
    extract._rapidocr_engine.cache_clear()
    try:
        assert extract._rapidocr_engine() is not None
    finally:
        extract._rapidocr_engine.cache_clear()
    assert seen == [
        {
            "EngineConfig.onnxruntime.intra_op_num_threads": 1,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    ]


async def test_sandbox_child_stdout_survives_a_chatty_parser(monkeypatch):
    import io
    from uuid import UUID

    from app.services.sandbox_worker import run
    from parser_runner.contract import (
        FrameReader,
        JobHeader,
        UploadPart,
        encode_parts,
        frame,
        header_metadata,
        read_result,
    )

    def chatty(*args):
        print("model chatter" * 10000)
        return "Blood pressure 128/82 mmHg", {"method": "text", "completeness": "complete"}

    monkeypatch.setattr("app.services.extract.extract_with_coverage", chatty)
    header = JobHeader(family_id=UUID(int=1))

    async def source():
        yield frame(header_metadata(header))
        for chunk in encode_parts(header, (UploadPart(b"ignored", "text/plain", "source.txt"),)):
            yield chunk

    out = io.BytesIO()
    await run(source(), out)

    async def result():
        yield out.getvalue()

    parsed = await read_result(FrameReader(result()), header)
    assert parsed.text == "Blood pressure 128/82 mmHg"


async def test_sandbox_extracts_text_and_contains_crashes(configured_parser_client):
    from uuid import UUID

    from app.services.documents import extract_text_isolated

    assert "128/82" in await extract_text_isolated(
        "text/plain", "source.txt", b"Blood pressure 128/82 mmHg", family_id=UUID(int=1)
    )
    assert (
        await extract_text_isolated(
            "application/pdf", "source.pdf", b"%PDF-1.4" + bytes(range(256)), family_id=UUID(int=1)
        )
        == ""
    )


# --- In-deployment key service ----------------------------------------------------------------


def test_service_kms_wraps_are_wire_compatible_with_local() -> None:
    """The migration property: `local` → `service` must need NO re-wrap of stored DEKs.

    Both use AES-256-GCM over the same master key with the same `nonce||ciphertext` framing, so
    a wrap made by either must be readable by the other. If this ever diverges, switching
    backends silently bricks every existing family until a rewrap-master pass runs — which is
    exactly the trap Vault's `vault:v1:…` envelope sets, and the reason this backend exists.
    """
    import base64

    import httpx

    from app.security.kms import ServiceKMS

    master = bytes(range(32))
    local = LocalKMS(master)
    server_side = LocalKMS(master)  # stands in for the kms/ process

    def handler(request: httpx.Request) -> httpx.Response:
        body = __import__("json").loads(request.content)
        aad = base64.b64decode(body["aad"])
        if request.url.path.endswith("/wrap"):
            out = server_side.wrap(base64.b64decode(body["dek"]), aad=aad)
            return httpx.Response(200, json={"wrapped": base64.b64encode(out).decode()})
        out = server_side.unwrap(base64.b64decode(body["wrapped"]), aad=aad)
        return httpx.Response(200, json={"dek": base64.b64encode(out).decode()})

    svc = ServiceKMS(url="http://kms:8002", token="t" * 40)
    transport = httpx.MockTransport(handler)
    original = httpx.Client
    try:
        httpx.Client = lambda **kw: original(transport=transport, **kw)  # type: ignore[misc,assignment]
        dek = generate_dek()
        aad = b"family:abc"

        # A wrap the service made, read by LocalKMS — and the reverse.
        assert local.unwrap(svc.wrap(dek, aad=aad), aad=aad) == dek
        assert svc.unwrap(local.wrap(dek, aad=aad), aad=aad) == dek
    finally:
        httpx.Client = original  # type: ignore[misc]


def test_service_kms_requires_url_and_token() -> None:
    from app.security.kms import ServiceKMS

    with pytest.raises(ValueError, match="kms_service_url"):
        ServiceKMS(url="", token="t" * 40)
    with pytest.raises(ValueError, match="kms_service_token"):
        ServiceKMS(url="http://kms:8002", token="")


def test_production_refuses_a_master_key_alongside_the_service_backend() -> None:
    """The whole point is that the app process doesn't hold the key.

    A leftover `DM_MASTER_KEY` — from an `env_file` that feeds every component, or a migration
    from `local` — puts it right back in /proc/self/environ and buys nothing.
    """
    import base64
    import os

    key = base64.b64encode(os.urandom(32)).decode()
    with pytest.raises(RuntimeError, match="DM_MASTER_KEY must NOT be set"):
        _prod_settings(
            kms_backend="service",
            kms_service_url="http://kms:8002",
            kms_service_token="k" * 40,
            master_key=key,
        ).validate_for_production()


def test_production_refuses_a_public_key_service_url() -> None:
    """Unwrapped DEKs travel over this connection — it must stay on the private network."""
    with pytest.raises(RuntimeError, match="looks public"):
        _prod_settings(
            kms_backend="service",
            kms_service_url="https://kms.example.com",
            kms_service_token="k" * 40,
        ).validate_for_production()


def test_production_requires_a_strong_service_token() -> None:
    with pytest.raises(RuntimeError, match="DM_KMS_SERVICE_TOKEN"):
        _prod_settings(
            kms_backend="service", kms_service_url="http://kms:8002", kms_service_token="short"
        ).validate_for_production()


def test_production_accepts_a_correctly_configured_key_service() -> None:
    _prod_settings(
        kms_backend="service",
        kms_service_url="http://kms:8002",
        kms_service_token="k" * 40,
        web_base_url="https://app.example.com",
    ).validate_for_production()  # must not raise


_KMS_OK = dict(
    kms_backend="service",
    kms_service_url="http://kms:8002",
    kms_service_token="k" * 40,
    web_base_url="https://app.example.com",
)


def test_production_refuses_verification_without_a_mail_transport() -> None:
    """Verify-first signup with console mail would strand every new account."""
    with pytest.raises(RuntimeError, match="DM_EMAIL_VERIFICATION"):
        _prod_settings(
            email_verification=True, email_backend="console", **_KMS_OK
        ).validate_for_production()
    with pytest.raises(RuntimeError, match="DM_EMAIL_VERIFICATION"):
        _prod_settings(
            email_verification=True, email_backend="smtp", smtp_host="  ", **_KMS_OK
        ).validate_for_production()


def test_production_refuses_verification_with_uppercase_smtp_backend() -> None:
    """The mail sender selects SMTP only for the exact lowercase backend name."""
    with pytest.raises(RuntimeError, match="DM_EMAIL_VERIFICATION"):
        _prod_settings(
            email_verification=True, email_backend="SMTP", smtp_host="smtp.example.com", **_KMS_OK
        ).validate_for_production()


def test_production_accepts_verification_with_smtp_or_switched_off() -> None:
    _prod_settings(
        email_verification=True, email_backend="smtp", smtp_host="smtp.example.com", **_KMS_OK
    ).validate_for_production()
    # Switching verification off is accepted with invite-only sign-up. Production requires SMTP
    # regardless (the console backend logs links while telling users they were emailed).
    _prod_settings(
        email_verification=False, email_backend="smtp", smtp_host="smtp.example.com", **_KMS_OK
    ).validate_for_production()


def test_production_requires_a_base_url_for_outward_links() -> None:
    """Without it the server mints http://localhost:7401 into share links, invites, password
    reset and every health-provider OAuth redirect, and nothing warns the operator."""
    with pytest.raises(RuntimeError, match="DM_WEB_BASE_URL"):
        _prod_settings(web_base_url="", public_base_url="").validate_for_production()


def test_production_accepts_either_base_url_setting() -> None:
    # Otherwise-valid production config (mirroring test_production_accepts_a_correctly_configured_
    # key_service above) so only the base-url setting under test can fail the assertion — a bare
    # _prod_settings() defaults to kms_backend="local" with no master key, which raises for
    # reasons unrelated to DM_WEB_BASE_URL.
    kms = dict(kms_backend="service", kms_service_url="http://kms:8002", kms_service_token="k" * 40)
    _prod_settings(web_base_url="https://app.eu.example.org", **kms).validate_for_production()
    _prod_settings(public_base_url="https://app.eu.example.org", **kms).validate_for_production()


def test_production_treats_a_whitespace_only_base_url_as_unset() -> None:
    """A bare `DM_WEB_BASE_URL=" "` is truthy — without stripping it would clear this guard
    and mint a broken link built from whitespace (see also tests/test_email.py, which pins
    the same stripping in `web_base_url()` itself)."""
    with pytest.raises(RuntimeError, match="DM_WEB_BASE_URL"):
        _prod_settings(web_base_url="   ", public_base_url="  ").validate_for_production()


_SVC_KMS = dict(
    kms_backend="service",
    kms_service_url="http://kms:8002",
    kms_service_token="k" * 40,
    web_base_url="https://app.example.com",
)


@pytest.mark.parametrize(
    "email",
    [
        dict(email_backend="console", smtp_host="smtp.example.com"),
        # get_email_sender() silently falls back to the console sender without a host.
        dict(email_backend="smtp", smtp_host=""),
    ],
)
def test_production_refuses_the_console_email_backend(email) -> None:
    """The console sender prints live invite/reset/share links (and share-link passwords) to
    stdout while the UI reports them emailed — never acceptable in production."""
    with pytest.raises(RuntimeError, match="DM_EMAIL_BACKEND"):
        _prod_settings(
            **_SVC_KMS,
            deployment_kind="hosted",
            clamav_host="synthetic-clamd",
            malware_scan_fail_closed=True,
            **email,
        ).validate_for_production()


@pytest.mark.parametrize(
    ("rp_id", "origins", "needle"),
    [
        ("localhost", "https://app.example.com", "DM_WEBAUTHN_RP_ID"),
        ("example.com", "http://localhost:7401,http://localhost:7400", "DM_WEBAUTHN_ORIGINS"),
        ("example.com", "https://app.example.com,http://127.0.0.1:7401", "DM_WEBAUTHN_ORIGINS"),
        ("example.com", "https://app.example.com,http://[::1]:7401", "DM_WEBAUTHN_ORIGINS"),
        ("example.com", "", "DM_WEBAUTHN_ORIGINS"),
    ],
)
def test_production_refuses_localhost_webauthn(rp_id, origins, needle) -> None:
    with pytest.raises(RuntimeError, match=needle):
        _prod_settings(
            **_SVC_KMS, webauthn_rp_id=rp_id, webauthn_origins=origins
        ).validate_for_production()


def test_staging_keeps_console_email_and_localhost_webauthn() -> None:
    """Explicit self-host staging may use console mail; hosted deployments cannot."""
    _prod_settings(
        **_SVC_KMS,
        environment="staging",
        email_backend="console",
        smtp_host="",
        webauthn_rp_id="localhost",
        webauthn_origins="http://localhost:7401",
    ).validate_for_production()  # must not raise


# --- Vault KMS -----------------------------------------------------------------------------


def test_vault_binds_the_wrap_to_the_family_via_context() -> None:
    """The per-family binding must survive the move off LocalKMS.

    With LocalKMS that binding is GCM's AAD. Vault transit gets it from `context` on a
    derived key — if this stopped being sent, a wrapped DEK lifted from one family's row
    would unwrap against another and the blast radius would silently become the whole instance.
    """
    kms = VaultKMS(addr="https://vault:8200", key_name="k", token="t")
    enc = kms._payload("encrypt", b"dek-bytes", b"family:abc")  # noqa: SLF001
    dec = kms._payload("decrypt", b"vault:v1:zzz", b"family:abc")  # noqa: SLF001

    import base64

    assert base64.b64decode(enc["context"]) == b"family:abc"
    assert base64.b64decode(dec["context"]) == b"family:abc"
    assert base64.b64decode(enc["plaintext"]) == b"dek-bytes"
    assert dec["ciphertext"] == "vault:v1:zzz"


def test_vault_requires_credentials_and_an_address() -> None:
    with pytest.raises(ValueError, match="vault_addr"):
        VaultKMS(addr="", key_name="k", token="t")
    with pytest.raises(ValueError, match="vault_token"):
        VaultKMS(addr="https://vault:8200", key_name="k")


def test_vault_round_trip_against_a_fake_transport() -> None:
    """End-to-end wrap/unwrap over a stubbed Vault — no network, real client code path."""
    import httpx

    store: dict[str, bytes] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = __import__("json").loads(request.content)
        assert request.headers["X-Vault-Token"] == "root-token"
        if request.url.path.endswith("/encrypt/dek-key"):
            ct = f"vault:v1:{body['plaintext']}"
            store[ct] = body["context"].encode()
            return httpx.Response(200, json={"data": {"ciphertext": ct}})
        # decrypt: refuse if the context doesn't match what was encrypted — this is exactly
        # the binding Vault enforces for a derived key.
        if store.get(body["ciphertext"]) != body["context"].encode():
            return httpx.Response(400, json={"errors": ["context mismatch"]})
        return httpx.Response(200, json={"data": {"plaintext": body["ciphertext"].split(":")[-1]}})

    kms = VaultKMS(addr="https://vault:8200", key_name="dek-key", token="root-token")
    transport = httpx.MockTransport(handler)
    original = httpx.Client
    try:
        httpx.Client = lambda **kw: original(transport=transport, **kw)  # type: ignore[misc,assignment]
        dek = generate_dek()
        wrapped = kms.wrap(dek, aad=b"family:aaa")
        assert wrapped.startswith(b"vault:v1:")
        assert kms.unwrap(wrapped, aad=b"family:aaa") == dek
        with pytest.raises(httpx.HTTPStatusError):
            kms.unwrap(wrapped, aad=b"family:bbb")  # wrong family → refused
    finally:
        httpx.Client = original  # type: ignore[misc]


def test_vault_reuses_one_pooled_client_across_calls() -> None:
    """Vault sits on the hot path — one round trip per crypto boundary open, i.e. per request
    that touches encrypted data. A client per call means a TLS handshake per call, which would
    put tens of milliseconds on every such request. Pin the reuse.
    """
    import httpx

    built: list[int] = []
    real = httpx.Client

    def counting_client(**kw):
        built.append(1)
        return real(transport=httpx.MockTransport(_always_ok), **kw)

    kms = VaultKMS(addr="https://vault:8200", key_name="k", token="t")
    try:
        httpx.Client = counting_client  # type: ignore[misc,assignment]
        for _ in range(5):
            kms.wrap(b"dek", aad=b"family:aaa")
    finally:
        httpx.Client = real  # type: ignore[misc]

    assert len(built) == 1, f"expected one pooled client, built {len(built)}"


def _always_ok(request):
    import httpx

    return httpx.Response(200, json={"data": {"ciphertext": "vault:v1:AAAA"}})


def test_local_and_vault_wraps_are_not_interchangeable() -> None:
    """Switching backends on an existing DB needs a re-wrap pass; make that visible."""
    local = LocalKMS(bytes(range(32)))
    wrapped = local.wrap(generate_dek(), aad=b"family:aaa")
    assert not wrapped.startswith(b"vault:"), "LocalKMS wraps are raw bytes, Vault's are tagged"


# --- Production config guardrails -----------------------------------------------------------


def _prod_settings(**over):
    from app.config import Settings
    from tests.auth_settings import AUTH_SETTINGS

    base = dict(
        **AUTH_SETTINGS,
        environment="production",
        tno_mode="enforce",
        jwt_secret="a-strong-random-secret-value-0123456789",
        master_key="",
        auto_create_schema=False,
        sql_echo=False,
        email_backend="smtp",
        smtp_host="smtp.example.com",
        webauthn_rp_id="example.com",
        webauthn_origins="https://app.example.com",
        # Production must name its client-IP profile; the refusal itself is pinned in
        # tests/test_client_identity_settings.py.
        client_ip_mode="direct",
    )
    base.update(over)
    return Settings(**base)  # type: ignore[arg-type]


def test_production_rejects_plaintext_vault_address() -> None:
    s = _prod_settings(kms_backend="vault", vault_addr="http://vault:8200", vault_token="t")
    with pytest.raises(RuntimeError, match="https"):
        s.validate_for_production()


def test_production_requires_vault_credentials() -> None:
    s = _prod_settings(kms_backend="vault", vault_addr="https://vault:8200")
    with pytest.raises(RuntimeError, match="DM_VAULT_TOKEN"):
        s.validate_for_production()


def test_production_refuses_vault_under_zero_standing_key_custody() -> None:
    """The sign-in keys and worker key epochs live only in the key service; Vault transit
    cannot serve them."""
    s = _prod_settings(kms_backend="vault", vault_addr="https://vault:8200", vault_token="t" * 32)
    with pytest.raises(RuntimeError, match="DM_KMS_BACKEND=vault cannot run with"):
        s.validate_for_production()


def test_production_warns_about_local_kms_unless_explicitly_accepted() -> None:
    """`local` in production puts the master key in the same process as the PDF parser."""
    import base64
    import os

    key = base64.b64encode(os.urandom(32)).decode()
    with pytest.raises(RuntimeError, match="DM_KMS_BACKEND=local"):
        _prod_settings(kms_backend="local", master_key=key).validate_for_production()

    # A single-tenant self-host can opt in; it just has to be a decision someone made.
    _prod_settings(
        kms_backend="local",
        master_key=key,
        allow_local_kms_in_prod=True,
        web_base_url="https://app.example.com",
    ).validate_for_production()


def test_production_refuses_unverified_open_signup() -> None:
    """Without verification an open sign-up takes any address unproven, including an
    operator's DM_SUPERUSER_EMAILS entry before they register it."""
    s = _prod_settings(email_verification=False, signup_mode="open")
    with pytest.raises(RuntimeError, match="DM_SIGNUP_MODE=invite"):
        s.validate_for_production()
    with pytest.raises(RuntimeError) as refused:
        _prod_settings(email_verification=False, signup_mode="invite").validate_for_production()
    assert "DM_SIGNUP_MODE=open" not in str(refused.value)


@pytest.mark.parametrize(
    "jwt_secret",
    [
        "ci-test-only-jwt-secret-not-a-real-secret-0",
        "dossiermd-test-only-jwt-secret-not-a-real-secret",
    ],
)
@pytest.mark.parametrize("environment", ["production", "staging"])
def test_production_refuses_the_published_test_jwt_secrets(environment, jwt_secret) -> None:
    s = _prod_settings(environment=environment, jwt_secret=jwt_secret)
    with pytest.raises(RuntimeError, match="DM_JWT_SECRET is the published test-only value"):
        s.validate_for_production()


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_production_refuses_the_published_test_master_key(environment) -> None:
    import base64

    from app.config import PUBLISHED_TEST_MASTER_KEY

    for key in (PUBLISHED_TEST_MASTER_KEY, base64.b64decode(PUBLISHED_TEST_MASTER_KEY).hex()):
        s = _prod_settings(environment=environment, master_key=key)
        with pytest.raises(RuntimeError, match="DM_MASTER_KEY is the published test-only key"):
            s.validate_for_production()


def test_the_published_test_secrets_still_start_development() -> None:
    from app.config import PUBLISHED_TEST_MASTER_KEY, Settings

    Settings(
        environment="development",
        master_key=PUBLISHED_TEST_MASTER_KEY,
        jwt_secret="ci-test-only-jwt-secret-not-a-real-secret-0",
    ).validate_for_production()


def test_the_database_url_default_carries_no_password() -> None:
    from urllib.parse import urlsplit

    from app.config import Settings

    assert urlsplit(Settings.model_fields["database_url"].default).password is None


# --- Dev CORS allowlist --------------------------------------------------------------------


def test_dev_cors_default_covers_both_loopback_host_forms() -> None:
    """Every dev origin must be listed as BOTH ``localhost`` and ``127.0.0.1``.

    The Vite dev servers bind ``0.0.0.0``, so the same app answers on either host, but a
    browser treats them as separate origins. When the allowlist named only one form, the
    other one's preflight came back ``400 Disallowed CORS origin`` and the browser reported
    "CORS Missing Allow Origin" — the request itself never left the browser, so a signup on
    the wrong host form failed with no server-side trace beyond the rejected OPTIONS.

    Regression: the dev ports moved (5173/5174 -> 7401/7402) and only the ``localhost`` form
    was updated. Reading the class default keeps this independent of any local ``.env``.
    """
    from urllib.parse import urlsplit

    from app.config import Settings

    origins = Settings.model_fields["cors_origins"].default
    ports = {urlsplit(o).port for o in origins}
    assert ports, "sanity: the dev default names at least one origin"
    for port in sorted(ports):
        assert f"http://localhost:{port}" in origins, f"missing localhost form for :{port}"
        assert f"http://127.0.0.1:{port}" in origins, f"missing 127.0.0.1 form for :{port}"


@pytest.mark.parametrize("host,closed", [("", True), ("clamd", False)])
def test_hosted_refuses_missing_or_fail_open_scanner(host, closed):
    from app.config import Settings

    settings = Settings(
        environment="development",
        deployment_kind="hosted",
        clamav_host=host,
        malware_scan_fail_closed=closed,
    )
    with pytest.raises(RuntimeError, match="hosted scanner configuration"):
        settings.validate_for_production()


def test_the_khs_seed_lives_only_with_the_master_key() -> None:
    """With the key service holding the key, the seed of the sign-in keys stays there too."""
    import base64
    import os

    seed = base64.b64encode(os.urandom(32)).decode()
    with pytest.raises(RuntimeError, match="DM_KHS_SEED must NOT be set"):
        _prod_settings(**_SVC_KMS, khs_seed=seed).validate_for_production()


def test_the_khs_seed_defaults_to_the_master_key_and_refuses_a_weak_one() -> None:
    import base64
    import os

    from app.config import Settings

    master, seed = os.urandom(32), os.urandom(32)
    plain = Settings(master_key=base64.b64encode(master).decode())
    assert plain.khs_seed_bytes() == master
    pinned = Settings(
        master_key=base64.b64encode(master).decode(), khs_seed=base64.b64encode(seed).decode()
    )
    assert pinned.khs_seed_bytes() == seed
    weak = Settings(khs_seed=base64.b64encode(bytes(32)).decode())
    with pytest.raises(ValueError, match="DM_KHS_SEED"):
        weak.khs_seed_bytes()


def test_cli_exports_are_written_readable_by_their_owner_only(tmp_path) -> None:
    """``export --out`` / ``archive --out`` hold plaintext health data: never 0644, even over an
    existing world-readable file."""
    import io
    import os
    import stat

    from app import cli

    old = os.umask(0o022)
    try:
        fresh = tmp_path / "export.json"
        cli._emit({"records": []}, str(fresh))
        existing = tmp_path / "archive.zip"
        existing.write_bytes(b"old")
        existing.chmod(0o644)
        cli._write_spool(io.BytesIO(b"zip"), str(existing))
    finally:
        os.umask(old)
    for path in (fresh, existing):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert existing.read_bytes() == b"zip"


def test_connector_storage_and_mail_secrets_never_print() -> None:
    from app.config import Settings

    fields = (
        "withings_client_secret",
        "oura_client_secret",
        "fitbit_client_secret",
        "dexcom_client_secret",
        "strava_client_secret",
        "polar_client_secret",
        "blob_s3_secret_key",
        "smtp_password",
    )
    s = Settings(**{name: f"secret-value-{i}" for i, name in enumerate(fields)})
    shown = repr(s) + str(s.model_dump())
    assert not any(f"secret-value-{i}" in shown for i in range(len(fields)))
