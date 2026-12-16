"""The HTTP sensor and the platform hooks: closed classes only, and never a false integrity alarm."""

import asyncio
import base64
import datetime
import json
import logging
import os
import sys
import uuid
from dataclasses import fields

import httpx
import pytest
import pytest_asyncio
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from starlette.routing import Mount

from app import db
from app.api.v1 import api_v1
from app.config import get_settings
from app.deps import get_redis
from app.main import app, create_app
from app.models import DocumentShareLink
from app.models.family_key import FamilyKey
from app.models.secops import SecopsEvent
from app.observability.middleware import AccessLogMiddleware
from app.security import boundary, kms
from app.security.boundary import open_family_cipher, reissue_recovery_phrase
from app.security.envelope import FamilyCipher, generate_dek
from app.security.kms import KMS, ServiceKMS, VaultKMS
from app.services.proxy_peers import ProxyPeerSet
from app.services.secops import SignalKind, collector, emit, flusher, pseudonym
from app.services.secops.collector import swap_buffer
from tests.capability_client import document_content
from tests.capability_helpers import HandleStore
from tests.crypto_write_cases import PRINCIPAL, seed_crypto_family
from tests.regimen_creation_cases import creation_case  # noqa: F401 -- pytest fixture
from tests.secops_helpers import events
from tests.test_inbound_webhook import _ENV, URL, _basic, _flag_on
from tests.test_share_links import _auth, _ctx, _token_from_url, _upload

K = SignalKind
FAMILY = "11111111-1111-1111-1111-111111111111"
CONTEXT = b"record:1"
PUBLIC_IP = "203.0.113.9"


async def stored(kind: SignalKind | None = None) -> list[SecopsEvent]:
    await flusher.flush_now()
    async with db.SessionLocal() as session:
        return await events(session, kind)


def fresh_app_client(built) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=built, raise_app_exceptions=False), base_url="http://t"
    )


def cipher() -> FamilyCipher:
    return FamilyCipher(family_id=FAMILY, _dek=bytearray(generate_dek()))


def legacy_blob(target: FamilyCipher, plaintext: bytes) -> bytes:
    """Unversioned framing whose first byte reads as v2, so the versioned branch runs first."""
    nonce = bytes([2]) + os.urandom(11)
    aad = target._aad(CONTEXT)
    return nonce + AESGCM(bytes(target._dek)).encrypt(nonce, plaintext, aad)


def flipped(blob: bytes) -> bytes:
    return blob[:-1] + bytes([blob[-1] ^ 1])


def status_error(code: int, url: str = "http://kms:8002/unwrap") -> httpx.HTTPStatusError:
    request = httpx.Request("POST", url)
    return httpx.HTTPStatusError(
        "refused", request=request, response=httpx.Response(code, request=request)
    )


class FailingKMS(KMS):
    def __init__(self, error: Exception) -> None:
        self.error = error

    def wrap(self, dek: bytes, *, aad: bytes, owner_id=None) -> bytes:
        raise self.error

    def unwrap(self, wrapped: bytes, *, aad: bytes, owner_id=None) -> bytes:
        raise self.error


# --- HTTP sensor -------------------------------------------------------------------------


async def test_429_emits_route_class_and_no_path(client, secops_on):
    built = create_app()

    @built.get("/auth/__limited/{value}")
    async def limited(value: str):
        raise HTTPException(429, "slow down")

    async with fresh_app_client(built) as http:
        assert (await http.get(f"/auth/__limited/{PUBLIC_IP}")).status_code == 429

    [row] = await stored(K.RATE_LIMIT_TRIPPED)
    assert row.route_class == "auth"
    assert row.attrs == {}
    assert (row.network_hash, row.coarse_hash, row.target_hash) == (None, None, None)
    assert row.user_id is None


