"""Typed open exchange, hash-only handles and their uniform refusals."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.services import capabilities as caps
from app.services import ratelimit as limits
from app.services.share_link import hash_token
from tests.capability_helpers import NOW, HandleStore, auth, link_token, open_handle, register
from tests.edition import hosted, hosted_cases
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)
from tests.target_policy_helpers import hosted_billing_on

pytestmark = pytest.mark.usefixtures("enforced_mode")


@pytest.fixture
def store():
    from app.deps import get_redis
    from app.main import app

    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    return handles


async def _report_link(client, *, days: int = 7, password: bool = False) -> tuple[str, str]:
    token, unit, me = await register(client, f"rep-{uuid.uuid4().hex[:8]}@example.com")
    created = await mint_report_link(
        client, unit, me, {"expires_in_days": days, "password_protect": password}, auth(token)
    )
    assert created.status_code == 201, created.text
    return link_token(created.json()["url"]), created.json()["id"]


def _freeze(monkeypatch, at: dt.datetime) -> None:
    from app.services import report_share, share_link

    for module in (caps, report_share, share_link):
        monkeypatch.setattr(module, "_now", lambda: at)


async def _expire_report(link_id: str, at: dt.datetime) -> None:
    import app.db as db
    from app.models.report import ProfileShareLink

    async with db.SessionLocal() as session:
        link = await session.get(ProfileShareLink, uuid.UUID(link_id))
        link.expires_at = at
        await session.commit()


async def test_handle_is_hashed_bounded_and_open_does_not_consume(client, store, monkeypatch):
    raw, link_id = await _report_link(client)
    await _expire_report(link_id, NOW + dt.timedelta(seconds=90))
    _freeze(monkeypatch, NOW)
    first = await client.post("/capabilities/open", json={"purpose": "report", "token": raw})
    second = await client.post("/capabilities/open", json={"purpose": "report", "token": raw})
    assert first.status_code == second.status_code == 200, first.text
    assert set(first.json()) == {"handle", "expires_at"}
    assert first.json()["handle"] != second.json()["handle"]
    handle = first.json()["handle"]
    key = "capability:v1:handle:" + hashlib.sha256(handle.encode()).hexdigest()
    stored = await store.get(key)
    assert stored is not None
    assert raw.encode() not in stored and handle.encode() not in stored
    assert json.loads(stored)["record_id"] == link_id
    assert 0 < await store.pttl(key) <= 90000
    assert first.json()["expires_at"] == "2026-10-16T12:01:30Z"
    assert "no-store" in first.headers["cache-control"]
    # Opening is not consumption: the original link still opens and still reads.
    import app.db as db
    from app.models.report import ProfileShareLink

    async with db.SessionLocal() as session:
        link = await session.get(ProfileShareLink, uuid.UUID(link_id))
        assert link.revoked_at is None and link.last_accessed_at is None


async def test_ttl_caps_at_ten_minutes_and_reads_never_extend_it(client, store, monkeypatch):
    raw, _ = await _report_link(client)
    _freeze(monkeypatch, NOW - dt.timedelta(days=1))
    opened = await client.post("/capabilities/open", json={"purpose": "report", "token": raw})
    assert opened.status_code == 200, opened.text
    handle = opened.json()["handle"]
    key = "capability:v1:handle:" + hashlib.sha256(handle.encode()).hexdigest()
    assert await store.pttl(key) == 600_000
    for _ in range(3):
        meta = await client.post(
            "/capabilities/report/meta", json={}, headers={"X-Capability-Handle": handle}
        )
        assert meta.status_code == 200, meta.text
    assert await store.pttl(key) == 600_000
    _freeze(monkeypatch, NOW - dt.timedelta(days=1) + dt.timedelta(seconds=600))
    expired = await client.post(
        "/capabilities/report/meta", json={}, headers={"X-Capability-Handle": handle}
    )
    assert expired.status_code == 404
    assert expired.json() == {"detail": {"code": "capability_unavailable"}}


async def test_original_expiry_equality_mints_nothing(client, store, monkeypatch):
    raw, link_id = await _report_link(client)
    await _expire_report(link_id, NOW)
    _freeze(monkeypatch, NOW)
    response = await client.post("/capabilities/open", json={"purpose": "report", "token": raw})
    assert response.status_code == 404
    assert not store.handle_keys()


@pytest.mark.parametrize(
    "case", ["random", "expired", "revoked", "wrong_purpose", "removed_subject"]
)
async def test_unavailable_authority_is_one_404_without_keys(client, store, monkeypatch, case):
    raw, link_id = await _report_link(client)
    purpose = "report"
    if case == "random":
        raw = "R" + uuid.uuid4().hex * 2
    elif case == "expired":
        await _expire_report(link_id, dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1))
    elif case == "revoked":
        import app.db as db
        from app.models.report import ProfileShareLink

        async with db.SessionLocal() as session:
            (await session.get(ProfileShareLink, uuid.UUID(link_id))).revoked_at = dt.datetime.now(
                dt.UTC
            )
            await session.commit()
    elif case == "wrong_purpose":
        purpose = "document"
    else:
        import app.db as db
        from app.models.report import ProfileShareLink

        async with db.SessionLocal() as session:
            await session.delete(await session.get(ProfileShareLink, uuid.UUID(link_id)))
            await session.commit()
    before = dict(store.values)
    response = await client.post("/capabilities/open", json={"purpose": purpose, "token": raw})
    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "capability_unavailable"}}
    assert raw not in response.text
    assert store.values == before


@pytest.mark.parametrize(
    "body",
    [
        {"purpose": "report", "token": "a" * 4097},
        {"purpose": "report", "token": "é" * 2049},
        {"purpose": "report", "token": ""},
        {"purpose": "Reset", "token": "x"},
        {"purpose": "unknown", "token": "x"},
        {"purpose": "report", "token": ["x"]},
        {"purpose": "report", "token": 7},
        {"purpose": "report", "token": "x", "extra": "x"},
        {"purpose": "report"},
    ],
)
async def test_open_bounds_refuse_with_422_and_no_echo(client, store, body):
    sentinel = "OPENSENTINEL" + uuid.uuid4().hex
    if isinstance(body.get("extra"), str):
        body = {**body, "extra": sentinel}
    response = await client.post("/capabilities/open", json=body)
    assert response.status_code == 422
    assert sentinel not in response.text and "é" * 10 not in response.text
    assert not store.gets and not store.handle_keys()


async def test_open_accepts_exactly_4096_ascii_bytes_without_lookup_success(client, store):
    response = await client.post(
        "/capabilities/open", json={"purpose": "report", "token": "a" * 4096}
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    "raw",
    [
        b'{"purpose":"report","purpose":"intake","token":"x"}',
        b'{"purpose":"report","token":"\\ud800"}',
    ],
)
async def test_duplicate_keys_and_lone_surrogates_are_422(client, store, raw):
    response = await client.post(
        "/capabilities/open", content=raw, headers={"content-type": "application/json"}
    )
    assert response.status_code == 422
    assert not store.handle_keys()


def test_the_ten_mailed_capability_purposes():
    # Reset rides the password_reset seam.
    from typing import get_args

    from app.schemas import CapabilityPurpose

    assert set(get_args(CapabilityPurpose)) == {
        "invite",
        "verify_email",
        "reset",
        "signin",
        "intake",
        "report",
        "document",
        "support",
        "gift",
        "sender_confirmation",
    }


ALL_PURPOSES = (
    "invite",
    "verify_email",
    "reset",
    "signin",
    "intake",
    "report",
    "document",
    "support",
    "gift",
    "sender_confirmation",
)


def _features(monkeypatch, on: bool) -> None:
    """Billing, email verification and email-in either all on or all off: a disabled
    feature must read exactly like unknown authority."""
    if on:
        hosted_billing_on(monkeypatch)
    monkeypatch.setattr("app.services.email_verification.verification_enabled", lambda: on)
    monkeypatch.setattr("app.services.inbound_mail.gate.email_in_configured", lambda *a: on)
    monkeypatch.setattr("app.api.capabilities.email_in_configured", lambda *a: on)


def _shape(response) -> tuple:  # type: ignore[no-untyped-def]
    return (
        response.status_code,
        response.content,
        response.headers.get("cache-control"),
        response.headers.get("pragma"),
        response.headers.get("content-type"),
    )


UNAVAILABLE_SHAPE = (
    404,
    b'{"detail":{"code":"capability_unavailable"}}',
    "no-store",
    "no-cache",
    "application/json",
)


@pytest.mark.parametrize("features", [True, False], ids=["features_on", "features_off"])
async def test_open_refusal_is_identical_for_every_purpose(client, store, monkeypatch, features):
    """No oracle: unknown, expired and live-but-other-purpose tokens get byte-identical
    refusals from every purpose's opener, with or without its feature, and write no key."""
    live_report, _ = await _report_link(client)
    expired_report, expired_id = await _report_link(client)
    await _expire_report(expired_id, dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1))
    from tests.test_capability_actions import _intake

    live_intake = (await _intake(client, password=False))["token"]
    from typing import get_args

    from app.schemas import CapabilityPurpose

    assert sorted(get_args(CapabilityPurpose)) == sorted(ALL_PURPOSES)
    _features(monkeypatch, features)  # after sign-up: verification would hold it
    before = dict(store.values)
    shapes = {}
    # Reset handles exist only in enforce; prepare answers its mode signal for every token
    # (tests/test_capability_reset.py::test_prepare_reset_open_is_one_mode_signal_for_every_token).
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "session_mode", "enforce")
    for purpose in ALL_PURPOSES:
        tokens = {
            "random": "R" + uuid.uuid4().hex * 2,
            "expired": expired_report,
            "other_purpose": live_intake if purpose == "report" else live_report,
        }
        if purpose == "intake":
            tokens["other_purpose"] = live_report
        for case, token in tokens.items():
            response = await client.post(
                "/capabilities/open", json={"purpose": purpose, "token": token}
            )
            shapes[(purpose, case)] = _shape(response)
    assert set(shapes.values()) == {UNAVAILABLE_SHAPE}, {
        k: v for k, v in shapes.items() if v != UNAVAILABLE_SHAPE
    }
    assert not store.handle_keys()
    assert {k for k in store.values if k.startswith(caps._HANDLE_PREFIX)} == {
        k for k in before if k.startswith(caps._HANDLE_PREFIX)
    }


