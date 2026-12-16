# ruff: noqa: F811 -- pytest discovers the explicitly imported `enforced_mode` fixture.
"""Reset authority is one locked, single-use transaction that issues no session.

Real routes and the real service on SQLite (host feedback). Lock order and races are
proven on PostgreSQL in tests/test_reset_enforcement_pg.py; nothing here stands in for them.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import jwt as pyjwt
import pytest
from fastapi import HTTPException, Request
from sqlalchemy import func, select, update

from app import db
from app.config import get_settings
from app.models import AuthSession, RefreshCredential, User, UserDevice
from app.models.api_key import PersonalAccessToken
from app.models.audit import AuditAction, AuditLog
from app.models.family import Membership
from app.models.passkey import WebauthnCredential
from app.security.tokens import create_token, decode_token
from app.services import password_reset_hold
from tests.capability_client import reset_password
from tests.test_auth_session_end import PASSWORD, _register
from tests.test_session_enforcement_http import (
    AUDIENCE,
    ISSUER,
    NEW_PASSWORD,
    _auth,
    _login,
    _native,
    enforced_mode,  # noqa: F401
)

RESET_INVALID = {
    "code": "reset_invalid",
    "message": "This reset link is no longer valid. Request a new one.",
}


def _model():
    from app.models.password_reset_authority import PasswordResetAuthority

    return PasswordResetAuthority


def _service():
    from app.services import password_reset

    return password_reset


async def _request_reset(client, mail, email: str) -> str:
    reply = await client.post("/auth/request-reset", json={"email": email})
    assert reply.status_code == 204, reply.text
    await mail.flush()
    link = next(m for m in reversed(mail.to(email)) if re.search(r"/reset[?#]token=", m["text"]))
    return re.search(r"/reset[?#]token=([^\s&]+)", link["text"]).group(1)


async def _reset(client, token: str, password: str = NEW_PASSWORD):
    return await reset_password(client, token, password)


# In enforce a reset link opens into a handle; every unusable link gets the open's
# one uniform refusal (the body-token route answers 410 there).
UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}
RETIRED = {
    "detail": {
        "code": "legacy_link_retired",
        "message": "This link format has expired. Ask for a new link.",
    }
}


def _refused(reply) -> None:  # type: ignore[no-untyped-def]
    assert (reply.status_code, reply.json()) == (404, UNAVAILABLE), reply.text


def _digest(value: str | None) -> str | None:
    return None if value is None else hashlib.sha256(value.encode()).hexdigest()


async def _snapshot(email: str) -> tuple:
    """Committed authority for one account. Secrets compare by digest, never by value."""
    async with db.SessionLocal() as s:
        user = (await s.scalars(select(User).where(User.email == email))).one()

        async def rows(*columns, where):
            return sorted(
                tuple(map(str, r)) for r in (await s.execute(select(*columns).where(where)))
            )

        resets = []
        try:
            model = _model()
            resets = await rows(model.id, model.consumed_at, where=model.user_id == user.id)
        except ImportError:
            pass
        sessions = await rows(
            AuthSession.id, AuthSession.revoked_at, where=AuthSession.user_id == user.id
        )
        return (
            _digest(user.password_hash),
            user.email,
            user.email_verified_at,
            user.token_version,
            sessions,
            await rows(
                UserDevice.id,
                UserDevice.auth_epoch,
                UserDevice.revoked_at,
                where=UserDevice.user_id == user.id,
            ),
            await rows(
                RefreshCredential.id,
                RefreshCredential.retry_envelope.is_(None),
                where=RefreshCredential.session_id.in_([UUID(r[0]) for r in sessions]),
            ),
            await rows(
                PersonalAccessToken.id,
                PersonalAccessToken.revoked_at,
                where=PersonalAccessToken.user_id == user.id,
            ),
            await rows(WebauthnCredential.id, where=WebauthnCredential.user_id == user.id),
            resets,
        )


async def _user(email: str) -> User:
    async with db.SessionLocal() as s:
        return (await s.scalars(select(User).where(User.email == email))).one()


async def _seed_factors(email: str) -> None:
    """One live PAT and one passkey: reset revokes the first and removes the second. TOTP on,
    so the reset applies at once (a passkey alone holds it)."""
    async with db.SessionLocal() as s:
        user = (await s.scalars(select(User).where(User.email == email))).one()
        family_id = await s.scalar(
            select(Membership.family_id).where(Membership.user_id == user.id)
        )
        user.totp_enabled, user.totp_secret = True, "A" * 32
        s.add_all(
            [
                PersonalAccessToken(
                    user_id=user.id,
                    family_id=family_id,
                    name="Reset test",
                    token_hash=hashlib.sha256(email.encode()).hexdigest(),
                    last_four="aaaa",
                    scopes=["read"],
                ),
                WebauthnCredential(
                    user_id=user.id,
                    credential_id=f"reset-{uuid4().hex}",
                    public_key=b"synthetic-public-key",
                ),
            ]
        )
        await s.commit()


async def _unverify(email: str) -> None:
    async with db.SessionLocal() as s:
        await s.execute(update(User).where(User.email == email).values(email_verified_at=None))
        await s.commit()


async def _count(model, *where) -> int:
    async with db.SessionLocal() as s:
        return await s.scalar(select(func.count()).select_from(model).where(*where))


def _request() -> Request:
    return Request({"type": "http", "headers": [], "client": ("203.0.113.9", 4000)})


async def _account(client, mail, email: str, *devices: str) -> list[dict]:
    pairs = [await _register(client, email, devices[0])]
    for device in devices[1:]:
        reply = await _login(client, email, device)
        assert reply.status_code == 200, reply.text
        pairs.append(reply.json())
    return pairs


# --- minting --------------------------------------------------------------------------


async def test_enforced_request_stores_one_hash_indexed_strict_link(client, mail, enforced_mode):
    await _account(client, mail, "mint@example.com", "mint-a")
    user = await _user("mint@example.com")
    token = await _request_reset(client, mail, "mint@example.com")
    claims = decode_token(token, expected_type="reset")
    assert (claims["iss"], claims["aud"], claims["tv"]) == (ISSUER, AUDIENCE, user.token_version)
    assert claims["em"] == hashlib.sha256(b"mint@example.com").hexdigest()  # full digest
    assert len(claims["jti"]) == 32
    model = _model()
    async with db.SessionLocal() as s:
        [row] = (await s.scalars(select(model).where(model.user_id == user.id))).all()
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert token not in repr(vars(row)) and "mint@example.com" not in repr(vars(row))
    assert (row.token_version, row.email_fingerprint, row.jti) == (
        claims["tv"],
        claims["em"],
        claims["jti"],
    )
    assert (row.issuer, row.audience, row.deployment_epoch) == (ISSUER, AUDIENCE, UUID(int=701))
    assert row.consumed_at is None
    # A repeated request (suppressed or sent) never rotates or deletes the delivered link.
    reply = await client.post("/auth/request-reset", json={"email": "mint@example.com"})
    assert reply.status_code == 204
    await mail.flush()
    async with db.SessionLocal() as s:
        kept = await s.get(model, row.id)
        assert kept is not None and kept.consumed_at is None
    rows = await _count(model)
    # Unknown addresses allocate nothing and answer the same 204.
    reply = await client.post("/auth/request-reset", json={"email": "nobody@example.com"})
    assert reply.status_code == 204
    await mail.flush()
    assert await _count(model) == rows


async def test_prepare_writes_no_reset_row(client, mail):
    await _register(client, "prepare-mint@example.com", "prepare-mint-a")
    await _request_reset(client, mail, "prepare-mint@example.com")
    assert await _count(_model()) == 0


# --- one successful use -----------------------------------------------------------------


async def test_reset_cuts_every_credential_once_and_issues_nothing(client, mail, enforced_mode):
    email = "cut@example.com"
    mine, theirs = await _account(client, mail, email, "cut-a", "cut-b")
    await _seed_factors(email)
    await _unverify(email)
    before = await _user(email)
    token = await _request_reset(client, mail, email)
    sessions_before = await _count(AuthSession)
    reply = await _reset(client, token)
    assert reply.status_code == 204, reply.text
    assert reply.content == b"" and "set-cookie" not in reply.headers
    assert await _count(AuthSession) == sessions_before  # no session issued
    after = await _user(email)
    assert after.token_version == before.token_version + 1  # exactly one bump
    assert after.email_verified_at is not None  # the link proved this very inbox
    assert (
        await _count(AuthSession, AuthSession.user_id == after.id, AuthSession.revoked_at.is_(None))
        == 0
    )
    async with db.SessionLocal() as s:
        reasons = set(
            await s.scalars(
                select(AuthSession.revocation_reason).where(AuthSession.user_id == after.id)
            )
        )
        devices = (await s.scalars(select(UserDevice).where(UserDevice.user_id == after.id))).all()
        envelopes = await s.scalars(select(RefreshCredential.retry_envelope))
        assert reasons == {"password_reset"}
        assert all(d.revoked_at is not None for d in devices)
        assert all(e is None for e in envelopes)
    assert await _count(PersonalAccessToken, PersonalAccessToken.revoked_at.is_(None)) == 0
    assert await _count(WebauthnCredential, WebauthnCredential.user_id == after.id) == 0
    model = _model()
    assert await _count(model, model.consumed_at.is_not(None)) == 1
    assert (
        await _count(
            AuditLog,
            AuditLog.action == AuditAction.password_change,
            AuditLog.actor_id == str(after.id),
        )
        == 1
    )
    for pair in (mine, theirs):
        assert (await client.get("/me", headers=_auth(pair["access_token"]))).status_code == 401
    # A fresh sign-in N, then a password change N+1 revokes N.
    async with db.SessionLocal() as s:
        await s.execute(update(User).where(User.id == after.id).values(totp_enabled=False))
        await s.commit()
    fresh = await _login(client, email, "cut-c", NEW_PASSWORD)
    assert fresh.status_code == 200, fresh.text
    _native(fresh.json())
    changed = await client.post(
        "/auth/change-password",
        json={"current_password": NEW_PASSWORD, "new_password": "another new passphrase 456"},
        headers=_auth(fresh.json()["access_token"]),
    )
    assert changed.status_code == 200, changed.text
    assert (await client.get("/me", headers=_auth(fresh.json()["access_token"]))).status_code == 401


async def test_the_same_link_twice_changes_nothing_the_second_time(client, mail, enforced_mode):
    email = "twice@example.com"
    await _account(client, mail, email, "twice-a")
    token = await _request_reset(client, mail, email)
    assert (await _reset(client, token)).status_code == 204
    before = await _snapshot(email)
    again = await _reset(client, token, "a different passphrase 789")
    _refused(again)
    assert await _snapshot(email) == before


async def test_reset_keeps_the_enrolled_second_factor(client, mail, enforced_mode):
    email = "totp-reset@example.com"
    await _account(client, mail, email, "totp-reset-a")
    async with db.SessionLocal() as s:
        await s.execute(
            update(User)
            .where(User.email == email)
            .values(totp_enabled=True, totp_secret="JBSWY3DPEHPK3PXP")
        )
        await s.commit()
    token = await _request_reset(client, mail, email)
    assert (await _reset(client, token)).status_code == 204
    login = await _login(client, email, "totp-reset-b", NEW_PASSWORD)
    assert login.status_code == 200, login.text
    assert login.json()["totp_required"] is True and "access_token" not in login.json()


# --- refused authority changes nothing --------------------------------------------------


async def test_old_mailbox_link_changes_nothing(client, mail, enforced_mode):
    email = "old-mailbox@example.com"
    [pair] = await _account(client, mail, email, "old-mailbox-a")
    token = await _request_reset(client, mail, email)
    changed = await client.post(
        "/auth/change-email",
        json={"new_email": "new-mailbox@example.com", "current_password": PASSWORD},
        headers=_auth(pair["access_token"]),
    )
    assert changed.status_code == 204, changed.text
    before = await _snapshot("new-mailbox@example.com")
    reply = await _reset(client, token)
    _refused(reply)
    assert await _snapshot("new-mailbox@example.com") == before


async def test_a_to_b_to_a_mailbox_link_changes_nothing(client, mail, enforced_mode):
    email = "aba@example.com"
    [pair] = await _account(client, mail, email, "aba-a")
    token = await _request_reset(client, mail, email)
    for target, device in (("aba-b@example.com", "aba-b"), (email, "aba-c")):
        changed = await client.post(
            "/auth/change-email",
            json={"new_email": target, "current_password": PASSWORD},
            headers=_auth(pair["access_token"]),
        )
        assert changed.status_code == 204, changed.text
        pair = (await _login(client, target, device)).json()
    before = await _snapshot(email)
    reply = await _reset(client, token)
    _refused(reply)
    assert await _snapshot(email) == before


def _forge(claims: dict, **changes) -> str:
    settings = get_settings()
    payload = {**claims}
    for key, value in changes.items():
        if value is _DROP:
            payload.pop(key, None)
        else:
            payload[key] = value
    return pyjwt.encode(
        payload, settings.jwt_secret.get_secret_value(), algorithm=settings.jwt_algorithm
    )


_DROP = object()
_NOW = int(time.time())


@pytest.mark.parametrize(
    "change",
    [
        {"tv": _DROP},
        {"tv": True},
        {"tv": "0"},
        {"em": _DROP},
        {"em": "short"},
        {"em": "0" * 64},
        {"pwf": "0" * 16},
        {"jti": _DROP},
        {"exp": _NOW - 60},
        {"iat": _NOW + 3600},
        {"iss": "https://app.us.example.org"},
        {"aud": "dossiermd:us:user"},
        {"av": str(UUID(int=702))},
        {"realm": "admin"},
        {"type": "access"},
        {"signature": "wrong"},
        {"unindexed": True},
        {"surrogate": True},
        {"non_ascii": True},
    ],
    # exp/iat are offsets from import time: a timestamp in the id differs between xdist workers
    # that import this module in different seconds, and xdist then refuses the run.
    ids=lambda c: "-".join(
        f"{k}={'drop' if v is _DROP else f'now{v - _NOW:+d}' if k in ('exp', 'iat') else v}"
        for k, v in c.items()
    ),
)
async def test_every_wrong_or_unindexed_link_shape_is_refused_unchanged(
    client, mail, enforced_mode, change
):
    email = f"shape-{uuid4().hex[:8]}@example.com"
    await _account(client, mail, email, "shape-a")
    token = await _request_reset(client, mail, email)
    claims = pyjwt.decode(token, options={"verify_signature": False})
    if "signature" in change:
        forged = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    elif "unindexed" in change:
        # Signed with every right claim but never stored: enforce honours only indexed links.
        user = await _user(email)
        forged = create_token(
            str(user.id),
            "reset",
            token_version=user.token_version,
            jti=uuid4().hex,
            pwf=claims["pwf"],
            em=claims["em"],
        )
    elif "non_ascii" in change:
        forged = token + "é"
    else:
        forged = _forge(claims, **change)
    before = await _snapshot(email)
    if "surrogate" in change:
        # Raw JSON bytes, so the lone surrogate reaches the open as a Python str: a sanitized
        # 422 (the token must be UTF-8), never a lookup.
        reply = await _raw_open(client, token.encode() + rb"\ud800")
        assert reply.status_code == 422, reply.text
    else:
        _refused(await _reset(client, forged))
    assert await _snapshot(email) == before
    # The real link still works afterwards: a refusal consumed nothing.
    assert (await _reset(client, token)).status_code == 204


async def _raw_open(client, token_json: bytes):
    body = b'{"purpose": "reset", "token": "' + token_json + b'"}'
    return await client.post(
        "/capabilities/open", content=body, headers={"content-type": "application/json"}
    )


async def _raw_reset(client, token_json: bytes):
    body = b'{"token": "' + token_json + b'", "new_password": "' + NEW_PASSWORD.encode() + b'"}'
    return await client.post(
        "/auth/reset-password", content=body, headers={"content-type": "application/json"}
    )


async def test_a_lone_surrogate_token_is_a_plain_refusal_in_prepare(client):
    reply = await _raw_reset(client, rb"\ud800")
    assert reply.status_code == 400, reply.text


async def test_a_lone_surrogate_token_is_a_plain_refusal_in_enforce(client, enforced_mode):
    # The retired body route refuses before parsing; the open refuses the non-UTF-8 token.
    retired = await _raw_reset(client, rb"\ud800")
    assert (retired.status_code, retired.json()) == (410, RETIRED)
    assert (await _raw_open(client, rb"\ud800")).status_code == 422
    # The seam's hash helper is total too: a surrogate hashes and finds nothing.
    assert len(_service().reset_token_hash("\ud800")) == 64


async def test_a_link_minted_in_prepare_dies_at_cutover(client, mail, enforced_mode, monkeypatch):
    email = "prepare-link@example.com"
    await _account(client, mail, email, "prepare-link-a")
    monkeypatch.setattr(get_settings(), "session_mode", "prepare")
    token = await _request_reset(client, mail, email)
    monkeypatch.setattr(get_settings(), "session_mode", "enforce")
    before = await _snapshot(email)
    _refused(await _reset(client, token))
    assert await _snapshot(email) == before


async def test_an_oversized_token_is_refused_before_decoding(
    client, mail, enforced_mode, monkeypatch
):
    import app.api.auth as auth_api

    decoded = []
    real = auth_api.decode_token
    monkeypatch.setattr(
        auth_api, "decode_token", lambda *a, **k: decoded.append(1) or real(*a, **k)
    )
    reply = await _reset(client, "x" * 4097)
    assert reply.status_code == 422, reply.text  # the open's bounded token
    assert decoded == []


# --- the shared reference seam ------------------------------------------------


async def test_lookup_and_resolve_are_read_only_and_redacted(
    client, mail, enforced_mode, monkeypatch
):
    svc = _service()
    email = "lookup@example.com"
    await _account(client, mail, email, "lookup-a")
    token = await _request_reset(client, mail, email)
    digest = hashlib.sha256(token.encode()).hexdigest()
    before = await _snapshot(email)
    async with db.SessionLocal() as s:
        found = await svc.lookup_reset_authority(s, token_hash=digest)
        again = await svc.lookup_reset_authority(s, token_hash=digest)
        resolved = await svc.resolve_reset_reference(s, reference_id=found.reference_id)
        assert found == again == resolved
        assert digest not in repr(found) and found.jti not in repr(found)
        assert await svc.lookup_reset_authority(s, token_hash="0" * 64) is None
        assert await svc.lookup_reset_authority(s, token_hash="not-a-digest") is None
        assert await svc.resolve_reset_reference(s, reference_id=uuid4()) is None
        monkeypatch.setattr(get_settings(), "session_mode", "prepare")
        assert await svc.lookup_reset_authority(s, token_hash=digest) is None
        monkeypatch.setattr(get_settings(), "session_mode", "enforce")
    assert await _snapshot(email) == before


async def test_handle_and_direct_confirmation_share_one_consumption(client, mail, enforced_mode):
    svc = _service()
    email = "handle@example.com"
    await _account(client, mail, email, "handle-a")
    token = await _request_reset(client, mail, email)
    digest = hashlib.sha256(token.encode()).hexdigest()
    async with db.SessionLocal() as s:
        first = await svc.lookup_reset_authority(s, token_hash=digest)
        second = await svc.resolve_reset_reference(s, reference_id=first.reference_id)
    async with db.SessionLocal() as s:
        await svc.confirm_reset_reference(
            s, None, _request(), reference=first, new_password=NEW_PASSWORD
        )
    after = await _snapshot(email)
    async with db.SessionLocal() as s:
        with pytest.raises(HTTPException) as refused:
            await svc.confirm_reset_reference(
                s, None, _request(), reference=second, new_password="another passphrase 999"
            )
    assert refused.value.status_code == 400 and refused.value.detail == RESET_INVALID
    _refused(await _reset(client, token, "a third passphrase 321"))
    direct = await client.post(
        "/auth/reset-password", json={"token": token, "new_password": "a third passphrase 321"}
    )
    assert (direct.status_code, direct.json()) == (410, RETIRED)
    assert await _snapshot(email) == after
    model = _model()
    assert await _count(model, model.consumed_at.is_not(None)) == 1
    assert (await _login(client, email, "handle-b", NEW_PASSWORD)).status_code == 200


async def test_a_competitor_commit_before_the_lock_wins_over_stale_preflight(
    client, mail, enforced_mode, monkeypatch
):
    """The preflight saw a live link; a password change committed before the account
    lock. The locked recheck reads the fresh account and refuses, changing nothing."""
    svc = _service()
    email = "stale@example.com"
    await _account(client, mail, email, "stale-a")
    token = await _request_reset(client, mail, email)
    real_lock = svc.lock_credential_user

    async def competitor_then_lock(session, user_id, **kwargs):
        async with db.SessionLocal() as other:
            await other.execute(
                update(User).where(User.id == user_id).values(password_hash="competitor-hash")
            )
            await other.commit()
        return await real_lock(session, user_id, **kwargs)

    async with db.SessionLocal() as s:
        reference = await svc.lookup_reset_authority(
            s, token_hash=hashlib.sha256(token.encode()).hexdigest()
        )
        await s.get(User, reference.user_id)  # a stale identity in the caller's map
        await s.rollback()
        monkeypatch.setattr(svc, "lock_credential_user", competitor_then_lock)
        with pytest.raises(HTTPException) as refused:
            await svc.confirm_reset_reference(
                s, None, _request(), reference=reference, new_password=NEW_PASSWORD
            )
    assert refused.value.status_code == 400 and refused.value.detail == RESET_INVALID
    monkeypatch.setattr(svc, "lock_credential_user", real_lock)
    after = await _snapshot(email)
    assert after[0] == _digest("competitor-hash") and after[3] == 0
    assert all(row[1] == "None" for row in after[-1])  # not consumed


@pytest.mark.parametrize("failure", ["after_cut", "commit"])
async def test_a_failure_inside_the_transaction_rolls_everything_back(
    client, mail, enforced_mode, monkeypatch, failure
):
    svc = _service()
    email = f"rollback-{failure}@example.com"
    await _account(client, mail, email, "rollback-a")
    await _seed_factors(email)
    token = await _request_reset(client, mail, email)
    before = await _snapshot(email)
    if failure == "after_cut":
        target, name = password_reset_hold, "revoke_all_passkeys"
    else:
        from sqlalchemy.ext.asyncio import AsyncSession

        target, name = AsyncSession, "commit"
    real = getattr(target, name)

    async def broken(*args, **kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr(target, name, broken)
    async with db.SessionLocal() as s:
        reference = await svc.lookup_reset_authority(
            s, token_hash=hashlib.sha256(token.encode()).hexdigest()
        )
        with pytest.raises(RuntimeError, match="injected"):
            await svc.confirm_reset_reference(
                s, None, _request(), reference=reference, new_password=NEW_PASSWORD
            )
    monkeypatch.setattr(target, name, real)
    assert await _snapshot(email) == before
    # The same link succeeds on an explicit retry.
    assert (await _reset(client, token)).status_code == 204


# --- admission --------------------------------------------------------------------------


async def test_enforce_body_token_is_retired_before_any_work(
    client, mail, enforced_mode, monkeypatch
):
    """In enforce the body-token transport is refused before guessing admission,
    lookup, KDF or consumption; the same link still resets through its handle (the handle
    path's own admission is pinned by tests/test_capability_reset.py)."""
    svc = _service()
    email = "guess@example.com"
    await _account(client, mail, email, "guess-a")
    token = await _request_reset(client, mail, email)
    kdf, guesses = [], []
    real_hash = svc.hash_password_async

    async def counted_hash(*args, **kwargs):
        kdf.append(1)
        return await real_hash(*args, **kwargs)

    async def counted_guess(redis, *, purpose, identity):
        guesses.append(purpose)

    monkeypatch.setattr(svc, "hash_password_async", counted_hash)
    monkeypatch.setattr(svc, "network_guess_admit", counted_guess)
    model = _model()
    rows = await _count(model)
    before = await _snapshot(email)
    for value in ("not-a-jwt", token):
        reply = await client.post(
            "/auth/reset-password", json={"token": value, "new_password": NEW_PASSWORD}
        )
        assert (reply.status_code, reply.json()) == (410, RETIRED)
    assert guesses == [] and kdf == []
    assert await _count(model) == rows and await _snapshot(email) == before
    assert (await _reset(client, token)).status_code == 204


@pytest.mark.parametrize("status", [429, 503])
async def test_global_denial_precedes_lookup_kdf_and_consumption(
    client, mail, enforced_mode, monkeypatch, status
):
    from app.services import ratelimit

    svc = _service()
    email = f"global-{status}@example.com"
    await _account(client, mail, email, "global-a")
    token = await _request_reset(client, mail, email)
    before = await _snapshot(email)
    calls = []

    async def denied(redis):
        raise HTTPException(
            status, "denied", headers={"Retry-After": "1" if status == 429 else "5"}
        )

    async def tracked(*args, **kwargs):
        calls.append(1)

    monkeypatch.setattr(ratelimit, "_admit_global", denied)
    monkeypatch.setattr(svc, "hash_password_async", tracked)
    monkeypatch.setattr(svc, "lookup_reset_authority", tracked)
    monkeypatch.setattr(svc, "network_guess_admit", tracked)
    reply = await _reset(client, token)
    assert reply.status_code == status, reply.text
    assert calls == []
    assert await _snapshot(email) == before


async def test_one_http_action_spends_global_admission_once(
    client, mail, enforced_mode, monkeypatch
):
    from app.services import ratelimit

    svc = _service()
    email = "once@example.com"
    await _account(client, mail, email, "once-a")
    token = await _request_reset(client, mail, email)
    spent = []
    real = ratelimit._admit_global

    async def counted(redis):
        spent.append(1)
        return await real(redis)

    from tests.capability_client import handle_headers

    headers = await handle_headers(client, "reset", token)
    assert isinstance(headers, dict), headers
    monkeypatch.setattr(ratelimit, "_admit_global", counted)
    done = await client.post(
        "/capabilities/reset/confirm", json={"new_password": NEW_PASSWORD}, headers=headers
    )
    assert done.status_code == 204, done.text
    assert spent == [1]
    request = _request()
    await svc.admit_reset_request(None, request)
    await svc.admit_reset_request(None, request)
    assert spent == [1, 1]
    # A receipt cannot come from a header or a plain truthy value.
    forged = Request(
        {
            "type": "http",
            "headers": [(b"_dossiermd_reset_admission", b"1")],
            "client": ("203.0.113.9", 4000),
            "state": {"_dossiermd_reset_admission": True},
        }
    )
    await svc.admit_reset_request(None, forged)
    assert spent == [1, 1, 1]


# --- recovery ---------------------------------------------------------------------------


async def test_recover_account_cuts_every_session_once_and_issues_nothing(
    client, mail, enforced_mode
):
    email = "recover-cut@example.com"
    first = await _register(client, email, "recover-a")
    second = (await _login(client, email, "recover-b")).json()
    await _seed_factors(email)
    before = await _user(email)
    sessions_before = await _count(AuthSession)
    reply = await client.post(
        "/auth/recover-account",
        json={
            "email": email,
            "recovery_code": first["recovery_code"],
            "new_password": NEW_PASSWORD,
        },
    )
    assert reply.status_code == 204, reply.text
    assert reply.content == b"" and "set-cookie" not in reply.headers
    assert await _count(AuthSession) == sessions_before
    after = await _user(email)
    assert after.token_version == before.token_version + 1
    assert (
        await _count(AuthSession, AuthSession.user_id == after.id, AuthSession.revoked_at.is_(None))
        == 0
    )
    async with db.SessionLocal() as s:
        reasons = set(
            await s.scalars(
                select(AuthSession.revocation_reason).where(AuthSession.user_id == after.id)
            )
        )
    assert reasons == {"account_recovery"}
    assert await _count(PersonalAccessToken, PersonalAccessToken.revoked_at.is_(None)) == 0
    assert await _count(WebauthnCredential, WebauthnCredential.user_id == after.id) == 0
    for pair in (first, second):
        assert (await client.get("/me", headers=_auth(pair["access_token"]))).status_code == 401
    assert (await _login(client, email, "recover-c", NEW_PASSWORD)).status_code == 200


# --- registries, migration, copy --------------------------------------------------------


def test_reset_rows_are_auth_state_everywhere():
    from app.backup.archive import BACKUP_EXCLUDED_TABLES
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES
    from app.services.erasure.sweep import ERASE_EXCLUDED_TABLES
    from app.services.retention import RETENTION_RULES

    reason = "Account authentication state; never restored or exported with family health data."
    assert BACKUP_EXCLUDED_TABLES["password_reset_authorities"] == reason
    assert ARCHIVE_EXCLUDED_TABLES["password_reset_authorities"] == reason
    assert "login deletion" in ERASE_EXCLUDED_TABLES["password_reset_authorities"]
    rule = RETENTION_RULES["password_reset_authorities"]
    assert (rule.action, rule.window_days, rule.clock, rule.where) == (
        "delete",
        0,
        "expires_at",
        None,
    )
    model = _model()
    assert {c.name for c in model.__table__.columns} == {
        "id",
        "token_hash",
        "user_id",
        "token_version",
        "email_fingerprint",
        "password_fingerprint",
        "jti",
        "issuer",
        "audience",
        "deployment_epoch",
        "issued_at",
        "expires_at",
        "consumed_at",
    }
    [fk] = model.__table__.c.user_id.foreign_keys
    assert fk.ondelete == "CASCADE"


async def test_retention_prunes_only_rows_past_their_original_expiry(client, mail, enforced_mode):
    from app.services.retention import RETENTION_RULES, _clock

    email = "prune@example.com"
    await _account(client, mail, email, "prune-a")
    token = await _request_reset(client, mail, email)
    assert (await _reset(client, token)).status_code == 204  # consumed, not yet expired
    model = _model()
    table = model.__table__
    rule = RETENTION_RULES["password_reset_authorities"]
    async with db.SessionLocal() as s:
        due = await s.scalar(
            select(func.count()).select_from(table).where(_clock(table, rule) < datetime.now(UTC))
        )
        later = await s.scalar(
            select(func.count())
            .select_from(table)
            .where(_clock(table, rule) < datetime.now(UTC) + timedelta(minutes=31))
        )
    assert (due, later) == (0, 1)  # kept through its expiry, then due


def test_reset_invalid_copy_is_the_shared_fixture_constant():
    fixture = json.loads((Path(__file__).parent / "fixtures/auth_messages_v1.json").read_text())
    assert fixture["constants"]["RESET_INVALID"] == RESET_INVALID["message"]
    assert _service().RESET_INVALID == RESET_INVALID["message"]


def test_enforce_reset_decoder_requires_the_full_address_digest(enforced_mode):
    user_id = str(uuid4())
    base = {"jti": uuid4().hex, "pwf": "0" * 16}
    full = create_token(user_id, "reset", token_version=0, em="a" * 64, **base)
    assert decode_token(full, expected_type="reset")["em"] == "a" * 64
    for em in ("a" * 16, "A" * 64, "g" * 64, "a" * 65):
        token = create_token(user_id, "reset", token_version=0, em=em, **base)
        with pytest.raises(pyjwt.InvalidTokenError):
            decode_token(token, expected_type="reset")