@pytest.mark.parametrize(
    ("path", "probe_class"),
    [
        ("/.env", "dotfile"),
        ("/wp-login.php", "php"),
        ("/phpmyadmin/index", "admin_panel"),
        ("/backup.sql", "backup_file"),
        ("/shared/.git/config", "dotfile"),
    ],
)
async def test_scanner_path_emits_class_and_no_network(client, secops_on, path, probe_class):
    assert (await client.get(path)).status_code == 404

    [row] = await stored(K.PROBE_UNMATCHED)
    assert row.attrs == {"probe_class": probe_class}
    assert (row.network_hash, row.coarse_hash, row.target_hash) == (None, None, None)
    assert await stored(K.LINK_PROBE) == []


async def test_ordinary_404_emits_nothing(client, secops_on):
    token, unit_id, _ = await _ctx(client, "plain404@example.com")
    assert (await client.get("/no/such/page")).status_code == 404
    missing = await client.get(
        f"/families/{unit_id}/documents/{uuid.uuid4()}", headers=_auth(token)
    )
    assert missing.status_code == 404

    assert await stored(K.PROBE_UNMATCHED) == []
    assert await stored(K.LINK_PROBE) == []


async def test_unknown_share_link_emits_link_probe_with_network(client, secops_on):
    assert (await document_content(client, "not-a-real-token")).status_code == 404

    [row] = await stored(K.LINK_PROBE)
    network, coarse = pseudonym.network_keys("127.0.0.1")
    assert (row.network_hash, row.coarse_hash) == (network, coarse)
    assert row.target_hash is None
    assert row.token_hash is None
    assert row.attrs == {}


async def test_expired_link_is_uniform(client, secops_on):
    token, unit_id, self_id = await _ctx(client, "expire-probe@example.com")
    doc_id = await _upload(client, token, unit_id, self_id)
    link = (
        await client.post(
            f"/families/{unit_id}/documents/{doc_id}/share-links",
            json={"expires_in_days": 1, "password_protect": False},
            headers=_auth(token),
        )
    ).json()
    async with db.SessionLocal() as session:
        row = await session.get(DocumentShareLink, uuid.UUID(link["id"]))
        row.expires_at = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(minutes=1)
        await session.commit()

    expired = await document_content(client, _token_from_url(link["url"]))
    unknown = await document_content(client, "never-existed")
    assert expired.status_code == unknown.status_code == 404
    assert expired.json() == unknown.json()

    rows = await stored(K.LINK_PROBE)
    assert sum(row.count for row in rows) == 2
    assert {(row.network_hash, row.token_hash, row.target_hash) for row in rows} == {
        (pseudonym.network_keys("127.0.0.1")[0], None, None)
    }


async def test_serving_a_valid_link_emits_nothing(client, secops_on):
    token, unit_id, self_id = await _ctx(client, "serve@example.com")
    doc_id = await _upload(client, token, unit_id, self_id)
    link = (
        await client.post(
            f"/families/{unit_id}/documents/{doc_id}/share-links",
            json={"expires_in_days": 14, "password_protect": False},
            headers=_auth(token),
        )
    ).json()

    assert (await document_content(client, _token_from_url(link["url"]))).status_code == 200

    assert await stored(K.LINK_PROBE) == []


async def test_capability_404_counts(client, secops_on):
    app.dependency_overrides[get_redis] = HandleStore
    opened = await client.post("/capabilities/open", json={"purpose": "report", "token": "nope"})
    assert opened.status_code == 404, opened.text

    [row] = await stored(K.LINK_PROBE)
    assert row.network_hash == pseudonym.network_keys("127.0.0.1")[0]