# The purposes whose actions the hosted extension serves; the core has no such routes.
HOSTED_PURPOSES = {"support", "gift"}

# Every handle action with a body its schema accepts, so only the handle decides.
_ALL_ACTIONS: tuple[tuple[str, str, dict], ...] = (
    ("invite", "/capabilities/invite/preview", {}),
    ("invite", "/capabilities/invite/accept", {}),
    ("verify_email", "/capabilities/verify_email/confirm", {}),
    ("reset", "/capabilities/reset/confirm", {"new_password": "a long unrelated passphrase"}),
    ("signin", "/capabilities/signin/exchange", {"stage": "primary"}),
    ("intake", "/capabilities/intake/meta", {}),
    ("intake", "/capabilities/intake/catalog", {}),
    ("intake", "/capabilities/intake/submit", {"answers": {}}),
    ("report", "/capabilities/report/meta", {}),
    ("report", "/capabilities/report/content", {}),
    ("report", "/capabilities/report/sealed", {}),
    ("document", "/capabilities/document/meta", {}),
    ("document", "/capabilities/document/content", {}),
    ("document", "/capabilities/document/sealed", {}),
    ("support", "/capabilities/support/thread", {}),
    ("support", "/capabilities/support/messages", {"body": "hello"}),
    ("support", "/capabilities/support/close", {}),
    ("gift", "/capabilities/gift/meta", {}),
    ("gift", "/capabilities/gift/claim", {}),
    ("sender_confirmation", "/capabilities/sender_confirmation/confirm", {}),
)
_ACTIONS = tuple(a for a in _ALL_ACTIONS if hosted() or a[0] not in HOSTED_PURPOSES)


