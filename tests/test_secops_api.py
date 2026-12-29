"""The /admin/secops API: who may call what, at what cost, and what each call leaves behind."""

from __future__ import annotations

import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import app.api.admin_secops as admin_secops
import app.db as appdb
from app.config import Settings, get_settings
from app.deps import get_redis
from app.main import app
from app.models.admin_user import AdminRole, AdminUser
from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.family import Family, Membership, Role
from app.models.passkey import WebauthnCredential
from app.models.secops import SecopsAlert, SecopsBlock, SecopsEvent, SecopsMute
from app.models.user import User
from app.services import cost_admission
from app.services.erasure.cut import new_request
from app.services.secops import (
    SignalKind,
    blocks,
    entities,
    mutes,
    posture,
    prune,
    pseudonym,
    queries,
)
from app.services.secops import response as secops_response
from app.services.secops.constants import ALERT_ENTITY_CLEAR_DAYS
from app.services.secops.rules import RULE_BY_ID
from scripts.limiter_policy import limiter_registry
from tests.account_acceptance import valid_acceptance
from tests.edition import hosted
from tests.operator_cases import operator_bearer, password_hash, step_up_receipt, with_step_up
from tests.test_cost_admission import ScriptClient

BASE = "/admin/secops"
PUBLIC_IP = "203.0.113.9"
PURPOSE = "security_response"
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
HIGH_RULE = "ato.credential_stuffing"
MEDIUM_RULE = next(r.id for r in RULE_BY_ID.values() if r.severity == "medium")
CRITICAL_DATA_RULE = next(
    r.id
    for r in RULE_BY_ID.values()
    if r.severity == "critical" and r.category in ("exfil", "database")
)
MUTABLE_RULE = next(r.id for r in RULE_BY_ID.values() if not r.unmutable and not r.entity_unmutable)
UNMUTABLE_RULE = next(r.id for r in RULE_BY_ID.values() if r.unmutable)
ENTITY_UNMUTABLE_RULE = next(r.id for r in RULE_BY_ID.values() if r.entity_unmutable)
NETWORK_KEY = pseudonym.network_keys(PUBLIC_IP)[0].hex()
COARSE_KEY = pseudonym.network_keys(PUBLIC_IP)[1].hex()
ISO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")

pytestmark = pytest.mark.usefixtures("secops_on")


async def _operator(client, role: AdminRole = AdminRole.admin) -> tuple[dict[str, str], UUID]:
    email = f"{role.value}-{uuid4().hex[:10]}@example.com"
    async with appdb.SessionLocal() as session:
        admin = AdminUser(email=email, password_hash=password_hash(), display_name="ops", role=role)
        session.add(admin)
        await session.commit()
        admin_id = admin.id
    token = await operator_bearer(client, email=email)
    return {"Authorization": f"Bearer {token}"}, admin_id


def _alert(
    session,
    rule_id: str,
    entity_type: str = "instance",
    entity_key: str = "instance",
    *,
    state: str = "open",
    notify_state: str = "none",
) -> SecopsAlert:
    rule = RULE_BY_ID.get(rule_id)
    row = SecopsAlert(
        id=uuid4(),
        rule_id=rule_id,
        category=rule.category if rule else "platform",
        severity=rule.severity if rule else "low",
        mode=rule.mode if rule else "live",
        state=state,
        entity_type=entity_type,
        entity_key=entity_key,
        first_seen_at=NOW,
        last_seen_at=NOW,
        evidence={"observed": 1, "threshold": 1, "window_seconds": 60},
        notify_state=notify_state,
        key_id=pseudonym.key_id(),
    )
    session.add(row)
    return row


def _event(session, kind: str, at: datetime = NOW, **fields) -> SecopsEvent:
    row = SecopsEvent(
        bucket=at.replace(minute=0, second=0, microsecond=0),
        dedupe_key=secrets.token_bytes(32),
        kind=kind,
        category="account",
        attrs={},
        count=1,
        first_seen_at=at.replace(microsecond=0),
        last_seen_at=at,
        key_id=pseudonym.key_id(),
        **fields,
    )
    session.add(row)
    return row


async def _user(session, email: str | None = None, **fields) -> User:
    user = User(
        email=email or f"{uuid4().hex[:10]}@example.com",
        display_name="Private Name",
        password_hash="unused",
        **fields,
    )
    session.add(user)
    await session.flush()
    return user


async def _pat(session, user: User) -> PersonalAccessToken:
    family = Family(name="Private Family")
    session.add(family)
    await session.flush()
    row = PersonalAccessToken(
        user_id=user.id,
        family_id=family.id,
        name="Private token name",
        token_hash=secrets.token_hex(32),
        last_four="a1b2",
        scopes=["measurements:read"],
        read_only=True,
    )
    session.add(row)
    await session.flush()
    return row


def _mute(session, *, admin_id: UUID) -> SecopsMute:
    row = SecopsMute(
        id=uuid4(),
        rule_id=MUTABLE_RULE,
        reason="noisy_rule",
        created_by_admin_id=admin_id,
        created_at=datetime.now(UTC),
        expires_at=datetime.now(UTC) + timedelta(days=1),
        key_id=pseudonym.key_id(),
    )
    row.mac = pseudonym.mac(mutes._payload(row))
    session.add(row)
    return row


def _block(session) -> SecopsBlock:
    row = SecopsBlock(
        id=uuid4(),
        level="coarse",
        network_hash=secrets.token_bytes(32),
        created_at=datetime.now(UTC),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        key_id=pseudonym.key_id(),
    )
    row.mac = pseudonym.mac(blocks._payload(row))
    session.add(row)
    return row


@dataclass(frozen=True)
class World:
    high: UUID
    medium: UUID
    user: UUID
    token: UUID
    mute: UUID
    block: UUID
    account_alert: UUID


async def _world(admin_id: UUID) -> World:
    async with appdb.SessionLocal() as session:
        user = await _user(session)
        token = await _pat(session, user)
        high = _alert(session, HIGH_RULE, "instance", "instance")
        medium = _alert(session, MEDIUM_RULE, "instance", "instance")
        account = _alert(session, HIGH_RULE, "account", str(user.id))
        mute = _mute(session, admin_id=admin_id)
        block = _block(session)
        await session.commit()
        return World(high.id, medium.id, user.id, token.id, mute.id, block.id, account.id)


@dataclass(frozen=True)
class Mutation:
    name: str
    method: str
    path: Callable[[World], str]
    body: Callable[[World, UUID], dict[str, Any] | None]
    target: Callable[[World, UUID], UUID] = lambda _world, target: target


def _block_body(_world: World, target: UUID) -> dict[str, Any]:
    return {
        "target": str(target),
        "level": "network",
        "network_key": NETWORK_KEY,
        "duration": "1h",
        "confirmation": "block with no data",
    }


MUTATIONS = (
    Mutation(
        "resolve-high",
        "POST",
        lambda w: f"{BASE}/alerts/{w.high}/transition",
        lambda _w, _t: {"action": "resolve", "disposition": "benign"},
        lambda w, _t: w.high,
    ),
    Mutation(
        "lookup",
        "POST",
        lambda _w: f"{BASE}/entities/lookup",
        lambda _w, t: {
            "target": str(t),
            "kind": "ip",
            "value": PUBLIC_IP,
            "reason": "user_report",
        },
    ),
    Mutation(
        "mute-create",
        "POST",
        lambda _w: f"{BASE}/mutes",
        lambda _w, t: {
            "target": str(t),
            "rule_id": MUTABLE_RULE,
            "days": 1,
            "reason": "noisy_rule",
        },
    ),
    Mutation(
        "mute-end",
        "DELETE",
        lambda w: f"{BASE}/mutes/{w.mute}",
        lambda _w, _t: None,
        lambda w, _t: w.mute,
    ),
    Mutation("block-create", "POST", lambda _w: f"{BASE}/blocks", _block_body),
    Mutation(
        "block-lift",
        "DELETE",
        lambda w: f"{BASE}/blocks/{w.block}",
        lambda _w, _t: None,
        lambda w, _t: w.block,
    ),
    Mutation(
        "secure-account",
        "POST",
        lambda _w: f"{BASE}/respond/secure-account",
        lambda w, _t: {"target": str(w.user), "user_id": str(w.user)},
        lambda w, _t: w.user,
    ),
    Mutation(
        "revoke-token",
        "POST",
        lambda _w: f"{BASE}/respond/revoke-token",
        lambda w, _t: {"target": str(w.token), "token_id": str(w.token)},
        lambda w, _t: w.token,
    ),
)
MUTATION_IDS = [mutation.name for mutation in MUTATIONS]
# The role gate is the only check these meet: none takes a step-up. Called with the assignee's id
# as the target.
ROLE_ONLY_TRANSITIONS = tuple(
    Mutation(
        name,
        "POST",
        lambda w: f"{BASE}/alerts/{w.medium}/transition",
        body,
    )
    for name, body in (
        ("acknowledge-medium", lambda _w, _t: {"action": "acknowledge"}),
        ("assign-medium", lambda _w, t: {"action": "assign", "assignee_admin_id": str(t)}),
        ("resolve-medium", lambda _w, _t: {"action": "resolve", "disposition": "benign"}),
    )
)