async def test_no_stored_row_contains_a_path_or_token(client, secops_on):
    needle = "secret-token-value"
    # The retired token URL is a fixed 410; link probes are capability opens.
    assert (await client.get(f"/shared/{needle}")).status_code == 410
    for path in (f"/shared/{needle}/.env", f"/{needle}.php"):
        assert (await client.get(path)).status_code == 404
    probe = await client.post("/capabilities/open", json={"purpose": "report", "token": needle})
    assert probe.status_code == 404

    rows = await stored()
    assert {row.kind for row in rows} >= {K.LINK_PROBE.value, K.PROBE_UNMATCHED.value}
    for row in rows:
        for column in SecopsEvent.__table__.columns:
            value = getattr(row, column.key)
            if isinstance(value, bytes):
                assert needle.encode() not in value and b"/shared" not in value
            else:
                assert needle not in str(value) and "/shared" not in str(value)


@pytest.fixture
def v1_probe():
    """A route inside the real mount, where `scope["app"]` is no longer the root app."""

    async def probe():
        emit(K.WEBHOOK_FORGED, attrs={"provider": "postmark"})
        return {}

    # Another test on this worker may have started the app, which freezes route registration
    # (app/route_freeze.py). Thaw the mount for the probe and refreeze it as it was.
    router = api_v1.router
    frozen_type = type(router) if hasattr(router, "_frozen_routes") else None
    if frozen_type is not None:
        router.__class__ = frozen_type.__mro__[1]
        del router._frozen_routes
    api_v1.add_api_route("/__secops-probe", probe)
    try:
        yield
    finally:
        router.routes.pop()
        if frozen_type is not None:
            router._frozen_routes = tuple(router.routes)
            router.__class__ = frozen_type


async def test_mounted_api_v1_keeps_verified_identity(client, secops_on, v1_probe, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "client_ip_mode", "caddy")
    # Named peers resolve only on the root app: a fresh read in the mount would fall back to these.
    monkeypatch.setattr(settings, "trusted_proxy_peers", ["service:edge"])
    monkeypatch.setattr(app.state, "client_proxy_peers", ProxyPeerSet(["127.0.0.1"]), raising=False)

    response = await client.get("/api/v1/__secops-probe", headers={"x-forwarded-for": PUBLIC_IP})
    assert response.status_code == 200, response.text

    [row] = await stored(K.WEBHOOK_FORGED)
    assert row.network_hash == pseudonym.network_keys(PUBLIC_IP)[0]
    assert collector.health().blind == 0


async def test_disabled_scope_is_never_bound(monkeypatch):
    from app.audit import context as audit_context

    built = create_app()
    calls = []
    monkeypatch.setattr(collector, "bind_scope", calls.append)
    # The audit context resolves the client for its own columns whatever the switch says; with
    # it stubbed, `identified` shows whether secops itself did any work.
    monkeypatch.setattr(
        audit_context, "_observe", lambda scope: audit_context.AuditRequestContext()
    )

    @built.get("/__scope")
    async def scope_state(request: Request):
        return {
            "bound": collector._SCOPE.get() is not None,
            "identified": "_dossiermd_client_identity" in request.scope,
        }

    async with fresh_app_client(built) as http:
        response = await http.get("/__scope")

    assert response.json() == {"bound": False, "identified": False}
    assert calls == []


async def test_scope_is_bound_for_the_request_and_released_after_a_crash(secops_on):
    built = create_app()
    seen = []

    @built.get("/__crash")
    async def crash(request: Request):
        seen.append(collector._SCOPE.get()["path"])
        raise ValueError("boom")

    async with fresh_app_client(built) as http:
        assert (await http.get("/__crash")).status_code == 500

    assert seen == ["/__crash"]
    assert collector._SCOPE.get() is None


@pytest.mark.parametrize("kind", ["websocket", "lifespan"])
async def test_only_http_scopes_are_bound(secops_on, kind):
    seen = []

    async def inner(scope, receive, send):
        seen.append(collector._SCOPE.get())

    await AccessLogMiddleware(inner)({"type": kind}, None, None)

    assert seen == [None]


def _explode(*_args, **_kwargs):
    raise RuntimeError("sensor down")