def test_action_inventory_covers_every_handle_route():
    from tests.test_capability_policy import CAPABILITY_ROUTES

    routes = {
        path
        for path in CAPABILITY_ROUTES
        if path != "/capabilities/open" and (hosted() or path.split("/")[2] not in HOSTED_PURPOSES)
    }
    assert {path for _, path, _ in _ACTIONS} == routes
    assert {purpose for purpose, _, _ in _ACTIONS} == {
        purpose for purpose in ALL_PURPOSES if hosted() or purpose not in HOSTED_PURPOSES
    }


@pytest.mark.parametrize("features", [True, False], ids=["features_on", "features_off"])
async def test_action_refusal_is_identical_for_unknown_expired_and_other_purpose_handles(
    client, store, monkeypatch, features
):
    """All 20 handle actions across the ten purposes: a random handle, a malformed one, an
    expired live handle and a live handle of another purpose read exactly alike."""
    import base64
    import secrets

    owner, unit, _ = await register(client, f"u-{uuid.uuid4().hex[:8]}@example.com")
    report_raw, _ = await _report_link(client)
    from tests.test_capability_actions import _intake

    intake_raw = (await _intake(client, password=False))["token"]
    report_handle = await open_handle(client, "report", report_raw)
    intake_handle = await open_handle(client, "intake", intake_raw)
    # A handle that was live but whose own deadline has now passed.
    start = dt.datetime.now(dt.UTC)
    _freeze(monkeypatch, start)
    expiring = await open_handle(client, "report", report_raw)
    _freeze(monkeypatch, start + dt.timedelta(seconds=601))
    _features(monkeypatch, features)  # after sign-up: verification would hold it
    nonce = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    shapes = {}
    for purpose, path, body in _ACTIONS:
        body = dict(body)
        if path.endswith("/signin/exchange"):
            body["preauth_nonce"] = nonce
        if path.endswith("/gift/claim"):
            body["family_id"] = unit
        handles = {
            "random": base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode(),
            "malformed": "not-a-handle",
            "missing": None,
            "expired": expiring,
            "other_purpose": intake_handle if purpose == "report" else report_handle,
        }
        for case, handle in handles.items():
            headers = auth(owner)
            if handle is not None:
                headers["X-Capability-Handle"] = handle
            response = await client.post(path, json=body, headers=headers)
            shapes[(path, case)] = _shape(response)
    assert set(shapes.values()) == {UNAVAILABLE_SHAPE}, {
        k: v for k, v in shapes.items() if v != UNAVAILABLE_SHAPE
    }