async def _effects(world: World) -> dict[str, Any]:
    async with appdb.SessionLocal() as session:
        medium = await session.get(SecopsAlert, world.medium)
        return {
            "alert": (await session.get(SecopsAlert, world.high)).state,
            "medium": (medium.state, medium.assignee_admin_id),
            "mutes": await session.scalar(
                select(func.count()).select_from(SecopsMute).where(SecopsMute.ended_at.is_(None))
            ),
            "blocks": await session.scalar(
                select(func.count()).select_from(SecopsBlock).where(SecopsBlock.lifted_at.is_(None))
            ),
            "password": (await session.get(User, world.user)).password_hash,
            "token": (await session.get(PersonalAccessToken, world.token)).revoked_at,
            "views": await _audit_count(session, AuditAction.secops_entity_view),
        }


async def _audit_count(session, action: AuditAction) -> int:
    return await session.scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.action == action)
    )


async def _audit_rows(action: AuditAction) -> list[AuditLog]:
    async with appdb.SessionLocal() as session:
        return list(await session.scalars(select(AuditLog).where(AuditLog.action == action)))


async def _call(client, mutation: Mutation, world: World, headers: dict[str, str], target: UUID):
    return await client.request(
        mutation.method,
        mutation.path(world),
        json=mutation.body(world, target),
        headers=headers,
    )


async def _with_store(store: Any, call: Callable[[], Awaitable[Any]]) -> Any:
    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: store
    try:
        return await call()
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


def _read_paths(world: World) -> list[str]:
    return [
        f"{BASE}/health",
        f"{BASE}/overview?hours=24",
        f"{BASE}/posture",
        f"{BASE}/activity?hours=24",
        f"{BASE}/alerts",
        f"{BASE}/alerts/{world.high}",
        f"{BASE}/events",
        f"{BASE}/entities/account/{world.user}?alert_id={world.account_alert}",
        f"{BASE}/assignees",
        f"{BASE}/rules",
        f"{BASE}/sensors",
        f"{BASE}/blocks",
        f"{BASE}/blocks/preview?level=network&network_key={NETWORK_KEY}",
        # Agent keys and proposals are hosted routes.
        *([f"{BASE}/agent-keys", f"{BASE}/proposals"] if hosted() else []),
    ]


@pytest.mark.asyncio
async def test_health_is_open_to_every_operator_role(client):
    for role in AdminRole:
        headers, _ = await _operator(client, role)
        reply = await client.get(f"{BASE}/health", headers=headers)
        assert reply.status_code == 200, reply.text
        assert reply.json()["enabled"] is True

    reply = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "patient@example.com",
            "password": "correct horse battery staple",
            "display_name": "patient",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert reply.status_code == 201, reply.text
    patient = {"Authorization": f"Bearer {reply.json()['access_token']}"}
    assert (await client.get(f"{BASE}/health", headers=patient)).status_code == 401


@pytest.mark.asyncio
async def test_support_is_refused_everywhere_else(client):
    root, root_id = await _operator(client, AdminRole.super_admin)
    world = await _world(root_id)
    headers, _ = await _operator(client, AdminRole.support)
    before = await _effects(world)
    for path in _read_paths(world)[1:]:
        reply = await client.get(path, headers=headers)
        assert reply.status_code == 403, path
    for mutation in MUTATIONS:
        reply = await _call(client, mutation, world, headers, uuid4())
        assert reply.status_code == 403, mutation.name
    for mutation in ROLE_ONLY_TRANSITIONS:
        reply = await _call(client, mutation, world, headers, root_id)
        assert (reply.status_code, reply.json().get("detail")) == (
            403,
            "requires admin role or higher",
        ), mutation.name
    assert await _effects(world) == before


@pytest.mark.asyncio
async def test_admin_reads(client):
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    for path in _read_paths(world):
        reply = await client.get(path, headers=headers)
        assert reply.status_code == 200, f"{path}: {reply.text}"


@pytest.mark.asyncio
async def test_mutes_need_super_admin(client):
    admin, admin_id = await _operator(client)
    world = await _world(admin_id)
    target = uuid4()
    headers = await with_step_up(client, admin, PURPOSE, target)
    body = {"target": str(target), "rule_id": MUTABLE_RULE, "days": 1, "reason": "noisy_rule"}
    assert (await client.post(f"{BASE}/mutes", json=body, headers=headers)).status_code == 403
    assert (await client.delete(f"{BASE}/mutes/{world.mute}", headers=headers)).status_code == 403

    root, _ = await _operator(client, AdminRole.super_admin)
    headers = await with_step_up(client, root, PURPOSE, target)
    reply = await client.post(f"{BASE}/mutes", json=body, headers=headers)
    assert reply.status_code == 200, reply.text
    assert reply.json()["id"] == str(target)
    assert reply.json()["enforced"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", MUTATIONS, ids=MUTATION_IDS)
async def test_every_mutation_needs_a_fresh_receipt(client, mutation):
    root, root_id = await _operator(client, AdminRole.super_admin)
    world = await _world(root_id)
    target = uuid4()
    before = await _effects(world)

    reply = await _call(client, mutation, world, root, target)
    assert reply.status_code == 403, reply.text
    assert reply.json()["detail"] == "operator_step_up_required"
    assert await _effects(world) == before

    headers = await with_step_up(client, root, PURPOSE, mutation.target(world, target))
    reply = await _call(client, mutation, world, headers, target)
    assert 200 <= reply.status_code < 300, reply.text
    assert await _effects(world) != before


@pytest.mark.asyncio
async def test_transition_on_a_medium_alert_needs_no_receipt(client):
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    for body, state in (
        ({"action": "acknowledge"}, "acknowledged"),
        ({"action": "resolve", "disposition": "benign"}, "resolved"),
        ({"action": "reopen"}, "open"),
    ):
        reply = await client.post(
            f"{BASE}/alerts/{world.medium}/transition", json=body, headers=headers
        )
        assert reply.status_code == 200, reply.text
        assert reply.json()["state"] == state
        assert reply.json()["description"]

    # Only closing a high or critical alert is gated: acknowledging one is not.
    reply = await client.post(
        f"{BASE}/alerts/{world.high}/transition", json={"action": "acknowledge"}, headers=headers
    )
    assert reply.status_code == 200, reply.text


async def _panel_key(session, entity_type: str) -> str:
    if entity_type == "network":
        return NETWORK_KEY
    if entity_type == "coarse":
        return COARSE_KEY
    user = await _user(session)
    if entity_type == "account":
        return str(user.id)
    token = await _pat(session, user)
    key = pseudonym.token_hash(str(token.id))
    _event(session, SignalKind.PAT_DENIED.value, user_id=user.id, token_hash=key)
    return key.hex()


@pytest.mark.asyncio
@pytest.mark.parametrize("entity_type", ["account", "token", "network", "coarse"])
async def test_reopen_of_an_alert_with_a_panel_needs_a_receipt(client, entity_type):
    """A reopened alert reaches its entity, so the reopen costs what a lookup costs."""
    headers, _ = await _operator(client)
    async with appdb.SessionLocal() as session:
        key = await _panel_key(session, entity_type)
        alert_id = _alert(session, MEDIUM_RULE, entity_type, key, state="resolved").id
        await session.commit()
    panel = f"{BASE}/entities/{entity_type}/{key}?alert_id={alert_id}"
    path = f"{BASE}/alerts/{alert_id}/transition"

    reply = await client.get(panel, headers=headers)
    assert (reply.status_code, reply.json()["detail"]) == (404, "entity_not_reachable")
    reply = await client.post(path, json={"action": "reopen"}, headers=headers)
    assert (reply.status_code, reply.json()["detail"]) == (403, "operator_step_up_required")
    assert (await client.get(f"{BASE}/alerts/{alert_id}", headers=headers)).json()[
        "state"
    ] == "resolved"
    assert (await client.get(panel, headers=headers)).status_code == 404

    stepped = await with_step_up(client, headers, PURPOSE, alert_id)
    reply = await client.post(path, json={"action": "reopen"}, headers=stepped)
    assert (reply.status_code, reply.json()["state"]) == (200, "open")
    assert (await client.get(panel, headers=headers)).status_code == 200


@pytest.mark.asyncio
async def test_receipt_is_bound_to_its_target(client):
    root, root_id = await _operator(client, AdminRole.super_admin)
    world = await _world(root_id)
    mutation = next(m for m in MUTATIONS if m.name == "block-create")
    before = await _effects(world)

    other_target = await with_step_up(client, root, PURPOSE, uuid4())
    reply = await _call(client, mutation, world, other_target, uuid4())
    assert (reply.status_code, reply.json()["detail"]) == (403, "operator_step_up_required")

    target = uuid4()
    other_purpose = await with_step_up(client, root, "destructive", target)
    reply = await _call(client, mutation, world, other_purpose, target)
    assert (reply.status_code, reply.json()["detail"]) == (403, "operator_step_up_required")
    assert await _effects(world) == before


@pytest.mark.asyncio
async def test_receipt_is_single_use(client):
    root, _ = await _operator(client, AdminRole.super_admin)
    target = uuid4()
    headers = await with_step_up(client, root, PURPOSE, target)
    body = {**_block_body(None, target), "level": "coarse", "network_key": COARSE_KEY}
    assert (await client.post(f"{BASE}/blocks", json=body, headers=headers)).status_code == 200

    body = {**body, "network_key": "ab" * 32}
    reply = await client.post(f"{BASE}/blocks", json=body, headers=headers)
    assert (reply.status_code, reply.json()["detail"]) == (403, "operator_step_up_required")


@pytest.mark.asyncio
async def test_a_refused_action_keeps_its_receipt(client):
    headers, _ = await _operator(client)
    target = uuid4()
    stepped = await with_step_up(client, headers, PURPOSE, target)
    body = _block_body(None, target)
    refused = {**body, "confirmation": None}

    reply = await client.post(f"{BASE}/blocks", json=refused, headers=stepped)
    assert (reply.status_code, reply.json()["detail"]) == (422, "coverage_confirmation_required")
    reply = await client.post(f"{BASE}/blocks", json=body, headers=stepped)
    assert reply.status_code == 200, reply.text


@pytest.mark.asyncio
async def test_every_view_is_audited(client):
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    path = f"{BASE}/entities/account/{world.user}?alert_id={world.account_alert}"

    reply = await client.get(path, headers=headers)
    assert reply.status_code == 200, reply.text
    assert reply.json()["account"]["email"] is None
    views = await _audit_rows(AuditAction.secops_entity_view)
    assert [(v.actor_type, v.actor_id) for v in views] == [(ActorType.admin, str(admin_id))]
    assert await _audit_rows(AuditAction.secops_email_reveal) == []

    reply = await client.get(f"{path}&reveal_email=true", headers=headers)
    assert "@example.com" in reply.json()["account"]["email"]
    assert len(await _audit_rows(AuditAction.secops_entity_view)) == 2
    reveals = await _audit_rows(AuditAction.secops_email_reveal)
    assert [(r.actor_type, r.actor_id) for r in reveals] == [(ActorType.admin, str(admin_id))]

    target = uuid4()
    body = {"target": str(target), "kind": "ip", "value": PUBLIC_IP, "reason": "incident"}
    stepped = await with_step_up(client, headers, PURPOSE, target)
    reply = await client.post(f"{BASE}/entities/lookup", json=body, headers=stepped)
    assert reply.status_code == 200, reply.text
    assert reply.json()["network"]["network_key"] == NETWORK_KEY
    views = await _audit_rows(AuditAction.secops_entity_view)
    assert sorted(v.reason for v in views) == ["alert", "alert", "lookup_incident"]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["open_entity", "lookup"])