FAULT_SITES = [
    "app.services.ratelimit.client_identity",
    "app.services.secops.collector.bind_scope",
    "app.services.secops.route_class.classify_route",
    "app.services.secops.route_class.classify_probe",
]


@pytest.mark.parametrize("site", FAULT_SITES)
async def test_a_sensor_fault_never_fails_the_request(secops_on, monkeypatch, site):
    built = create_app()

    @built.get("/__healthy")
    async def healthy():
        return {"ok": True}

    monkeypatch.setattr(site, _explode)
    if site == "app.services.ratelimit.client_identity":
        # The audit context (app/audit/context.py) reads the same helper for its own columns
        # and is not a secops sensor; this test is about the secops call sites only.
        from app.audit import context as audit_context

        monkeypatch.setattr(
            audit_context, "_observe", lambda scope: audit_context.AuditRequestContext()
        )
    # Raising transport: an exception out of the outer middleware fails this test.
    async with AsyncClient(transport=ASGITransport(app=built), base_url="http://t") as http:
        assert (await http.get("/__healthy")).status_code == 200
        assert (await http.get("/.env")).status_code == 404

    assert collector._SCOPE.get() is None


async def test_a_sensor_fault_logs_the_class_and_no_url(secops_on, monkeypatch, caplog):
    built = create_app()
    monkeypatch.setattr("app.services.secops.route_class.classify_route", _explode)

    with caplog.at_level(logging.ERROR, logger="dossiermd.errors"):
        async with fresh_app_client(built) as http:
            await http.get("/secret-token-value.php")

    [record] = [r for r in caplog.records if r.name == "dossiermd.errors"]
    assert "RuntimeError" in record.getMessage()
    assert "sensor down" not in record.getMessage()
    assert "secret-token-value" not in record.getMessage()


async def test_a_failing_wrapper_reaches_the_collector_health(secops_on, monkeypatch):
    built = create_app()

    @built.get("/__healthy")
    async def healthy():
        return {"ok": True}

    monkeypatch.setattr("app.services.secops.route_class.classify_route", _explode)
    async with AsyncClient(transport=ASGITransport(app=built), base_url="http://t") as http:
        reply = await http.get("/__healthy")

    assert (reply.status_code, reply.json()) == (200, {"ok": True})
    assert collector.health().degraded == 1
    assert collector.take_unreported() == (True, False)


async def test_a_failing_fault_note_never_fails_the_request(secops_on, monkeypatch):
    built = create_app()

    @built.get("/__healthy")
    async def healthy():
        return {"ok": True}

    monkeypatch.setattr("app.services.secops.route_class.classify_route", _explode)
    monkeypatch.setattr("app.services.secops.collector.note_fault", _explode)
    async with AsyncClient(transport=ASGITransport(app=built), base_url="http://t") as http:
        assert (await http.get("/__healthy")).status_code == 200


# --- FamilyCipher ------------------------------------------------------------------------


def test_first_invalid_tag_on_legacy_blob_does_not_emit(secops_on):
    target = cipher()
    assert target.decrypt(legacy_blob(target, b"old"), context=CONTEXT) == b"old"
    assert swap_buffer() == []


@pytest.mark.parametrize("framing", ["versioned", "legacy"])
def test_final_failure_emits_once(secops_on, framing):
    target = cipher()
    if framing == "versioned":
        blob = target.encrypt(b"value", context=CONTEXT)
    else:
        blob = bytes([9]) + legacy_blob(target, b"value")[1:]

    with pytest.raises(InvalidTag):
        target.decrypt(flipped(blob), context=CONTEXT)

    [row] = swap_buffer()
    assert row.kind == K.CIPHER_AUTH_FAILED.value
    assert row.count == 1
    assert row.target_hash == pseudonym.target_hash(FAMILY)
    assert row.network_hash is None