async def test_authority_retired_after_open_reads_like_unknown_authority(
    client, store, monkeypatch
):
    """A live handle whose original authority was revoked, voided or expired after the
    open answers its actions with the same bytes as a random handle."""
    import app.db as db
    from app.models.inbound_mail import TrustedSender
    from app.models.intake import IntakeLink
    from app.models.report import ProfileShareLink
    from tests.capability_helpers import seed_sender
    from tests.test_capability_actions import _intake

    owner, unit, _ = await register(client, f"u-{uuid.uuid4().hex[:8]}@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=auth(owner))).json()["id"])
    report_raw, report_id = await _report_link(client)
    intake = await _intake(client, password=False)
    gifts = hosted_cases("capability_cases")
    if gifts is not None:
        gift_raw, gift_id = await gifts.seed_gift()
    sender_raw, sender_id = await seed_sender(user_id, expires_in=dt.timedelta(hours=1))
    _features(monkeypatch, True)
    handles = {
        "report": await open_handle(client, "report", report_raw),
        "intake": await open_handle(client, "intake", intake["token"]),
        "sender_confirmation": await open_handle(client, "sender_confirmation", sender_raw),
    }
    if gifts is not None:
        handles["gift"] = await open_handle(client, "gift", gift_raw)
    now = dt.datetime.now(dt.UTC)
    async with db.SessionLocal() as session:
        (await session.get(ProfileShareLink, uuid.UUID(report_id))).revoked_at = now
        link = await session.scalar(
            select(IntakeLink).where(IntakeLink.token_hash == hash_token(intake["token"]))
        )
        link.revoked_at = now
        if gifts is not None:
            await gifts.void_gift(session, gift_id)
        (await session.get(TrustedSender, sender_id)).confirm_expires_at = now
        await session.commit()
    shapes = {}
    for purpose, path, body in _ACTIONS:
        if purpose not in handles:
            continue
        body = dict(body)
        if path.endswith("/gift/claim"):
            body["family_id"] = unit
        headers = {**auth(owner), "X-Capability-Handle": handles[purpose]}
        shapes[path] = _shape(await client.post(path, json=body, headers=headers))
    # intake ×3, report ×3 (meta, content, sealed), sender ×1, and gift ×2 when hosted
    assert len(shapes) == (9 if gifts is not None else 7)
    assert set(shapes.values()) == {UNAVAILABLE_SHAPE}, {
        k: v for k, v in shapes.items() if v != UNAVAILABLE_SHAPE
    }


@pytest.mark.parametrize(
    "handle",
    [
        None,
        "",
        "short",
        "A" * 44,
        "A" * 42 + "B",  # nonzero padding bits: not the canonical encoding of 32 bytes
        "A" * 42 + "=",
        "A" * 42 + "+",
        ("\u00c4" * 43).encode("latin-1"),
    ],
)
async def test_malformed_handles_refuse_before_any_store_key(client, store, handle):
    headers = {} if handle is None else {"X-Capability-Handle": handle}
    response = await client.post("/capabilities/report/meta", json={}, headers=headers)
    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "capability_unavailable"}}
    assert store.gets == []