async def test_no_panel_leaves_when_its_audit_row_cannot_commit(client, monkeypatch, route):
    """The audit row commits before the panel leaves. A commit left to `get_session` runs after the
    response is sent, so its failure would deliver a panel nobody recorded."""
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    async with appdb.SessionLocal() as session:
        email = (await session.get(User, world.user)).email
    if route == "lookup":
        target = uuid4()
        headers = await with_step_up(client, headers, PURPOSE, target)
        method, path = "POST", f"{BASE}/entities/lookup"
        body: dict[str, Any] | None = {
            "target": str(target),
            "kind": "email",
            "value": email,
            "reason": "incident",
        }
    else:
        method, path, body = (
            "GET",
            f"{BASE}/entities/account/{world.user}"
            f"?alert_id={world.account_alert}&reveal_email=true",
            None,
        )
    real_panel = getattr(entities, route)
    real_commit = AsyncSession.commit
    armed: list[bool] = []

    async def panel(*args: Any, **kwargs: Any) -> Any:
        built = await real_panel(*args, **kwargs)
        assert built.account is not None
        armed.append(True)
        return built

    async def commit(self: AsyncSession) -> None:
        if armed:
            raise RuntimeError("commit refused")
        await real_commit(self)

    # The fixture's transport re-raises whatever the app raised, even after a body was sent.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    with monkeypatch.context() as patched:
        patched.setattr(entities, route, panel)
        patched.setattr(AsyncSession, "commit", commit)
        async with AsyncClient(transport=transport, base_url="http://test") as raw:
            reply = await raw.request(method, path, json=body, headers=headers)

    assert armed
    assert reply.status_code == 500
    assert email not in reply.text
    assert str(world.user) not in reply.text
    assert "account" not in reply.text
    assert await _audit_rows(AuditAction.secops_entity_view) == []
    assert await _audit_rows(AuditAction.secops_email_reveal) == []


@pytest.mark.asyncio
async def test_account_panel_rows_are_bounded_and_live_tokens_come_first(client):
    """Only live tokens are capped, so an account's owner can grow its revoked rows at will."""
    rows = entities._PANEL_ROWS
    async with appdb.SessionLocal() as session:
        user = await _user(session)
        live = await _pat(session, user)
        live.created_at = NOW - timedelta(days=30)
        for _ in range(rows + 1):
            spent = await _pat(session, user)
            spent.revoked_at = NOW
        session.add_all(
            WebauthnCredential(user_id=user.id, credential_id=uuid4().hex, public_key=b"key")
            for _ in range(rows + 1)
        )
        await session.flush()
        panel = await entities.account_panel(session, user.id, reveal_email=False, now=NOW)

    assert (len(panel.tokens), len(panel.passkeys)) == (rows, rows)
    assert panel.tokens[0].id == live.id


@pytest.mark.asyncio
async def test_token_walk_is_bounded_and_keeps_live_tokens(client, monkeypatch):
    monkeypatch.setattr(entities, "_TOKEN_WALK", 2, raising=False)
    async with appdb.SessionLocal() as session:
        user = await _user(session)
        live = await _pat(session, user)
        live.created_at = NOW - timedelta(days=30)
        past_the_walk = await _pat(session, user)
        past_the_walk.created_at = NOW - timedelta(days=20)
        past_the_walk.revoked_at = NOW
        newest = await _pat(session, user)
        newest.created_at = NOW - timedelta(days=10)
        newest.revoked_at = NOW
        live_key = pseudonym.token_hash(str(live.id))
        spent_key = pseudonym.token_hash(str(past_the_walk.id))
        for key in (live_key, spent_key):
            _event(session, SignalKind.PAT_DENIED.value, user_id=user.id, token_hash=key)
        await session.flush()

        assert await entities.resolve_token(session, live_key.hex()) is live
        assert await entities.resolve_token(session, spent_key.hex()) is None


@pytest.mark.asyncio
async def test_a_panel_shows_a_reissued_recovery_phrase(client):
    """Securing an account cannot end the phrase, so the console must be told it exists."""
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    async with appdb.SessionLocal() as session:
        session.add(
            AuditLog(
                actor_type=ActorType.user,
                actor_id=str(world.user),
                action=AuditAction.key_rewrap_recovery,
                created_at=datetime.now(UTC),
            )
        )
        await session.commit()
    reply = await client.get(
        f"{BASE}/entities/account/{world.user}?alert_id={world.account_alert}", headers=headers
    )
    assert reply.status_code == 200, reply.text
    actions = [change["action"] for change in reply.json()["account"]["credential_changes"]]
    assert "key_rewrap_recovery" in actions


@pytest.mark.asyncio
async def test_disabled_mutations_answer_409(client, monkeypatch):
    root, root_id = await _operator(client, AdminRole.super_admin)
    world = await _world(root_id)
    before = await _effects(world)
    monkeypatch.setattr(get_settings(), "secops_enabled", False)

    for mutation in MUTATIONS:
        if mutation.name == "resolve-high":
            continue
        reply = await _call(client, mutation, world, root, uuid4())
        assert reply.status_code == 409, f"{mutation.name}: {reply.text}"
        assert reply.json()["detail"] == "secops_disabled"
    for action in ("acknowledge", "assign", "reopen"):
        reply = await client.post(
            f"{BASE}/alerts/{world.medium}/transition", json={"action": action}, headers=root
        )
        assert (reply.status_code, reply.json()["detail"]) == (409, "secops_disabled"), action
    assert await _effects(world) == before

    reply = await client.get(f"{BASE}/health", headers=root)
    assert (reply.status_code, reply.json()["enabled"]) == (200, False)
    assert (await client.get(f"{BASE}/rules", headers=root)).status_code == 200


@pytest.mark.asyncio
async def test_a_rollback_cannot_strand_an_alert_with_its_identifier(client, monkeypatch):
    """Only a closed alert reaches the 90-day clear, and the tick that auto-closes is off."""
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    monkeypatch.setattr(get_settings(), "secops_enabled", False)
    path = f"{BASE}/alerts/{world.account_alert}/transition"
    body = {"action": "resolve", "disposition": "benign"}

    reply = await client.post(path, json=body, headers=headers)
    assert (reply.status_code, reply.json()["detail"]) == (403, "operator_step_up_required")

    stepped = await with_step_up(client, headers, PURPOSE, world.account_alert)
    reply = await client.post(path, json=body, headers=stepped)
    assert (reply.status_code, reply.json()["state"]) == (200, "resolved")

    await prune.run_prune(now=datetime.now(UTC) + timedelta(days=ALERT_ENTITY_CLEAR_DAYS + 1))
    async with appdb.SessionLocal() as session:
        assert (await session.get(SecopsAlert, world.account_alert)).entity_key == "cleared"