def test_wrong_context_is_an_auth_failure_too(secops_on):
    target = cipher()
    with pytest.raises(InvalidTag):
        target.decrypt_str(target.encrypt_str("value", context=CONTEXT), context=b"record:2")
    assert [row.kind for row in swap_buffer()] == [K.CIPHER_AUTH_FAILED.value]


def test_expected_failure_is_silent(secops_on):
    target = cipher()
    blob = flipped(target.encrypt_str("value", context=CONTEXT))
    with pytest.raises(InvalidTag):
        target.decrypt(blob, context=CONTEXT, expected=True)
    with pytest.raises(InvalidTag):
        target.decrypt_str(blob, context=CONTEXT, expected=True)
    assert swap_buffer() == []


def test_decrypt_str_forwards_expected(monkeypatch):
    target = cipher()
    blob = target.encrypt_str("value", context=CONTEXT)
    original = FamilyCipher.decrypt
    seen = []

    def spy(self, blob, *, context=b"", **options):
        seen.append(options)
        return original(self, blob, context=context, **options)

    monkeypatch.setattr(FamilyCipher, "decrypt", spy)

    assert target.decrypt_str(blob, context=CONTEXT) == "value"
    assert target.decrypt_str(blob, context=CONTEXT, expected=True) == "value"
    assert seen == [{"expected": False}, {"expected": True}]


def test_a_good_decrypt_emits_nothing(secops_on):
    target = cipher()
    assert target.decrypt_str(target.encrypt_str("ok", context=CONTEXT), context=CONTEXT) == "ok"
    assert swap_buffer() == []


def test_emit_failure_never_masks_invalid_tag(secops_on, monkeypatch):
    def explode(*_args, **_kwargs):
        raise RuntimeError("sensor down")

    monkeypatch.setattr("app.services.secops.emit", explode)
    target = cipher()
    with pytest.raises(InvalidTag):
        target.decrypt(flipped(target.encrypt(b"value", context=CONTEXT)), context=CONTEXT)


def test_secops_import_failure_never_masks_invalid_tag(secops_on, monkeypatch):
    target = cipher()
    blob = flipped(target.encrypt(b"value", context=CONTEXT))
    monkeypatch.setitem(sys.modules, "app.services.secops", None)
    with pytest.raises(InvalidTag):
        target.decrypt(blob, context=CONTEXT)


async def test_tampered_regimen_review_token_is_silent(creation_case, secops_on):  # noqa: F811
    case = creation_case
    await case.create()
    refused = await case.client.post(
        case.url, json=case.body(dose=10), headers=case.auth("review-key")
    )
    assert refused.status_code == 409
    version = refused.json()["detail"]["review_version"]
    raw = base64.urlsafe_b64decode(version.encode())
    tampered = base64.urlsafe_b64encode(flipped(raw)).decode()

    stale = await case.client.post(
        case.url,
        json={**case.body(dose=10), "confirm_duplicate": True, "review_version": tampered},
        headers=case.auth("stale-key"),
    )

    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "regimen_duplicate_review_changed"
    assert await stored(K.CIPHER_AUTH_FAILED) == []


# --- KMS ---------------------------------------------------------------------------------


def test_kms_400_and_invalid_tag_are_integrity():
    assert kms.is_integrity_failure(InvalidTag())
    assert kms.is_integrity_failure(status_error(400))
    assert kms.is_integrity_failure(status_error(400, "http://vault:8200/v1/transit/decrypt/dek"))


@pytest.mark.parametrize(
    "url",
    [
        "http://vault:8200/v1/auth/approle/login",
        "http://vault:8200/v1/transit/encrypt/dek",
        "http://kms:8002/wrap",
    ],
)
def test_a_400_from_any_other_call_is_not_integrity(url):
    assert not kms.is_integrity_failure(status_error(400, url))