async def test_random_handles_allocate_no_keys(client, store):
    import base64
    import secrets

    before = dict(store.values)
    for _ in range(1000):
        handle = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
        response = await client.post(
            "/capabilities/report/meta", json={}, headers={"X-Capability-Handle": handle}
        )
        assert response.status_code == 404
    assert store.values == before
    assert len(store.gets) == 1000


async def test_wrong_purpose_handle_and_rotated_hash_are_unavailable(client, store):
    raw, link_id = await _report_link(client)
    handle = await open_handle(client, "report", raw)
    other = await client.post(
        "/capabilities/document/meta", json={}, headers={"X-Capability-Handle": handle}
    )
    assert other.status_code == 404
    import app.db as db
    from app.models.report import ProfileShareLink

    async with db.SessionLocal() as session:
        (await session.get(ProfileShareLink, uuid.UUID(link_id))).token = "0" * 64
        await session.commit()
    rotated = await client.post(
        "/capabilities/report/meta", json={}, headers={"X-Capability-Handle": handle}
    )
    assert rotated.status_code == 404


@pytest.mark.parametrize(
    "failure", ["raises", "connection", "lost_reply", "refused_nx", "no_store"]
)
async def test_store_failure_is_503_and_returns_no_handle(client, store, failure):
    from app.deps import get_redis
    from app.main import app

    raw, _ = await _report_link(client)
    if failure == "raises":
        store.fail_set = RuntimeError("store exploded")
    elif failure == "connection":
        store.fail_set = ConnectionError("gone")
    elif failure == "lost_reply":
        store.set_reply = None
    elif failure == "refused_nx":
        store.set_reply = False
    else:
        app.dependency_overrides[get_redis] = lambda: None
    response = await client.post("/capabilities/open", json={"purpose": "report", "token": raw})
    assert response.status_code == 503, response.text
    assert response.headers["retry-after"] == "5"
    assert "handle" not in response.text