class SketchStore(ScriptClient):
    async def pfcount(self, *keys: str) -> int:
        return 3


@pytest.mark.asyncio
async def test_block_with_short_coverage_needs_the_phrase(client):
    headers, _ = await _operator(client)
    target = uuid4()
    stepped = await with_step_up(client, headers, PURPOSE, target)
    body = {**_block_body(None, target), "confirmation": "block with data"}
    reply = await client.post(f"{BASE}/blocks", json=body, headers=stepped)
    assert (reply.status_code, reply.json()["detail"]) == (422, "coverage_confirmation_required")

    body["confirmation"] = "block with no data"
    reply = await client.post(f"{BASE}/blocks", json=body, headers=stepped)
    assert reply.status_code == 200, reply.text
    assert reply.json()["enforced"] is True


@pytest.mark.asyncio
async def test_block_with_full_coverage_needs_no_phrase(client):
    headers, _ = await _operator(client)
    async with appdb.SessionLocal() as session:
        _event(
            session,
            SignalKind.LOGIN_SUCCESS.value,
            at=datetime.now(UTC) - timedelta(days=8),
            network_hash=bytes.fromhex(NETWORK_KEY),
        )
        await session.commit()

    preview = f"{BASE}/blocks/preview?level=network&network_key={NETWORK_KEY}"

    async def read():
        return await client.get(preview, headers=headers)

    reply = await _with_store(SketchStore(), read)
    assert reply.status_code == 200, reply.text
    assert reply.json()["coverage_complete"] is True
    assert reply.json()["confirmation_phrase"] is None

    target = uuid4()
    stepped = await with_step_up(client, headers, PURPOSE, target)
    body = {**_block_body(None, target), "confirmation": None}

    async def block():
        return await client.post(f"{BASE}/blocks", json=body, headers=stepped)

    reply = await _with_store(SketchStore(), block)
    assert reply.status_code == 200, reply.text


@pytest.mark.asyncio
async def test_key_from_another_level_needs_the_phrase(client):
    """A network key carries no meaning at coarse level: such a block would refuse nobody."""
    headers, _ = await _operator(client)
    async with appdb.SessionLocal() as session:
        _event(
            session,
            SignalKind.LOGIN_SUCCESS.value,
            at=datetime.now(UTC) - timedelta(days=8),
            network_hash=bytes.fromhex(NETWORK_KEY),
        )
        await session.commit()

    async def read():
        return await client.get(
            f"{BASE}/blocks/preview?level=coarse&network_key={NETWORK_KEY}", headers=headers
        )

    reply = await _with_store(SketchStore(), read)
    assert reply.json()["coverage_days"] == 0
    assert reply.json()["coverage_complete"] is False
    assert reply.json()["confirmation_phrase"] == "block with no data"

    target = uuid4()
    stepped = await with_step_up(client, headers, PURPOSE, target)
    body = {
        "target": str(target),
        "level": "coarse",
        "network_key": NETWORK_KEY,
        "duration": "1h",
    }

    async def block():
        return await client.post(f"{BASE}/blocks", json=body, headers=stepped)

    reply = await _with_store(SketchStore(), block)
    assert (reply.status_code, reply.json()["detail"]) == (422, "coverage_confirmation_required")


@pytest.mark.asyncio
async def test_network_then_coarse_from_one_alert(client):
    headers, _ = await _operator(client)
    async with appdb.SessionLocal() as session:
        alert = _alert(session, HIGH_RULE, "network", NETWORK_KEY)
        await session.commit()
        alert_id = alert.id

    async def block(level: str, key: str):
        stepped = await with_step_up(client, headers, PURPOSE, alert_id)
        return await client.post(
            f"{BASE}/blocks",
            json={
                "target": str(alert_id),
                "alert_id": str(alert_id),
                "level": level,
                "network_key": key,
                "duration": "24h",
                "confirmation": "block with no data",
            },
            headers=stepped,
        )

    first = await block("network", NETWORK_KEY)
    assert first.status_code == 200, first.text
    second = await block("coarse", COARSE_KEY)
    assert second.status_code == 200, second.text
    assert first.json()["id"] != second.json()["id"]
    assert {first.json()["alert_id"], second.json()["alert_id"]} == {str(alert_id)}

    again = await block("network", NETWORK_KEY)
    assert (again.status_code, again.json()["detail"]) == (409, "block_active")


@pytest.mark.asyncio
async def test_a_block_reads_unenforced_while_the_switch_is_off(client, monkeypatch):
    """Only an enabled process loads the refused set, so a rollback refuses nobody."""
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    async with appdb.SessionLocal() as session:
        key = (await session.get(SecopsBlock, world.block)).network_hash.hex()
        alert_id = _alert(session, HIGH_RULE, "coarse", key).id
        await session.commit()

    path = f"{BASE}/entities/coarse/{key}?alert_id={alert_id}"

    async def enforced(*rows: dict[str, Any]) -> list[bool]:
        listed = (await client.get(f"{BASE}/blocks", headers=headers)).json()["items"]
        return [row["enforced"] for row in (*listed, *rows) if row["id"] == str(world.block)]

    panel = (await client.get(path, headers=headers)).json()["network"]["blocks"]
    assert await enforced(*panel) == [True, True]
    monkeypatch.setattr(get_settings(), "secops_enabled", False)
    assert await enforced() == [False]
    # The panel closes with the switch, so the list is the one place a rollback reads a block.
    assert (await client.get(path, headers=headers)).status_code == 409


@pytest.mark.asyncio
async def test_action_naming_a_missing_alert_is_refused(client):
    headers, _ = await _operator(client)
    target = uuid4()
    stepped = await with_step_up(client, headers, PURPOSE, target)
    body = {**_block_body(None, target), "alert_id": str(uuid4())}
    reply = await client.post(f"{BASE}/blocks", json=body, headers=stepped)
    assert (reply.status_code, reply.json()["detail"]) == (404, "alert_not_found")
    async with appdb.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(SecopsBlock)) == 0


@pytest.mark.asyncio
async def test_secure_account_from_alert_and_free_standing(client):
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)

    async def secure(user_id: UUID, *, alert_id: UUID | None) -> Any:
        stepped = await with_step_up(client, headers, PURPOSE, user_id)
        return await client.post(
            f"{BASE}/respond/secure-account",
            json={
                "target": str(user_id),
                "alert_id": None if alert_id is None else str(alert_id),
                "user_id": str(user_id),
            },
            headers=stepped,
        )

    reply = await secure(world.user, alert_id=world.account_alert)
    assert reply.status_code == 200, reply.text
    assert reply.json() == {
        "user_id": str(world.user),
        "sessions_revoked": True,
        "tokens_revoked": 1,
        "passkeys_removed": 0,
        "password_invalidated": True,
        "notice": "not_configured",
        "planted": {**NOTHING_PLANTED, "failed": False},
    }
    async with appdb.SessionLocal() as session:
        secured = await session.get(User, world.user)
        assert secured.password_hash.startswith("$argon2id$")
        other = (await _user(session)).id
        await session.commit()

    reply = await secure(other, alert_id=None)
    assert reply.status_code == 200, reply.text
    rows = await _audit_rows(AuditAction.secops_account_secured)
    assert sorted(r.resource for r in rows) == sorted((str(world.user), str(other)))
    assert {(r.actor_type, r.actor_id) for r in rows} == {(ActorType.admin, str(admin_id))}


def _record_order(monkeypatch, service: str) -> list[str]:
    """What ran, in order. A second session in this lane can read an uncommitted write, so reading
    the row back proves nothing about the commit."""
    order: list[str] = []
    real_commit = AsyncSession.commit
    real_service = getattr(secops_response, service)

    async def commit(self: AsyncSession) -> None:
        await real_commit(self)
        order.append("commit")

    async def action(*args: Any, **kwargs: Any) -> Any:
        result = await real_service(*args, **kwargs)
        order.append("action")
        return result

    monkeypatch.setattr(AsyncSession, "commit", commit)
    monkeypatch.setattr(secops_response, service, action)
    return order


@pytest.mark.asyncio
async def test_secure_account_mails_the_current_address_after_the_commit(client, monkeypatch):
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    async with appdb.SessionLocal() as session:
        email = (await session.get(User, world.user)).email
    order = _record_order(monkeypatch, "secure_account_locked")
    sent: list[tuple[str, str, UUID]] = []
    real_after_secure = secops_response.after_secure

    async def after_secure(redis: Any, secured: Any) -> Any:
        ended = await real_after_secure(redis, secured)
        order.append("after_secure")
        return ended

    async def notice(template, to, *, user_id, dedupe_id):
        order.append("notice")
        sent.append((template, to, user_id))
        return "failed"

    monkeypatch.setattr(secops_response, "after_secure", after_secure)
    monkeypatch.setattr(secops_response, "send_notice", notice)
    stepped = await with_step_up(client, headers, PURPOSE, world.user)
    reply = await client.post(
        f"{BASE}/respond/secure-account",
        json={"target": str(world.user), "user_id": str(world.user)},
        headers=stepped,
    )
    assert (reply.status_code, reply.json()["notice"]) == (200, "failed")
    assert sent == [("secured", email, world.user)]
    assert order[order.index("action") :][:4] == ["action", "commit", "after_secure", "notice"]


