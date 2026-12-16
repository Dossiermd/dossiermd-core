# tests/test_inbound_addresses.py
"""Email in: personal forwarding addresses (mint, parse, rotate, disable, rewrap)."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import uuid

import httpx
import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

import app.db as _db
import app.security.kms as kms_mod
from app.config import Settings, get_settings
from app.models.audit import AuditAction, AuditLog
from app.models.family import Membership, Role
from app.models.family_key import FamilyKey
from app.models.inbound_mail import InboundAddress
from app.models.user import User
from app.schemas.inbound_mail import InboundProcessorConsent
from app.security.kms import KMS, LocalKMS
from app.security.principal import Principal
from app.security.rotation import rewrap_all, rewrap_all_inbound_tokens
from app.services.inbound_mail import addresses
from app.services.inbound_mail.constants import TOKEN_ALPHABET, TOKEN_LENGTH
from app.services.inbound_mail.policy import processor_policy, processor_policy_digest
from tests.test_inbound_foundation import auth_header, consent_body, enable_email_in, register

HOSTED = Settings(inbound_address_domain="in.eu.example.com")
PLUS = Settings(inbound_address_domain="example.com", inbound_local_prefix="health+")


def test_mint_token_alphabet_length_and_uniqueness() -> None:
    tokens = {addresses.mint_token() for _ in range(2000)}
    assert len(tokens) == 2000
    for token in tokens:
        assert len(token) == TOKEN_LENGTH
        assert set(token) <= set(TOKEN_ALPHABET)


def test_hash_token_is_sha256_hex() -> None:
    assert addresses.hash_token("abc") == hashlib.sha256(b"abc").hexdigest()


@pytest.mark.parametrize(
    ("display_name", "slug"),
    [
        ("Maya Smith", "maya"),
        ("Ødegård Ås", "degard"),
        ("Chloé", "chloe"),
        ("李小龙", "inbox"),
        ("", "inbox"),
        (None, "inbox"),
        ("Bartholomew-Alexander", "bartholomewa"),
    ],
)
def test_make_slug(display_name, slug) -> None:
    assert addresses.make_slug(display_name) == slug


def test_format_and_parse_round_trip_hosted_and_plus() -> None:
    token = "abcdefghjkmn"
    hosted = addresses.format_address("maya", token, HOSTED)
    assert hosted == "maya-abcdefghjkmn@in.eu.example.com"
    assert addresses.parse_recipient(hosted, HOSTED) == token
    assert addresses.parse_recipient("Maya <MAYA-ABCDEFGHJKMN@IN.EU.EXAMPLE.COM>", HOSTED) == token
    plus = addresses.format_address("maya", token, PLUS)
    assert plus == "health+maya-abcdefghjkmn@example.com"
    assert addresses.parse_recipient(plus, PLUS) == token


@pytest.mark.parametrize(
    "recipient",
    [
        "maya-abcdefghjkmn@elsewhere.example.com",  # wrong domain
        "maya-abcdefghjkm@in.eu.example.com",  # 11 chars
        "maya-abcdefghjkml@in.eu.example.com",  # 'l' is not in the alphabet
        "maya@in.eu.example.com",  # no token
        "",
        "not an address",
    ],
)
def test_parse_recipient_rejects(recipient) -> None:
    assert addresses.parse_recipient(recipient, HOSTED) is None


def test_parse_recipient_needs_a_configured_domain() -> None:
    assert addresses.parse_recipient("maya-abcdefghjkmn@in.test", Settings()) is None


def _consent():
    policy = processor_policy(get_settings())
    return InboundProcessorConsent(
        accepted=True, version=policy.version, fingerprint=processor_policy_digest(policy)
    )


async def _enable(client, token: str) -> dict:
    resp = await client.post(
        "/me/inbound-address", json=await consent_body(client, token), headers=auth_header(token)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_management_read_works_while_feature_is_off(client) -> None:
    ctx = await register(client, "off@example.com")
    resp = await client.get("/me/inbound-address", headers=auth_header(ctx["token"]))
    assert resp.status_code == 200
    assert resp.json()["address"] is None


@pytest.mark.asyncio
async def test_enable_get_rotate_disable(client, monkeypatch) -> None:
    ctx = await register(client, "maya@example.com")
    await enable_email_in(monkeypatch)
    before = await client.get("/me/inbound-address", headers=auth_header(ctx["token"]))
    assert before.json()["enabled"] is False
    assert before.json()["consent_required"] is True
    assert before.json()["setup_available"] is True
    assert before.json()["processor_policy"]["fingerprint"]

    on = await _enable(client, ctx["token"])
    assert on["enabled"] is True
    assert re.fullmatch(rf"maya-[{TOKEN_ALPHABET}]{{12}}@in\.test", on["address"])
    assert (await _enable(client, ctx["token"]))["address"] == on["address"]  # idempotent
    again = await client.get("/me/inbound-address", headers=auth_header(ctx["token"]))
    assert again.json()["address"] == on["address"]

    old_token = addresses.parse_recipient(on["address"])
    rotated = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"], "rotate"),
        headers=auth_header(ctx["token"]),
    )
    assert rotated.status_code == 200
    assert rotated.json()["address"] != on["address"]
    async with _db.SessionLocal() as session:
        assert await addresses.resolve_token(session, old_token) is None
        new_token = addresses.parse_recipient(rotated.json()["address"])
        assert (await addresses.resolve_token(session, new_token)) is not None

    off = await client.post(
        "/me/inbound-address", json={"action": "disable"}, headers=auth_header(ctx["token"])
    )
    assert off.json()["enabled"] is False and off.json()["address"] is None
    async with _db.SessionLocal() as session:
        assert await addresses.resolve_token(session, new_token) is None
    rotate_off = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"], "rotate"),
        headers=auth_header(ctx["token"]),
    )
    assert rotate_off.status_code == 409


@pytest.mark.asyncio
async def test_token_is_stored_hashed_and_wrapped_not_plain(client, monkeypatch) -> None:
    ctx = await register(client, "hashed@example.com")
    await enable_email_in(monkeypatch)
    token = addresses.parse_recipient((await _enable(client, ctx["token"]))["address"])
    async with _db.SessionLocal() as session:
        row = (
            await session.execute(
                select(InboundAddress).where(InboundAddress.user_id == uuid.UUID(ctx["user_id"]))
            )
        ).scalar_one()
        assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert token not in row.token_wrapped
        assert await addresses.unwrap_token(row) == token
        assert row.family_id == uuid.UUID(ctx["unit_id"])


@pytest.mark.asyncio
async def test_processor_disclosure_is_shown(client, monkeypatch) -> None:
    ctx = await register(client, "disclose@example.com")
    await enable_email_in(monkeypatch)
    note = "Forwarded emails pass through Postmark, our email provider, in the United States."
    monkeypatch.setattr(get_settings(), "inbound_processor_disclosure", note)
    resp = await client.get("/me/inbound-address", headers=auth_header(ctx["token"]))
    assert resp.json()["processor_disclosure"] == note


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["", "synthetic-clamd"])
async def test_every_address_response_discloses_scanner_configuration(client, monkeypatch, host):
    ctx = await register(client, "scan-disclosure@example.com")
    await enable_email_in(monkeypatch)
    monkeypatch.setattr(get_settings(), "clamav_host", host)
    headers = auth_header(ctx["token"])
    before = await client.get("/me/inbound-address", headers=headers)
    assert before.status_code == 200
    assert before.json().get("attachments_scanned") is bool(host)
    for action in ("enable", "rotate", "disable"):
        response = await client.post(
            "/me/inbound-address",
            json=await consent_body(client, ctx["token"], action),
            headers=headers,
        )
        assert response.status_code == 200
        assert response.json()["attachments_scanned"] is bool(host)
        again = await client.get("/me/inbound-address", headers=headers)
        assert again.json()["attachments_scanned"] is bool(host)


@pytest.mark.asyncio
async def test_viewer_only_login_gets_no_address(client, monkeypatch) -> None:
    ctx = await register(client, "viewer@example.com")
    await enable_email_in(monkeypatch)
    async with _db.SessionLocal() as session:
        membership = (
            await session.execute(
                select(Membership).where(Membership.user_id == uuid.UUID(ctx["user_id"]))
            )
        ).scalar_one()
        membership.role = Role.viewer
        await session.commit()
    resp = await client.post(
        "/me/inbound-address", json={"action": "enable"}, headers=auth_header(ctx["token"])
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_rewrap_master_rewraps_inbound_tokens(client, monkeypatch) -> None:
    ctx = await register(client, "rewrap@example.com")
    await enable_email_in(monkeypatch)
    before = (await _enable(client, ctx["token"]))["address"]
    old_kms = kms_mod.get_kms()
    new_kms = LocalKMS(os.urandom(32))
    async with _db.SessionLocal() as session:
        counts = await rewrap_all(session, old_kms, new_kms)
        await session.commit()
    assert counts["inbound_rewrapped"] == 1 and counts["inbound_skipped"] == 0
    monkeypatch.setattr(kms_mod, "_kms", new_kms)
    after = await client.get("/me/inbound-address", headers=auth_header(ctx["token"]))
    assert after.json()["address"] == before


@pytest.mark.asyncio
async def test_rejected_rotation_keeps_live_address_in_callers_transaction(client, monkeypatch):
    ctx = await register(client, "demoted@example.com")
    await enable_email_in(monkeypatch)
    before = (await _enable(client, ctx["token"]))["address"]
    uid = uuid.UUID(ctx["user_id"])
    async with _db.SessionLocal() as session:
        membership = (
            await session.execute(select(Membership).where(Membership.user_id == uid))
        ).scalar_one()
        membership.role = Role.viewer
        await session.commit()
        user = await session.get(User, uid)
        with pytest.raises(addresses.NoWritableFamily):
            await addresses.rotate_address(
                session,
                user=user,
                principal=Principal.user(str(uid)),
                processor_consent=_consent(),
                previous_address_id=None,
            )
        await session.commit()
        row = await addresses.get_active_address(session, uid)
        assert row is not None
        assert row.disabled_at is None
        assert await addresses.address_string(row) == before


class AsyncOnlyKMS(KMS):
    """Remote KMS contract backed by real local crypto; sync calls are forbidden."""

    def __init__(self, inner: KMS):
        self.inner = inner

    def wrap(self, dek: bytes, *, aad: bytes, owner_id=None) -> bytes:
        raise AssertionError("sync KMS wrap blocks the event loop")

    def unwrap(self, wrapped: bytes, *, aad: bytes, owner_id=None) -> bytes:
        raise AssertionError("sync KMS unwrap blocks the event loop")

    async def wrap_async(self, dek: bytes, *, aad: bytes, owner_id=None) -> bytes:
        return self.inner.wrap(dek, aad=aad)

    async def unwrap_async(self, wrapped: bytes, *, aad: bytes, owner_id=None) -> bytes:
        return self.inner.unwrap(wrapped, aad=aad)


@pytest.mark.asyncio
async def test_rewrap_inbound_tokens_uses_async_kms(client, monkeypatch):
    ctx = await register(client, "remote@example.com")
    await enable_email_in(monkeypatch)
    before = (await _enable(client, ctx["token"]))["address"]
    new_kms = LocalKMS(os.urandom(32))
    async with _db.SessionLocal() as session:
        assert await rewrap_all_inbound_tokens(
            session, AsyncOnlyKMS(kms_mod.get_kms()), AsyncOnlyKMS(new_kms)
        ) == (1, 0)
        await session.commit()
    monkeypatch.setattr(kms_mod, "_kms", new_kms)
    after = await client.get("/me/inbound-address", headers=auth_header(ctx["token"]))
    assert after.json()["address"] == before


@pytest.mark.asyncio
async def test_wrapped_token_cannot_move_to_another_address_row(client, monkeypatch):
    ctx = await register(client, "aad@example.com")
    await enable_email_in(monkeypatch)
    await _enable(client, ctx["token"])
    async with _db.SessionLocal() as session:
        row = await addresses.get_active_address(session, uuid.UUID(ctx["user_id"]))
        swapped = InboundAddress(id=uuid.uuid4(), token_wrapped=row.token_wrapped)
        with pytest.raises(InvalidTag):
            await addresses.unwrap_token(swapped)


@pytest.mark.asyncio
async def test_rewrap_covers_retired_rows_and_skips_unusable_wraps(client, monkeypatch):
    ctx = await register(client, "retired@example.com")
    await enable_email_in(monkeypatch)
    before = (await _enable(client, ctx["token"]))["address"]
    old_token = addresses.parse_recipient(before)
    rotated = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"], "rotate"),
        headers=auth_header(ctx["token"]),
    )
    new_token = addresses.parse_recipient(rotated.json()["address"])
    old_kms = kms_mod.get_kms()
    new_kms = LocalKMS(os.urandom(32))
    async with _db.SessionLocal() as session:
        good = list((await session.execute(select(InboundAddress))).scalars())
        unusable = [
            InboundAddress(
                id=uuid.uuid4(),
                user_id=uuid.UUID(ctx["user_id"]),
                family_id=uuid.UUID(ctx["unit_id"]),
                slug="inbox",
                enabled=False,
                token_hash=addresses.hash_token(f"corrupt-{i}"),
                token_wrapped=wrapped,
            )
            for i, wrapped in enumerate(
                (
                    "invalid base64!",
                    "d3JhcHBlZA==",
                    await addresses.wrap_token(
                        uuid.uuid4(), old_token, owner_id=uuid.uuid4()
                    ),  # Valid wrap, wrong AAD.
                )
            )
        ]
        session.add_all(unusable)
        await session.commit()
        stored = {row.id: row.token_wrapped for row in unusable}
        counts = await rewrap_all(session, old_kms, new_kms)
        await session.commit()
        assert counts["inbound_rewrapped"] == 2 and counts["inbound_skipped"] == 3
        assert all(row.token_wrapped == stored[row.id] for row in unusable)
        monkeypatch.setattr(kms_mod, "_kms", new_kms)
        assert {await addresses.unwrap_token(row) for row in good} == {old_token, new_token}


@pytest.mark.asyncio
async def test_actions_are_user_scoped_and_audit_ids_only(client, monkeypatch):
    owner = await register(client, "owner@example.com")
    other = await register(client, "other@example.com")
    await enable_email_in(monkeypatch)
    await _enable(client, owner["token"])
    await _enable(client, owner["token"])
    unseen = await client.get("/me/inbound-address", headers=auth_header(other["token"]))
    assert unseen.json()["enabled"] is False and unseen.json()["address"] is None
    await client.post(
        "/me/inbound-address", json={"action": "disable"}, headers=auth_header(other["token"])
    )
    async with _db.SessionLocal() as session:
        assert await addresses.get_active_address(session, uuid.UUID(owner["user_id"])) is not None
    rotated = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, owner["token"], "rotate"),
        headers=auth_header(owner["token"]),
    )
    assert rotated.status_code == 200
    for _ in range(2):
        disabled = await client.post(
            "/me/inbound-address", json={"action": "disable"}, headers=auth_header(owner["token"])
        )
        assert disabled.status_code == 200
    actions = (
        AuditAction.inbound_address_enabled,
        AuditAction.inbound_address_rotated,
        AuditAction.inbound_address_disabled,
    )
    async with _db.SessionLocal() as session:
        audit = list(
            (await session.execute(select(AuditLog).where(AuditLog.action.in_(actions)))).scalars()
        )
        assert len(audit) == 3 and {entry.action for entry in audit} == set(actions)
        rows = list((await session.execute(select(InboundAddress))).scalars())
        assert len(rows) == 2 and all(not row.enabled and row.disabled_at for row in rows)
        row_ids = {str(row.id) for row in rows}
        assert all(
            entry.actor_id == owner["user_id"]
            and entry.family_id == uuid.UUID(owner["unit_id"])
            and entry.resource in row_ids
            and entry.evidence_ids == [entry.resource]
            and entry.reason == "Action recorded."
            and entry.format_version == 1
            for entry in audit
        )


@pytest.mark.parametrize("depth", [50, 1500])
def test_parse_recipient_drops_hostile_nested_comments(depth):
    recipient = "(" * depth + ")" * depth + "maya-abcdefghjkmn@in.test"
    assert addresses.parse_recipient(recipient, Settings(inbound_address_domain="in.test")) is None


def test_parse_recipient_drops_oversized_display_name():
    recipient = "A" * 2000 + " <maya-abcdefghjkmn@in.test>"
    assert addresses.parse_recipient(recipient, Settings(inbound_address_domain="in.test")) is None


@pytest.mark.parametrize("error_type", [ValueError, RuntimeError, RecursionError])
def test_parse_recipient_drops_any_parser_exception(monkeypatch, error_type):
    def failed_parse(_address):
        raise error_type("parser failed")

    monkeypatch.setattr(addresses, "getaddresses", failed_parse)
    assert (
        addresses.parse_recipient(
            "maya-abcdefghjkmn@in.test", Settings(inbound_address_domain="in.test")
        )
        is None
    )


@pytest.mark.asyncio
async def test_enable_after_viewer_demotion_is_forbidden(client, monkeypatch):
    ctx = await register(client, "enable-demoted@example.com")
    await enable_email_in(monkeypatch)
    await _enable(client, ctx["token"])
    async with _db.SessionLocal() as session:
        membership = (
            await session.execute(
                select(Membership).where(Membership.user_id == uuid.UUID(ctx["user_id"]))
            )
        ).scalar_one()
        membership.role = Role.viewer
        await session.commit()
    resp = await client.post(
        "/me/inbound-address", json={"action": "enable"}, headers=auth_header(ctx["token"])
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == "Viewers can't receive forwarded email."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "enabled"),
    [
        ("enable", False),
        ("enable", True),
        ("rotate", True),
        ("disable", True),
        ("disable", False),
    ],
)
async def test_address_mutations_lock_user_then_refresh_active_state(
    client, monkeypatch, action, enabled
):
    ctx = await register(client, "lock@example.com")
    await enable_email_in(monkeypatch)
    if enabled:
        await _enable(client, ctx["token"])
    uid = uuid.UUID(ctx["user_id"])
    body = await consent_body(client, ctx["token"], action)
    async with _db.SessionLocal() as session:
        user = await session.get(User, uid)
        selects = []

        def capture_query(state):
            if state.is_select:
                selects.append(str(state.statement.compile(dialect=postgresql.dialect())))

        event.listen(session.sync_session, "do_orm_execute", capture_query)
        principal = Principal.user(str(uid))
        if action == "enable":
            await addresses.enable_address(
                session,
                user=user,
                principal=principal,
                processor_consent=InboundProcessorConsent(**body["processor_consent"]),
            )
        elif action == "rotate":
            await addresses.rotate_address(
                session,
                user=user,
                principal=principal,
                processor_consent=InboundProcessorConsent(**body["processor_consent"]),
                previous_address_id=uuid.UUID(body["previous_address_id"]),
            )
        else:
            await addresses.disable_address(session, user_id=uid, principal=principal)
        user_lock = next(
            i
            for i, query in enumerate(selects)
            if "FROM users" in query and query.endswith("FOR UPDATE")
        )
        assert any("FROM inbound_addresses" in query for query in selects[user_lock + 1 :])


@pytest.mark.asyncio
async def test_enable_recovers_active_unique_conflict_without_losing_other_work(
    client, monkeypatch
):
    ctx = await register(client, "winner@example.com")
    await enable_email_in(monkeypatch)
    await _enable(client, ctx["token"])
    uid = uuid.UUID(ctx["user_id"])
    read_active = addresses.get_active_address
    async with _db.SessionLocal() as session:
        winner = await read_active(session, uid)
        user = await session.get(User, uid)
        user.country = "DE"  # Unrelated outer-transaction work must survive conflict recovery.
        reads = 0

        async def miss_winning_row_once(session, user_id):
            nonlocal reads
            reads += 1
            if reads <= 2:
                return None  # Both pre-lock and locked lookups miss the winner's insert.
            return await read_active(session, user_id)

        monkeypatch.setattr(addresses, "get_active_address", miss_winning_row_once)
        # A REAL SQLite unique(user_id WHERE enabled) violation occurs in _mint.
        result = await addresses.enable_address(
            session, user=user, principal=Principal.user(str(uid)), processor_consent=_consent()
        )
        assert result.id == winner.id
        await session.commit()
    async with _db.SessionLocal() as session:
        assert (await session.get(User, uid)).country == "DE"
        assert len(list((await session.execute(select(InboundAddress))).scalars())) == 1
        audit = list(
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == AuditAction.inbound_address_enabled)
                )
            ).scalars()
        )
        assert len(audit) == 1


@pytest.mark.asyncio
async def test_enable_does_not_hide_token_hash_conflict(client, monkeypatch):
    other = await register(client, "collision-source@example.com")
    ctx = await register(client, "collision-target@example.com")
    await enable_email_in(monkeypatch)
    token = addresses.parse_recipient((await _enable(client, other["token"]))["address"])
    monkeypatch.setattr(addresses, "mint_token", lambda: token)
    uid = uuid.UUID(ctx["user_id"])
    async with _db.SessionLocal() as session:
        user = await session.get(User, uid)
        user.country = "DE"
        with pytest.raises(IntegrityError):
            await addresses.enable_address(
                session, user=user, principal=Principal.user(str(uid)), processor_consent=_consent()
            )
        # The failed mint is rolled back to its savepoint, not the entire transaction.
        await session.commit()
        assert await addresses.get_active_address(session, uid) is None


class InboundUnwrapOutageKMS(KMS):
    def __init__(self, inner, failure):
        self.inner = inner
        self.failure = failure
        self.successes_left = 1

    def wrap(self, dek, *, aad, owner_id=None):
        return self.inner.wrap(dek, aad=aad)

    def unwrap(self, wrapped, *, aad, owner_id=None):
        return self.inner.unwrap(wrapped, aad=aad)

    async def unwrap_async(self, wrapped, *, aad, owner_id=None):
        if aad.startswith(b"inbound_address:"):
            if self.successes_left == 0:
                raise self.failure
            self.successes_left -= 1
        return await self.inner.unwrap_async(wrapped, aad=aad)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_kind", ["timeout", "http_timeout", "auth", "service", "response"])
async def test_inbound_unwrap_outage_aborts_master_rotation(client, monkeypatch, failure_kind):
    ctx = await register(client, "outage@example.com")
    await enable_email_in(monkeypatch)
    await _enable(client, ctx["token"])
    rotated = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"], "rotate"),
        headers=auth_header(ctx["token"]),
    )
    assert rotated.status_code == 200
    if failure_kind in {"auth", "service"}:
        req = httpx.Request("POST", "https://kms.test/unwrap")
        response = httpx.Response(401 if failure_kind == "auth" else 503, request=req)
        failure = httpx.HTTPStatusError("KMS unavailable", request=req, response=response)
    else:
        failure = {
            "timeout": TimeoutError,
            "http_timeout": httpx.ReadTimeout,
            "response": ValueError,
        }[failure_kind]("KMS unavailable")
    async with _db.SessionLocal() as session:
        before_keys = dict(
            (await session.execute(select(FamilyKey.id, FamilyKey.wrapped_dek))).all()
        )
        before_tokens = dict(
            (await session.execute(select(InboundAddress.id, InboundAddress.token_wrapped))).all()
        )
    old_kms = kms_mod.get_kms()
    new_kms = LocalKMS(os.urandom(32))
    async with _db.SessionLocal() as session:
        with pytest.raises(type(failure)) as raised:
            await rewrap_all(session, InboundUnwrapOutageKMS(old_kms, failure), new_kms)
        assert raised.value is failure
        await session.rollback()
    async with _db.SessionLocal() as session:
        keys = (await session.scalars(select(FamilyKey))).all()
        assert {key.id for key in keys} == set(before_keys)
        for key in keys:
            aad = f"family:{key.family_id}".encode()
            assert new_kms.unwrap(key.wrapped_dek, aad=aad) == old_kms.unwrap(
                before_keys[key.id], aad=aad
            )
        assert (
            dict(
                (
                    await session.execute(select(InboundAddress.id, InboundAddress.token_wrapped))
                ).all()
            )
            == before_tokens
        )
    async with _db.SessionLocal() as session:
        counts = await rewrap_all(session, old_kms, new_kms)
        assert counts["families"] == 0  # Durable progress is verified, not rewrapped again.
        assert counts["inbound_rewrapped"] == len(before_tokens)
        await session.commit()
    async with _db.SessionLocal() as session:
        for row in await session.scalars(select(InboundAddress)):
            aad = f"inbound_address:{row.id}".encode()
            assert new_kms.unwrap(base64.b64decode(row.token_wrapped), aad=aad) == old_kms.unwrap(
                base64.b64decode(before_tokens[row.id]), aad=aad
            )


class FixedPayloadKMS(AsyncOnlyKMS):
    """Mirror the hosted wrap's 32-byte requirement, retaining real local crypto."""

    def __init__(self, inner):
        super().__init__(inner)
        self.frames = []

    async def wrap_async(self, dek, *, aad, owner_id=None):
        if len(dek) != 32:
            raise ValueError("wrap payload must be 32 bytes")
        self.frames.append((aad, dek))
        return await super().wrap_async(dek, aad=aad)