@pytest.mark.parametrize("code", [401, 403, 404, 429, 500, 502, 503])
def test_kms_outage_is_not(code):
    assert not kms.is_integrity_failure(status_error(code))


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("down"),
        httpx.ReadTimeout("slow"),
        TimeoutError(),
        OSError("reset"),
        ValueError("not a tag"),
    ],
)
def test_kms_transport_failure_is_not(error):
    assert not kms.is_integrity_failure(error)


def vault_kms(handler, *, mount: str = "transit") -> VaultKMS:
    """AppRole mode, with a leased token already cached so the first call re-logs in on a 403."""
    remote = VaultKMS(
        addr="http://vault:8200", key_name="dek", mount=mount, role_id="role", secret_id="secret"
    )
    remote._cached_token = "lapsed"
    remote._aclient = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    remote._aclient_loop = asyncio.get_running_loop()
    return remote


def expired_approle(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/v1/auth/approle/login":
        return httpx.Response(400, json={"errors": ["invalid role or secret ID"]})
    return httpx.Response(403, json={"errors": ["permission denied"]})


def refused_ciphertext(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(400, json={"errors": ["invalid ciphertext: unable to decrypt"]})


async def test_vault_login_400_is_an_outage():
    with pytest.raises(httpx.HTTPStatusError) as caught:
        await vault_kms(expired_approle).unwrap_async(b"vault:v1:abc", aad=b"family:x")

    assert caught.value.response.status_code == 400
    assert not kms.is_integrity_failure(caught.value)


@pytest.mark.parametrize("mount", ["transit", "secrets/dm-transit"])
async def test_vault_decrypt_400_is_integrity(mount):
    with pytest.raises(httpx.HTTPStatusError) as caught:
        await vault_kms(refused_ciphertext, mount=mount).unwrap_async(
            b"vault:v1:abc", aad=b"family:x"
        )

    assert kms.is_integrity_failure(caught.value)


async def test_service_unwrap_400_is_integrity():
    remote = ServiceKMS(url="http://kms:8002", token="t" * 40)
    remote._aclient = httpx.AsyncClient(transport=httpx.MockTransport(refused_ciphertext))
    remote._aclient_loop = asyncio.get_running_loop()

    with pytest.raises(httpx.HTTPStatusError) as caught:
        await remote.unwrap_async(b"wrapped", aad=b"family:x")

    assert kms.is_integrity_failure(caught.value)


@pytest_asyncio.fixture
async def seeded(db_session):
    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    return seed


async def _open(session, family_id) -> None:
    async with open_family_cipher(session, family_id, PRINCIPAL, reason="test"):
        pass


async def _reissue(session, family_id) -> None:
    await reissue_recovery_phrase(session, family_id, actor_id=str(uuid.uuid4()))


@pytest.mark.parametrize("site", [_open, _reissue])
async def test_tampered_wrap_reports_integrity_and_reraises(db_session, seeded, secops_on, site):
    wrapped = await db_session.scalar(
        select(FamilyKey.wrapped_dek).where(FamilyKey.family_id == seeded.family_id)
    )
    await db_session.execute(
        update(FamilyKey)
        .where(FamilyKey.family_id == seeded.family_id)
        .values(wrapped_dek=flipped(wrapped))
    )
    await db_session.commit()

    with pytest.raises(InvalidTag):
        await site(db_session, seeded.family_id)

    [row] = swap_buffer()
    assert row.kind == K.KMS_INTEGRITY.value
    assert row.count == 1
    assert row.target_hash == pseudonym.target_hash(str(seeded.family_id))
    assert row.network_hash is None


@pytest.mark.parametrize("site", [_open, _reissue])
@pytest.mark.parametrize("error", [httpx.ConnectError("down"), status_error(503)])
async def test_kms_outage_reports_nothing(db_session, seeded, secops_on, monkeypatch, site, error):
    monkeypatch.setattr(boundary, "get_kms", lambda: FailingKMS(error))

    with pytest.raises(type(error)):
        await site(db_session, seeded.family_id)

    assert swap_buffer() == []


async def test_service_kms_400_reports_integrity(db_session, seeded, secops_on, monkeypatch):
    monkeypatch.setattr(boundary, "get_kms", lambda: FailingKMS(status_error(400)))

    with pytest.raises(httpx.HTTPStatusError):
        await _open(db_session, seeded.family_id)

    assert [row.kind for row in swap_buffer()] == [K.KMS_INTEGRITY.value]


@pytest.mark.parametrize("site", [_open, _reissue])
async def test_expired_approle_reports_nothing(db_session, seeded, secops_on, monkeypatch, site):
    await db_session.execute(
        update(FamilyKey)
        .where(FamilyKey.family_id == seeded.family_id)
        .values(wrapped_dek=b"vault:v1:abc")
    )
    await db_session.commit()
    monkeypatch.setattr(boundary, "get_kms", lambda: vault_kms(expired_approle))

    with pytest.raises(httpx.HTTPStatusError):
        await site(db_session, seeded.family_id)

    assert swap_buffer() == []


@pytest.mark.parametrize(
    "fault",
    [
        lambda patch: patch.setattr("app.services.secops.emit", _explode),
        lambda patch: patch.setitem(sys.modules, "app.services.secops", None),
        lambda patch: patch.setattr(boundary, "is_integrity_failure", _explode),
    ],
    ids=["emit", "import", "classifier"],
)
@pytest.mark.parametrize("site", [_open, _reissue])
async def test_a_sensor_fault_never_masks_the_unwrap_failure(
    db_session, seeded, secops_on, monkeypatch, site, fault
):
    monkeypatch.setattr(boundary, "get_kms", lambda: FailingKMS(InvalidTag()))
    fault(monkeypatch)

    with pytest.raises(InvalidTag):
        await site(db_session, seeded.family_id)


# --- Webhooks ----------------------------------------------------------------------------


@pytest_asyncio.fixture
async def postmark_on(client, monkeypatch):
    for key, value in {**_ENV, "DM_SECOPS_ENABLED": "true"}.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    await _flag_on()
    yield
    for key in (*_ENV, "DM_SECOPS_ENABLED", "DM_INBOUND_POSTMARK_IPS"):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()


async def test_postmark_bad_auth(client, postmark_on):
    refused = await client.post(URL, json={}, headers=_basic(password="wrong"))
    assert refused.status_code == 401

    [row] = await stored(K.WEBHOOK_FORGED)
    assert row.attrs == {"provider": "postmark"}
    assert row.network_hash == pseudonym.network_keys("127.0.0.1")[0]


async def test_postmark_unlisted_source_address(client, postmark_on, monkeypatch):
    monkeypatch.setenv("DM_INBOUND_POSTMARK_IPS", PUBLIC_IP)
    get_settings.cache_clear()

    assert (await client.post(URL, json={}, headers=_basic())).status_code == 403

    [row] = await stored(K.WEBHOOK_FORGED)
    assert row.attrs == {"provider": "postmark"}


async def test_postmark_good_auth_is_no_forgery(client, postmark_on):
    accepted = await client.post(URL, content=json.dumps([]).encode(), headers=_basic())
    assert accepted.status_code != 401
    assert await stored(K.WEBHOOK_FORGED) == []


async def test_postmark_off_is_no_forgery(client, secops_on):
    assert (await client.post(URL, json={}, headers=_basic())).status_code == 404
    assert await stored(K.WEBHOOK_FORGED) == []


# --- Sanity on the helpers above ---------------------------------------------------------


def test_every_event_column_is_scanned_by_the_privacy_test():
    columns = {column.key for column in SecopsEvent.__table__.columns}
    pending = {field.name for field in fields(collector.PendingEvent)}
    assert pending <= columns


def test_the_mount_under_test_is_the_public_api():
    mounts = [route for route in app.routes if isinstance(route, Mount)]
    assert any(route.path == "/api/v1" and route.app is api_v1 for route in mounts)