NOTHING_PLANTED = {
    "document_links": 0,
    "report_links": 0,
    "intake_links": 0,
    "connection_codes": 0,
    "claim_grants": 0,
    "invitations": 0,
    "schedules_paused": 0,
    "emergency_grants": 0,
    "emergency_requests": 0,
    "emergency_changes": [],
}


async def _secure_world_user(
    client, monkeypatch, *, in_family: bool = False
) -> tuple[World, Any, list[str]]:
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    if in_family:
        async with appdb.SessionLocal() as session:
            family = Family(name="Private Family")
            session.add(family)
            await session.flush()
            session.add(Membership(user_id=world.user, family_id=family.id, role=Role.owner))
            await session.commit()
    templates: list[str] = []

    async def notice(template, to, *, user_id, dedupe_id):
        templates.append(template)
        return "sent"

    monkeypatch.setattr(secops_response, "send_notice", notice)
    stepped = await with_step_up(client, headers, PURPOSE, world.user)
    reply = await client.post(
        f"{BASE}/respond/secure-account",
        json={"target": str(world.user), "user_id": str(world.user)},
        headers=stepped,
    )
    return world, reply, templates


@pytest.mark.asyncio
async def test_secure_account_reports_what_it_ended_beyond_the_session(client, monkeypatch):
    async def end_planted(user_id: UUID, **_kwargs: Any) -> Any:
        return secops_response.PlantedEnded(document_links=2, invitations=1, schedules_paused=3)

    monkeypatch.setattr(secops_response, "end_planted", end_planted)
    _, reply, templates = await _secure_world_user(client, monkeypatch)
    assert reply.status_code == 200, reply.text
    assert reply.json()["planted"] == {
        **NOTHING_PLANTED,
        "document_links": 2,
        "invitations": 1,
        "schedules_paused": 3,
        "failed": False,
    }
    assert templates == ["secured"]


@pytest.mark.asyncio
async def test_a_failed_planted_step_is_reported_and_the_secure_stands(client, monkeypatch):
    """A family step that cannot finish (its lock timed out, say) leaves links live: the operator
    and the patient are told, and the secure itself is not undone."""

    async def lock_timeout(*_args: Any, **_kwargs: Any) -> bool:
        raise TimeoutError

    monkeypatch.setattr(secops_response, "acquire_family_crypto_lock", lock_timeout)
    world, reply, templates = await _secure_world_user(client, monkeypatch, in_family=True)
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["planted"] == {**NOTHING_PLANTED, "failed": True}
    assert (body["sessions_revoked"], body["password_invalidated"]) == (True, True)
    assert templates == ["secured_partial"]
    async with appdb.SessionLocal() as session:
        assert (await session.get(User, world.user)).password_hash.startswith("$argon2id$")


@pytest.mark.asyncio
async def test_token_alert_reaches_revoke(client):
    headers, admin_id = await _operator(client)
    async with appdb.SessionLocal() as session:
        user = await _user(session, email="token-owner@example.com")
        token = await _pat(session, user)
        token_id = token.id
        key = pseudonym.token_hash(str(token.id))
        _event(
            session,
            SignalKind.PAT_DENIED.value,
            at=datetime.now(UTC),
            user_id=user.id,
            token_hash=key,
        )
        alert = _alert(session, "exfil.pat_abuse", "token", key.hex())
        await session.commit()
        alert_id = alert.id

    reply = await client.get(
        f"{BASE}/entities/token/{key.hex()}?alert_id={alert_id}", headers=headers
    )
    assert reply.status_code == 200, reply.text
    assert reply.json()["token_id"] == str(token_id)

    stepped = await with_step_up(client, headers, PURPOSE, token_id)
    body = {"target": str(token_id), "alert_id": str(alert_id), "token_id": str(token_id)}
    reply = await client.post(f"{BASE}/respond/revoke-token", json=body, headers=stepped)
    assert reply.status_code == 200, reply.text
    assert reply.json()["token_id"] == str(token_id)
    assert reply.json()["notice"] == "not_configured"
    assert reply.json()["revoked_at"].endswith(("Z", "+00:00"))
    assert [r.actor_id for r in await _audit_rows(AuditAction.api_token_revoke)] == [str(admin_id)]

    stepped = await with_step_up(client, headers, PURPOSE, token_id)
    reply = await client.post(f"{BASE}/respond/revoke-token", json=body, headers=stepped)
    assert (reply.status_code, reply.json()["detail"]) == (409, "token_already_revoked")


@pytest.mark.asyncio
async def test_revoke_from_an_alert_leaves_the_alert_on_its_record(client):
    headers, _ = await _operator(client)
    async with appdb.SessionLocal() as session:
        user = await _user(session, email="alert-record@example.com")
        token_id = (await _pat(session, user)).id
        alert = _alert(session, "exfil.pat_abuse", "account", str(user.id))
        await session.commit()
        alert_id = alert.id

    stepped = await with_step_up(client, headers, PURPOSE, token_id)
    reply = await client.post(
        f"{BASE}/respond/revoke-token",
        json={"target": str(token_id), "alert_id": str(alert_id), "token_id": str(token_id)},
        headers=stepped,
    )

    assert reply.status_code == 200, reply.text
    [audit] = await _audit_rows(AuditAction.api_token_revoke)
    assert audit.resource == str(token_id)
    assert sorted(audit.evidence_ids) == sorted((str(token_id), str(alert_id)))


@pytest.mark.asyncio
async def test_revoking_with_no_alert_names_only_the_token(client):
    headers, _ = await _operator(client)
    async with appdb.SessionLocal() as session:
        user = await _user(session, email="no-alert@example.com")
        token_id = (await _pat(session, user)).id
        await session.commit()

    stepped = await with_step_up(client, headers, PURPOSE, token_id)
    reply = await client.post(
        f"{BASE}/respond/revoke-token",
        json={"target": str(token_id), "token_id": str(token_id)},
        headers=stepped,
    )

    assert reply.status_code == 200, reply.text
    [audit] = await _audit_rows(AuditAction.api_token_revoke)
    assert audit.evidence_ids == [str(token_id)]


@pytest.mark.asyncio
async def test_an_expired_token_is_not_revoked(client, monkeypatch):
    headers, _ = await _operator(client)
    async with appdb.SessionLocal() as session:
        user = await _user(session, email="expired-owner@example.com")
        token = await _pat(session, user)
        token.expires_at = datetime.now(UTC) - timedelta(hours=1)
        await session.commit()
        token_id = token.id
    monkeypatch.setattr(secops_response, "send_notice", _forbidden)

    stepped = await with_step_up(client, headers, PURPOSE, token_id)
    body = {"target": str(token_id), "token_id": str(token_id)}
    reply = await client.post(f"{BASE}/respond/revoke-token", json=body, headers=stepped)

    assert (reply.status_code, reply.json()["detail"]) == (409, "token_expired")
    async with appdb.SessionLocal() as session:
        assert (await session.get(PersonalAccessToken, token_id)).revoked_at is None
    assert await _audit_rows(AuditAction.api_token_revoke) == []


@pytest.mark.asyncio
async def test_revoke_notice_goes_to_the_owner(client, monkeypatch):
    headers, _ = await _operator(client)
    async with appdb.SessionLocal() as session:
        user = await _user(session, email="owner-notice@example.com")
        token_id = (await _pat(session, user)).id
        user_id = user.id
        await session.commit()
    order = _record_order(monkeypatch, "revoke_token_locked")
    sent: list[tuple[str, str, UUID]] = []

    async def notice(template, to, *, user_id, dedupe_id):
        order.append("notice")
        sent.append((template, to, user_id))
        return "sent"

    monkeypatch.setattr(secops_response, "send_notice", notice)
    stepped = await with_step_up(client, headers, PURPOSE, token_id)
    reply = await client.post(
        f"{BASE}/respond/revoke-token",
        json={"target": str(token_id), "token_id": str(token_id)},
        headers=stepped,
    )
    assert (reply.status_code, reply.json()["notice"]) == (200, "sent")
    assert sent == [("token_revoked", "owner-notice@example.com", user_id)]
    assert order[order.index("action") :][:3] == ["action", "commit", "notice"]


@pytest.mark.asyncio
async def test_a_receipt_for_one_object_cannot_pay_for_another(client):
    """A receipt earned to close an alert once secured whichever account the body named."""
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    before = await _effects(world)
    stepped = await with_step_up(client, headers, PURPOSE, world.high)

    for path, body, own in (
        (
            "/respond/secure-account",
            {
                "target": str(world.high),
                "alert_id": str(world.account_alert),
                "user_id": str(world.user),
            },
            world.user,
        ),
        (
            "/respond/revoke-token",
            {"target": str(world.high), "token_id": str(world.token)},
            world.token,
        ),
    ):
        reply = await client.post(f"{BASE}{path}", json=body, headers=stepped)
        assert (reply.status_code, reply.json()["detail"]) == (422, "target_mismatch"), path
        reply = await client.post(
            f"{BASE}{path}", json={**body, "target": str(own)}, headers=stepped
        )
        assert (reply.status_code, reply.json()["detail"]) == (
            403,
            "operator_step_up_required",
        ), path
    assert await _effects(world) == before

    reply = await client.post(
        f"{BASE}/alerts/{world.high}/transition",
        json={"action": "resolve", "disposition": "benign"},
        headers=stepped,
    )
    assert (reply.status_code, reply.json()["state"]) == (200, "resolved")