@pytest.mark.asyncio
async def test_wrap_token_uses_fixed_payload_and_round_trips(monkeypatch):
    kms = FixedPayloadKMS(LocalKMS(os.urandom(32)))
    monkeypatch.setattr(kms_mod, "_kms", kms)
    address_id = uuid.uuid4()
    row = InboundAddress(
        id=address_id,
        user_id=uuid.uuid4(),
        token_wrapped=await addresses.wrap_token(address_id, "abcdefghjkmn", owner_id=uuid.uuid4()),
    )
    assert kms.frames == [
        (f"inbound_address:{address_id}".encode(), b"abcdefghjkmn" + b"\x00" * 20)
    ]
    assert await addresses.unwrap_token(row) == "abcdefghjkmn"


@pytest.mark.asyncio
async def test_unwrap_token_strips_frame_padding(monkeypatch):
    kms = LocalKMS(os.urandom(32))
    monkeypatch.setattr(kms_mod, "_kms", kms)
    address_id = uuid.uuid4()
    frame = b"abcdefghjkmn" + b"\x00" * 20
    wrapped = kms.wrap(frame, aad=f"inbound_address:{address_id}".encode())
    row = InboundAddress(id=address_id, token_wrapped=base64.b64encode(wrapped).decode())
    assert await addresses.unwrap_token(row) == "abcdefghjkmn"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frame",
    [
        b"\x00" * 32,
        b"abcdefghjkm" + b"\x00" * 21,
        b"abcdefghjkmnp" + b"\x00" * 19,
        b"ABCDEFGHJKMN" + b"\x00" * 20,
        b"abcdefghjkml" + b"\x00" * 20,
        b"\xffbcdefghjkmn" + b"\x00" * 20,
        b"abcde\x00ghjkmn" + b"\x00" * 20,
        b"abcdefghjkmn" + b"\x00" * 19 + b"X",
        b"abcdefghjkmn",
        b"abcdefghjkmn" + b"\x00" * 21,
    ],
    ids=[
        "empty",
        "short-token",
        "long-token",
        "uppercase",
        "ambiguous-symbol",
        "non-ascii",
        "embedded-nul",
        "non-nul-padding",
        "unframed",
        "oversized-frame",
    ],
)
async def test_unwrap_token_rejects_invalid_frame(monkeypatch, frame):
    kms = LocalKMS(os.urandom(32))
    monkeypatch.setattr(kms_mod, "_kms", kms)
    address_id = uuid.uuid4()
    wrapped = kms.wrap(frame, aad=f"inbound_address:{address_id}".encode())
    row = InboundAddress(id=address_id, token_wrapped=base64.b64encode(wrapped).decode())
    with pytest.raises(ValueError, match="invalid inbound token frame"):
        await addresses.unwrap_token(row)