LINK_STORE_LOSS = {
    "code": "security_store_unavailable",
    "message": "Link checks are temporarily unavailable. Try again in 5 seconds.",
}


@pytest.mark.parametrize("where", ["open_write", "action_read", "global_admission"])
async def test_store_loss_on_a_capability_route_names_link_checks(
    client, store, monkeypatch, where
):
    """Nit: a lost handle/admission store said "Sign-in checks" on a document, report or
    gift link. The capability routes use the spec's per-service noun (as connection codes
    do) while keeping the code and the five-second Retry-After clients parse."""
    from app.services.cost_admission import _unavailable

    raw, _ = await _report_link(client)
    handle = await open_handle(client, "report", raw)
    if where == "open_write":
        store.fail_set = RuntimeError("store exploded")
        response = await client.post("/capabilities/open", json={"purpose": "report", "token": raw})
    else:
        if where == "action_read":
            store.fail_get = ConnectionError("gone")
        else:

            async def admit(redis):  # type: ignore[no-untyped-def]
                raise _unavailable()

            monkeypatch.setattr(limits, "_admit_global", admit)
        response = await client.post(
            "/capabilities/report/meta", json={}, headers={"X-Capability-Handle": handle}
        )
    assert response.status_code == 503, response.text
    assert response.headers["retry-after"] == "5"
    assert response.json() == {"detail": LINK_STORE_LOSS}


@pytest.mark.parametrize(
    "path",
    [
        "/capabilities/invite/preview",
        "/capabilities/invite/accept",
        "/capabilities/verify_email/confirm",
    ],
)
async def test_auth_purpose_admission_loss_on_a_capability_route_names_link_checks(
    client, store, monkeypatch, path
):
    """The invite and email-confirm adapters reuse the auth purpose admission, whose
    store loss said "Sign-in checks"; on a link route it reads as link checks too."""
    from app.services.cost_admission import _unavailable

    owner, _, _ = await register(client, f"u-{uuid.uuid4().hex[:8]}@example.com")
    _features(monkeypatch, True)

    async def admit(redis):  # type: ignore[no-untyped-def]
        raise _unavailable()

    monkeypatch.setattr(limits, "_admit_global", admit)
    handle = "A" * 42 + "A"
    response = await client.post(
        path, json={}, headers={**auth(owner), "X-Capability-Handle": handle}
    )
    assert response.status_code == 503, response.text
    assert response.headers["retry-after"] == "5"
    assert response.json() == {"detail": LINK_STORE_LOSS}


async def test_lost_open_response_can_reopen_unconsumed_authority(client, store, monkeypatch):
    raw, _ = await _report_link(client)
    _freeze(monkeypatch, NOW)
    # The first reply is "lost" at the transport boundary: its orphan handle stays bounded.
    orphan = await open_handle(client, "report", raw)
    orphan_key = "capability:v1:handle:" + hashlib.sha256(orphan.encode()).hexdigest()
    store.set_reply = None
    lost = await client.post("/capabilities/open", json={"purpose": "report", "token": raw})
    assert lost.status_code == 503
    store.set_reply = True
    retried = await open_handle(client, "report", raw)
    assert retried != orphan
    assert await store.pttl(orphan_key) == 600_000
    for handle in (orphan, retried):
        response = await client.post(
            "/capabilities/report/meta", json={}, headers={"X-Capability-Handle": handle}
        )
        assert response.status_code == 200