@pytest.mark.asyncio
async def test_secure_account_names_only_an_alert_about_that_account(client):
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    async with appdb.SessionLocal() as session:
        stranger = await _user(session)
        elsewhere = _alert(session, HIGH_RULE, "account", str(stranger.id)).id
        token_key = pseudonym.token_hash(str(world.token)).hex()
        about_its_token = _alert(session, "exfil.pat_abuse", "token", token_key).id
        await session.commit()
    before = await _effects(world)
    stepped = await with_step_up(client, headers, PURPOSE, world.user)
    body = {"target": str(world.user), "user_id": str(world.user)}

    for alert_id in (elsewhere, about_its_token, world.high):
        reply = await client.post(
            f"{BASE}/respond/secure-account",
            json={**body, "alert_id": str(alert_id)},
            headers=stepped,
        )
        assert (reply.status_code, reply.json()["detail"]) == (409, "alert_entity_mismatch")
    assert await _effects(world) == before
    assert await _audit_rows(AuditAction.secops_account_secured) == []

    reply = await client.post(
        f"{BASE}/respond/secure-account",
        json={**body, "alert_id": str(world.account_alert)},
        headers=stepped,
    )
    assert reply.status_code == 200, reply.text


@pytest.mark.asyncio
async def test_revoke_names_only_an_alert_about_that_token_or_its_owner(client):
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    async with appdb.SessionLocal() as session:
        sibling = await _pat(session, await session.get_one(User, world.user))
        stranger = await _user(session)
        other_token = _alert(
            session, "exfil.pat_abuse", "token", pseudonym.token_hash(str(sibling.id)).hex()
        ).id
        other_account = _alert(session, HIGH_RULE, "account", str(stranger.id)).id
        this_token = _alert(
            session, "exfil.pat_abuse", "token", pseudonym.token_hash(str(world.token)).hex()
        ).id
        await session.commit()
    stepped = await with_step_up(client, headers, PURPOSE, world.token)
    body = {"target": str(world.token), "token_id": str(world.token)}

    for alert_id in (other_token, other_account, world.high):
        reply = await client.post(
            f"{BASE}/respond/revoke-token",
            json={**body, "alert_id": str(alert_id)},
            headers=stepped,
        )
        assert (reply.status_code, reply.json()["detail"]) == (409, "alert_entity_mismatch")
    async with appdb.SessionLocal() as session:
        assert (await session.get_one(PersonalAccessToken, world.token)).revoked_at is None
    assert await _audit_rows(AuditAction.api_token_revoke) == []

    missing = uuid4()
    reply = await client.post(
        f"{BASE}/respond/revoke-token",
        json={"target": str(missing), "token_id": str(missing), "alert_id": str(this_token)},
        headers=await with_step_up(client, headers, PURPOSE, missing),
    )
    assert (reply.status_code, reply.json()["detail"]) == (404, "token_not_found")

    reply = await client.post(
        f"{BASE}/respond/revoke-token", json={**body, "alert_id": str(this_token)}, headers=stepped
    )
    assert reply.status_code == 200, reply.text


@pytest.mark.asyncio
async def test_entity_panels_close_with_the_switch(client, monkeypatch):
    """Off processes no new personal data: only closing an alert stays open."""
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    monkeypatch.setattr(get_settings(), "secops_enabled", False)
    path = f"{BASE}/entities/account/{world.user}?alert_id={world.account_alert}"

    for query in ("", "&reveal_email=true"):
        reply = await client.get(f"{path}{query}", headers=headers)
        assert (reply.status_code, reply.json()["detail"]) == (409, "secops_disabled"), query
        assert "@example.com" not in reply.text
    assert await _audit_rows(AuditAction.secops_entity_view) == []
    assert await _audit_rows(AuditAction.secops_email_reveal) == []


@pytest.mark.asyncio
async def test_assign_then_filter(client):
    headers, admin_id = await _operator(client)
    other_headers, other_id = await _operator(client)
    world = await _world(admin_id)

    reply = await client.post(
        f"{BASE}/alerts/{world.medium}/transition",
        json={"action": "assign", "assignee_admin_id": str(other_id)},
        headers=headers,
    )
    assert reply.status_code == 200, reply.text
    assert reply.json()["assignee_admin_id"] == str(other_id)

    reply = await client.get(f"{BASE}/alerts?assignee={other_id}", headers=headers)
    assert [item["id"] for item in reply.json()["items"]] == [str(world.medium)]
    reply = await client.get(f"{BASE}/alerts?assignee={admin_id}", headers=headers)
    assert reply.json()["items"] == []

    async with appdb.SessionLocal() as session:
        own = _alert(session, MEDIUM_RULE, "operator", str(other_id))
        await session.commit()
        own_id = own.id
    for caller, body in (
        (other_headers, {"action": "acknowledge"}),
        (headers, {"action": "assign", "assignee_admin_id": str(other_id)}),
    ):
        reply = await client.post(f"{BASE}/alerts/{own_id}/transition", json=body, headers=caller)
        assert (reply.status_code, reply.json()["detail"]) == (403, "own_alert_refused")


@pytest.mark.asyncio
async def test_assign_needs_an_operator_who_can_work_the_alert(client):
    headers, admin_id = await _operator(client)
    _, support_id = await _operator(client, AdminRole.support)
    _, departed_id = await _operator(client)
    world = await _world(admin_id)
    async with appdb.SessionLocal() as session:
        (await session.get(AdminUser, departed_id)).is_active = False
        await session.commit()
    path = f"{BASE}/alerts/{world.medium}/transition"

    for assignee in (uuid4(), support_id, departed_id):
        body = {"action": "assign", "assignee_admin_id": str(assignee)}
        reply = await client.post(path, json=body, headers=headers)
        assert (reply.status_code, reply.json()["detail"]) == (422, "invalid_assignee")
    reply = await client.get(f"{BASE}/alerts/{world.medium}", headers=headers)
    assert reply.json()["assignee_admin_id"] is None

    body = {"action": "assign", "assignee_admin_id": str(admin_id)}
    assert (await client.post(path, json=body, headers=headers)).status_code == 200
    reply = await client.post(path, json={"action": "assign"}, headers=headers)
    assert (reply.status_code, reply.json()["assignee_admin_id"]) == (200, None)


@pytest.mark.asyncio
async def test_a_demoted_assignee_stays_until_someone_reassigns(client):
    headers, admin_id = await _operator(client)
    _, held_id = await _operator(client)
    _, other_id = await _operator(client)
    world = await _world(admin_id)
    path = f"{BASE}/alerts/{world.medium}/transition"
    body = {"action": "assign", "assignee_admin_id": str(held_id)}
    assert (await client.post(path, json=body, headers=headers)).status_code == 200
    async with appdb.SessionLocal() as session:
        (await session.get(AdminUser, held_id)).role = AdminRole.support
        (await session.get(AdminUser, other_id)).role = AdminRole.support
        await session.commit()

    kept = {**body, "checks_performed": ["reviewed_audit"]}
    reply = await client.post(path, json=kept, headers=headers)
    assert reply.status_code == 200, reply.text
    assert reply.json()["assignee_admin_id"] == str(held_id)
    assert reply.json()["checks_performed"] == ["reviewed_audit"]

    body = {"action": "assign", "assignee_admin_id": str(other_id)}
    reply = await client.post(path, json=body, headers=headers)
    assert (reply.status_code, reply.json()["detail"]) == (422, "invalid_assignee")


@pytest.mark.asyncio
async def test_assignees_are_exactly_who_the_server_accepts(client):
    headers, admin_id = await _operator(client)
    _, root_id = await _operator(client, AdminRole.super_admin)
    _, support_id = await _operator(client, AdminRole.support)
    _, departed_id = await _operator(client)
    world = await _world(admin_id)
    async with appdb.SessionLocal() as session:
        (await session.get(AdminUser, departed_id)).is_active = False
        await session.commit()

    reply = await client.get(f"{BASE}/assignees", headers=headers)

    assert reply.status_code == 200, reply.text
    offered = {row["id"] for row in reply.json()}
    assert {str(admin_id), str(root_id)} <= offered
    assert not {str(support_id), str(departed_id)} & offered
    assert all(set(row) == {"id", "display_name"} for row in reply.json())

    path = f"{BASE}/alerts/{world.medium}/transition"
    for assignee in (admin_id, root_id, support_id, departed_id):
        body = {"action": "assign", "assignee_admin_id": str(assignee)}
        reply = await client.post(path, json=body, headers=headers)
        assert (reply.status_code == 200) is (str(assignee) in offered)