@pytest.mark.asyncio
async def test_rewrap_preserves_fixed_frame_and_skips_invalid_frame(client, monkeypatch):
    ctx = await register(client, "frames@example.com")
    old_kms = kms_mod.get_kms()
    new_kms = FixedPayloadKMS(LocalKMS(os.urandom(32)))
    good_id, bad_id = uuid.uuid4(), uuid.uuid4()
    good_frame = b"abcdefghjkmn" + b"\x00" * 20
    async with _db.SessionLocal() as session:
        good = InboundAddress(
            id=good_id,
            user_id=uuid.UUID(ctx["user_id"]),
            family_id=uuid.UUID(ctx["unit_id"]),
            enabled=True,
            token_hash=addresses.hash_token("abcdefghjkmn"),
            slug="inbox",
            token_wrapped=base64.b64encode(
                old_kms.wrap(good_frame, aad=f"inbound_address:{good_id}".encode())
            ).decode(),
        )
        bad = InboundAddress(
            id=bad_id,
            user_id=uuid.UUID(ctx["user_id"]),
            family_id=uuid.UUID(ctx["unit_id"]),
            enabled=False,
            token_hash=addresses.hash_token("invalid"),
            slug="inbox",
            token_wrapped=base64.b64encode(
                old_kms.wrap(b"X" * 32, aad=f"inbound_address:{bad_id}".encode())
            ).decode(),
        )
        session.add_all([good, bad])
        await session.commit()
        old_bad_wrap = bad.token_wrapped
        assert await rewrap_all_inbound_tokens(session, old_kms, new_kms) == (1, 1)
        await session.commit()
        assert bad.token_wrapped == old_bad_wrap
        assert new_kms.frames == [(f"inbound_address:{good_id}".encode(), good_frame)]
        monkeypatch.setattr(kms_mod, "_kms", new_kms)
        assert await addresses.unwrap_token(good) == "abcdefghjkmn"