async def test_global_capacity_is_429_and_store_loss_503_before_sql(client, store, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.cost_admission import _busy, _unavailable

    raw, _ = await _report_link(client)

    def refuse(error):
        async def admit(redis):
            raise error

        return admit

    def no_sql(*args, **kwargs):
        raise AssertionError("SQL before global admission")

    for error, code, retry in ((_busy(), 429, "1"), (_unavailable(), 503, "5")):
        monkeypatch.setattr(limits, "_admit_global", refuse(error))
        with (
            patch.object(AsyncSession, "execute", no_sql),
            patch.object(AsyncSession, "scalar", no_sql),
        ):
            response = await client.post(
                "/capabilities/open", json={"purpose": "report", "token": raw}
            )
            action = await client.post(
                "/capabilities/report/meta",
                json={},
                headers={"X-Capability-Handle": "A" * 43},
            )
        assert response.status_code == action.status_code == code, response.text
        assert response.headers["retry-after"] == action.headers["retry-after"] == retry
        if code == 429:
            assert response.json()["detail"]["code"] == "rate_limited"
        assert store.gets == []


async def test_ordinary_open_spends_the_verified_network_budget(client, store, memory_auth_policy):
    from app.config import get_settings

    raw, _ = await _report_link(client)
    identity = limits.ClientIdentity("127.0.0.1", "direct", True)
    key = f"auth:v1:network:capability_open:{limits.network_bucket(identity)}"
    with patch.object(get_settings(), "client_ip_mode", "direct"):
        memory_auth_policy.counters[key] = (29, 60000)
        ok = await client.post("/capabilities/open", json={"purpose": "report", "token": raw})
        assert ok.status_code == 200, ok.text
        calls = memory_auth_policy.global_calls
        refused = await client.post("/capabilities/open", json={"purpose": "report", "token": raw})
    assert refused.status_code == 429
    assert int(refused.headers["Retry-After"]) > 0
    assert memory_auth_policy.global_calls == calls  # refused before the global gate


async def test_unavailable_identity_has_no_shared_network_bucket(client, store, memory_auth_policy):
    from app.config import get_settings

    raw, _ = await _report_link(client)
    with patch.object(get_settings(), "client_ip_mode", "unverified_proxy"):
        for _ in range(35):
            response = await client.post(
                "/capabilities/open", json={"purpose": "report", "token": raw}
            )
            assert response.status_code == 200
    assert not any(":capability_open:" in key for key in memory_auth_policy.counters)


def test_capability_router_is_registered_before_public_wildcards():
    from app.main import app

    spec = app.openapi() if app.openapi_url else None
    order = [
        context.path
        for route in app.router.routes
        for context in getattr(route, "effective_route_contexts", lambda: [])()
    ]
    first_capability = next(i for i, path in enumerate(order) if path.startswith("/capabilities/"))
    first_wildcard = next(i for i, path in enumerate(order) if path.startswith("/shared/{"))
    assert first_capability < first_wildcard
    del spec


def test_handle_key_is_canonical_and_hash_only():
    import base64
    import secrets

    raw = secrets.token_bytes(32)
    handle = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    key = caps._handle_key(handle)
    assert key == "capability:v1:handle:" + hashlib.sha256(handle.encode()).hexdigest()
    assert handle not in key


def test_stored_reference_rejects_unexpected_shapes():
    reference = caps.CapabilityReference("report", "report", str(uuid.uuid4()), "0" * 64, None)
    good = caps._encode(reference, 1)
    assert caps._decode(good) == (reference, 1)
    for bad in (
        b"not json",
        json.dumps({**json.loads(good), "token": "raw"}),
        json.dumps({**json.loads(good), "kind": "document"}),
        json.dumps({**json.loads(good), "deadline_ms": "1"}),
    ):
        with pytest.raises(HTTPException) as refused:
            caps._decode(bad)
        assert refused.value.status_code == 503