@pytest.mark.asyncio
async def test_end_mute_needs_super_admin_and_a_receipt(client):
    root, root_id = await _operator(client, AdminRole.super_admin)
    admin, _ = await _operator(client)
    world = await _world(root_id)
    path = f"{BASE}/mutes/{world.mute}"

    stepped = await with_step_up(client, admin, PURPOSE, world.mute)
    assert (await client.delete(path, headers=stepped)).status_code == 403
    reply = await client.delete(path, headers=root)
    assert (reply.status_code, reply.json()["detail"]) == (403, "operator_step_up_required")

    stepped = await with_step_up(client, root, PURPOSE, world.mute)
    reply = await client.delete(path, headers=stepped)
    assert reply.status_code == 204, reply.text
    async with appdb.SessionLocal() as session:
        row = await session.get(SecopsMute, world.mute)
        assert (row.ended_at is not None, row.end_reason) == (True, "lifted")
    rows = await _audit_rows(AuditAction.secops_mute_end)
    assert [(r.actor_type, r.actor_id) for r in rows] == [(ActorType.admin, str(root_id))]

    stepped = await with_step_up(client, root, PURPOSE, world.mute)
    reply = await client.delete(path, headers=stepped)
    assert (reply.status_code, reply.json()["detail"]) == (404, "mute_not_found")


@pytest.mark.asyncio
async def test_lifted_block_answers_204_then_not_found(client):
    headers, admin_id = await _operator(client)
    world = await _world(admin_id)
    path = f"{BASE}/blocks/{world.block}"
    stepped = await with_step_up(client, headers, PURPOSE, world.block)
    assert (await client.delete(path, headers=stepped)).status_code == 204
    rows = await _audit_rows(AuditAction.secops_block_lift)
    assert [(r.actor_type, r.actor_id) for r in rows] == [(ActorType.admin, str(admin_id))]

    stepped = await with_step_up(client, headers, PURPOSE, world.block)
    reply = await client.delete(path, headers=stepped)
    assert (reply.status_code, reply.json()["detail"]) == (404, "block_not_found")


@pytest.mark.asyncio
async def test_mute_of_more_than_thirty_days_is_refused(client):
    root, _ = await _operator(client, AdminRole.super_admin)
    target = uuid4()
    stepped = await with_step_up(client, root, PURPOSE, target)
    body = {"target": str(target), "rule_id": MUTABLE_RULE, "days": 31, "reason": "noisy_rule"}
    reply = await client.post(f"{BASE}/mutes", json=body, headers=stepped)
    assert reply.status_code == 422
    # The schema bound answers first, so this route never reaches the service's `mute_too_long`.
    assert reply.json()["detail"][0]["type"] == "less_than_equal"
    async with appdb.SessionLocal() as session:
        assert await session.get(SecopsMute, target) is None


@pytest.mark.asyncio
async def test_mute_request_refuses_a_key_of_the_wrong_form(client):
    root, _ = await _operator(client, AdminRole.super_admin)
    target = uuid4()
    body = {
        "target": str(target),
        "rule_id": MUTABLE_RULE,
        "entity_type": "network",
        "entity_key": "203.0.113.9",
        "days": 1,
        "reason": "noisy_rule",
    }
    assert (await client.post(f"{BASE}/mutes", json=body, headers=root)).status_code == 422


@pytest.mark.asyncio
async def test_refusal_codes_are_strings(client):
    root, root_id = await _operator(client, AdminRole.super_admin)
    world = await _world(root_id)
    async with appdb.SessionLocal() as session:
        demo = await _user(session, is_demo=True)
        leaving = await _user(session)
        await new_request(
            session, scope="login", via="operator", requested_by=None, target_user_id=leaving.id
        )
        revoked = await _pat(session, demo)
        revoked.revoked_at = NOW
        expired = await _pat(session, demo)
        expired.expires_at = datetime.now(UTC) - timedelta(hours=1)
        missing_account = _alert(session, HIGH_RULE, "account", str(uuid4()))
        own = _alert(session, MEDIUM_RULE, "operator", str(root_id))
        critical = _alert(session, CRITICAL_DATA_RULE)
        await session.commit()
        ids = (demo.id, leaving.id, revoked.id, missing_account.id, own.id, critical.id)
        expired_id = expired.id
    demo_id, leaving_id, revoked_id, missing_alert, own_id, critical_id = ids

    async def refused(status, code, method, path, body=None, target=None):
        headers = root
        if target is not None:
            headers = await with_step_up(client, root, PURPOSE, target)
        reply = await client.request(method, f"{BASE}{path}", json=body, headers=headers)
        assert reply.status_code == status, f"{code}: {reply.text}"
        assert reply.json()["detail"] == code

    def mute(target, rule_id, **entity):
        return {
            "target": str(target),
            "rule_id": rule_id,
            "days": 1,
            "reason": "noisy_rule",
            **entity,
        }

    missing = uuid4()
    await refused(404, "alert_not_found", "GET", f"/alerts/{missing}")
    await refused(
        404, "alert_not_found", "POST", f"/alerts/{missing}/transition", {"action": "acknowledge"}
    )
    await refused(
        404, "entity_not_reachable", "GET", f"/entities/account/{world.user}?alert_id={missing}"
    )
    await refused(404, "mute_not_found", "DELETE", f"/mutes/{missing}", target=missing)
    await refused(404, "block_not_found", "DELETE", f"/blocks/{missing}", target=missing)
    await refused(
        404,
        "account_not_found",
        "POST",
        "/respond/secure-account",
        {"target": str(missing), "user_id": str(missing)},
        target=missing,
    )
    async with appdb.SessionLocal() as session:
        missing_key = (await session.get(SecopsAlert, missing_alert)).entity_key
    await refused(
        404, "account_not_found", "GET", f"/entities/account/{missing_key}?alert_id={missing_alert}"
    )
    await refused(
        404,
        "token_not_found",
        "POST",
        "/respond/revoke-token",
        {"target": str(missing), "token_id": str(missing)},
        target=missing,
    )
    await refused(
        404, "rule_not_found", "POST", "/mutes", mute(missing, "no.such_rule"), target=missing
    )
    await refused(
        403, "own_alert_refused", "POST", f"/alerts/{own_id}/transition", {"action": "acknowledge"}
    )
    await refused(403, "operator_step_up_required", "DELETE", f"/blocks/{world.block}")
    await refused(
        409, "rule_unmutable", "POST", "/mutes", mute(missing, UNMUTABLE_RULE), target=missing
    )
    await refused(
        409,
        "entity_unmutable",
        "POST",
        "/mutes",
        mute(
            missing,
            ENTITY_UNMUTABLE_RULE,
            entity_type="operator",
            entity_key=str(root_id),
        ),
        target=missing,
    )
    await refused(
        409,
        "demo_account",
        "POST",
        "/respond/secure-account",
        {"target": str(demo_id), "user_id": str(demo_id)},
        target=demo_id,
    )
    await refused(
        409,
        "erasure_pending",
        "POST",
        "/respond/secure-account",
        {"target": str(leaving_id), "user_id": str(leaving_id)},
        target=leaving_id,
    )
    await refused(
        409,
        "token_already_revoked",
        "POST",
        "/respond/revoke-token",
        {"target": str(revoked_id), "token_id": str(revoked_id)},
        target=revoked_id,
    )
    await refused(
        409,
        "token_expired",
        "POST",
        "/respond/revoke-token",
        {"target": str(expired_id), "token_id": str(expired_id)},
        target=expired_id,
    )
    await refused(
        409,
        "invalid_transition",
        "POST",
        f"/alerts/{world.medium}/transition",
        {"action": "reopen"},
    )
    await refused(
        422,
        "invalid_assignee",
        "POST",
        f"/alerts/{world.medium}/transition",
        {"action": "assign", "assignee_admin_id": str(missing)},
    )
    await refused(
        422,
        "disposition_required",
        "POST",
        f"/alerts/{world.high}/transition",
        {"action": "resolve"},
        target=world.high,
    )
    await refused(
        422,
        "breach_assessment_required",
        "POST",
        f"/alerts/{critical_id}/transition",
        {"action": "resolve", "disposition": "contained"},
        target=critical_id,
    )
    await refused(
        422,
        "invalid_lookup",
        "POST",
        "/entities/lookup",
        {"target": str(missing), "kind": "ip", "value": "not an address", "reason": "incident"},
        target=missing,
    )
    await refused(
        422,
        "coverage_confirmation_required",
        "POST",
        "/blocks",
        {**_block_body(None, missing), "confirmation": None},
        target=missing,
    )


@pytest.mark.asyncio
async def test_no_store_on_every_route(client):
    root, root_id = await _operator(client, AdminRole.super_admin)
    world = await _world(root_id)
    for path in _read_paths(world):
        reply = await client.get(path, headers=root)
        assert reply.status_code == 200, path
        assert "no-store" in reply.headers["cache-control"], path
    for mutation in MUTATIONS:
        reply = await _call(client, mutation, world, root, uuid4())
        assert "no-store" in reply.headers["cache-control"], mutation.name
    target = uuid4()
    stepped = await with_step_up(client, root, PURPOSE, target)
    mutation = next(m for m in MUTATIONS if m.name == "block-create")
    reply = await _call(client, mutation, world, stepped, target)
    assert reply.status_code == 200, reply.text
    assert "no-store" in reply.headers["cache-control"]


def _times(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [found for item in value.values() for found in _times(item)]
    if isinstance(value, list):
        return [found for item in value for found in _times(item)]
    return [value] if isinstance(value, str) and ISO_TIME.match(value) else []


@pytest.mark.asyncio
async def test_every_time_on_the_wire_is_aware_utc(client):
    """Console `formatUtc` reads a naive string as browser-local, and SQLite hands times back
    naive, so this runs in the lane where a forgotten normalisation would show."""
    root, root_id = await _operator(client, AdminRole.super_admin)
    world = await _world(root_id)
    now = datetime.now(UTC)
    async with appdb.SessionLocal() as session:
        user = await session.get(User, world.user)
        token = await session.scalar(select(PersonalAccessToken))
        token.last_used_at = now
        token.expires_at = now + timedelta(days=1)
        token.revoked_at = now
        _event(
            session,
            SignalKind.LOGIN_SUCCESS.value,
            at=now,
            user_id=user.id,
            network_hash=bytes.fromhex(NETWORK_KEY),
        )
        session.add(
            AuditLog(
                actor_type=ActorType.user,
                actor_id=str(user.id),
                action=AuditAction.password_change,
                created_at=now,
            )
        )
        resolved = _alert(session, HIGH_RULE, state="resolved")
        resolved.resolved_at = now
        resolved.breach_assessment = "suspected"
        resolved.breach_aware_at = now
        resolved.notified_at = now
        await session.commit()
        resolved_id = resolved.id

    stepped = await with_step_up(client, root, PURPOSE, world.block)
    assert (await client.delete(f"{BASE}/blocks/{world.block}", headers=stepped)).status_code == 204

    paths = [
        *_read_paths(world),
        f"{BASE}/alerts/{resolved_id}",
        f"{BASE}/alerts?state=resolved",
        f"{BASE}/events?hours=48",
    ]
    seen = []
    for path in paths:
        reply = await client.get(path, headers=root)
        assert reply.status_code == 200, f"{path}: {reply.text}"
        seen.extend(_times(reply.json()))
    assert len(seen) > 40
    assert [value for value in seen if not value.endswith(("Z", "+00:00"))] == []


@pytest.mark.asyncio
async def test_retired_rows_render_with_their_raw_kind(client):
    headers, _ = await _operator(client)
    async with appdb.SessionLocal() as session:
        row = _alert(session, "retired.rule")
        _event(session, "retired.kind", at=datetime.now(UTC))
        await session.commit()
        alert_id = row.id

    reply = await client.get(f"{BASE}/alerts", headers=headers)
    assert reply.status_code == 200, reply.text
    assert [item["title"] for item in reply.json()["items"]] == ["retired.rule"]
    assert (await client.get(f"{BASE}/alerts/{alert_id}", headers=headers)).status_code == 200
    reply = await client.get(f"{BASE}/events", headers=headers)
    assert [item["kind"] for item in reply.json()["items"]] == ["retired.kind"]
    assert (await client.get(f"{BASE}/activity", headers=headers)).status_code == 200
    assert (await client.get(f"{BASE}/overview", headers=headers)).status_code == 200


@pytest.mark.asyncio
async def test_a_closed_alert_can_still_owe_a_mail(client):
    """Closure never cancels delivery, so `pending` says nothing about the state."""
    headers, _ = await _operator(client)
    async with appdb.SessionLocal() as session:
        row = _alert(session, MEDIUM_RULE, notify_state="pending")
        await session.commit()
        alert_id = row.id
    reply = await client.post(
        f"{BASE}/alerts/{alert_id}/transition",
        json={"action": "resolve", "disposition": "benign"},
        headers=headers,
    )
    assert reply.status_code == 200, reply.text
    assert (reply.json()["state"], reply.json()["notify_state"]) == ("resolved", "pending")


@pytest.mark.parametrize(
    "path",
    [
        "/overview?hours=0",
        "/overview?hours=169",
        "/activity?hours=169",
        "/alerts?limit=201",
        "/alerts?state=gone",
        "/alerts?offset=-1",
        "/alerts?offset=1000000001",
        "/alerts?offset=99999999999999999999",
        "/events?limit=501",
        "/events?offset=1000000001",
        "/events?offset=99999999999999999999",
        "/events?hours=169",
        f"/blocks/preview?level=network&network_key={'A' * 64}",
        f"/blocks/preview?level=network&network_key={'z' * 64}",
        "/blocks/preview?level=network&network_key=abc",
        "/blocks/preview?level=network",
        f"/blocks/preview?level=city&network_key={'a' * 64}",
    ],
)
@pytest.mark.asyncio
async def test_read_parameters_are_bounded(client, path):
    headers, _ = await _operator(client)
    assert (await client.get(f"{BASE}{path}", headers=headers)).status_code == 422


async def _forbidden(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("work ran before admission")


def _forbidden_check(*_args: Any, **_kwargs: Any) -> bool:
    raise AssertionError("work ran before admission")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("admit", "limiter_id", "prefix", "ceiling"),
    [
        (cost_admission.admit_secops_read, "admin.secops.read.user", "read", 120),
        (cost_admission.admit_secops_respond, "admin.secops.respond.user", "respond", 30),
    ],
)
async def test_budget_enforced_is_the_reviewed_one(admit, limiter_id, prefix, ceiling, monkeypatch):
    """The budget the store is asked for, per operator, is the one the review rows state."""
    recorded: list[str] = []
    monkeypatch.setattr(cost_admission, "record", recorded.append)
    first, second = uuid4(), uuid4()
    store = ScriptClient()
    await admit(store, first)
    await admit(store, second)

    assert [call[1:] for call in store.calls] == [
        (1, (f"rl:admin-secops-{prefix}:admin:{operator}", ceiling, 60_000))
        for operator in (first, second)
    ]
    assert recorded == [limiter_id, limiter_id]
    budget = limiter_registry(Settings())[limiter_id]
    assert (budget.ceiling, budget.window_seconds * 1000) == (ceiling, 60_000)


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_read_budget_denies_before_work(client, monkeypatch):
    root, root_id = await _operator(client, AdminRole.super_admin)
    world = await _world(root_id)
    for name in (
        "health",
        "overview",
        "activity",
        "list_alerts",
        "alert_detail",
        "list_events",
        "list_rules",
        "list_sensors",
        "response_view",
    ):
        monkeypatch.setattr(queries, name, _forbidden)
    monkeypatch.setattr(posture, "posture", _forbidden)
    monkeypatch.setattr(entities, "open_entity", _forbidden)
    monkeypatch.setattr(entities, "block_preview", _forbidden)
    monkeypatch.setattr(admin_secops, "_can_hold_alerts", _forbidden_check)

    for path in _read_paths(world):

        async def read(path: str = path) -> Any:
            return await client.get(path, headers=root)

        for store, status, retry in ((ScriptClient(result=0), 429, "60"), (None, 503, "5")):
            reply = await _with_store(store, read)
            assert (reply.status_code, reply.headers["Retry-After"]) == (status, retry), path


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_respond_budget_denies_before_work(client, monkeypatch):
    root, root_id = await _operator(client, AdminRole.super_admin)
    world = await _world(root_id)
    target = uuid4()
    before = await _effects(world)
    receipt = await step_up_receipt(
        client, root["Authorization"].removeprefix("Bearer "), PURPOSE, target
    )
    stepped = {**root, "X-Operator-Step-Up": receipt}

    with monkeypatch.context() as patched:
        patched.setattr(admin_secops, "_consume_step_up", _forbidden)
        for mutation in (
            *MUTATIONS,
            Mutation(
                "acknowledge",
                "POST",
                lambda w: f"{BASE}/alerts/{w.medium}/transition",
                lambda _w, _t: {"action": "acknowledge"},
            ),
            # Agent keys and proposals are hosted routes: the same budgets through
            # secops_transition_gate and secops_respond_gate.
            *(
                (
                    Mutation(
                        "agent-key-mint",
                        "POST",
                        lambda _w: f"{BASE}/agent-keys",
                        lambda _w, _t: {"name": "agent", "scope": "read"},
                    ),
                    Mutation(
                        "agent-key-revoke",
                        "DELETE",
                        lambda w: f"{BASE}/agent-keys/{w.user}",
                        lambda _w, _t: None,
                    ),
                    Mutation(
                        "agent-key-revoke-all",
                        "DELETE",
                        lambda _w: f"{BASE}/agent-keys",
                        lambda _w, _t: None,
                    ),
                    Mutation(
                        "proposal-decide",
                        "POST",
                        lambda w: f"{BASE}/proposals/{w.user}/decision",
                        lambda _w, _t: {"decision": "rejected"},
                    ),
                )
                if hosted()
                else ()
            ),
        ):

            async def respond(mutation: Mutation = mutation) -> Any:
                return await _call(client, mutation, world, stepped, target)

            for store, status, retry in ((ScriptClient(result=0), 429, "60"), (None, 503, "5")):
                reply = await _with_store(store, respond)
                assert (reply.status_code, reply.headers["Retry-After"]) == (status, retry), (
                    mutation.name
                )
    assert await _effects(world) == before

    # The receipt those denials carried is still unspent.
    mutation = next(m for m in MUTATIONS if m.name == "block-create")
    reply = await _call(client, mutation, world, stepped, target)
    assert reply.status_code == 200, reply.text
