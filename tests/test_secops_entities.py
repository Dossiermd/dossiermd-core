"""Entity panels: purpose-bound access, no free text, and every view on the audit record."""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.device import UserDevice
from app.models.family import Family
from app.models.passkey import WebauthnCredential
from app.models.secops import SecopsAlert, SecopsBlock, SecopsEvent
from app.models.user import User
from app.services.secops import SignalKind, collector, entities, pseudonym
from app.services.secops.flusher import flush_now
from app.services.secops.mutes import as_utc
from app.services.secops.rules import RULE_BY_ID

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
ADMIN = uuid4()
EMAIL = "panel@example.com"
# No basic-tier rule names a token, so a token alert here is a stand-in an extension could raise.
PAT_RULE = "tests.token_alert"
ACCOUNT_RULE = "ato.second_factor_burst"
NETWORK_RULE = next(r.id for r in RULE_BY_ID.values() if r.entity_type == "network")


class Sketches:
    """PFCOUNT over several keys counts their union, as Redis does."""

    def __init__(self, members: dict[str, set[str]] | None = None) -> None:
        self.members = members or {}

    async def pfcount(self, *keys: str) -> int:
        return len(set().union(*(self.members.get(key, set()) for key in keys)))


class BrokenSketches:
    async def pfcount(self, *keys: str) -> int:
        raise ConnectionError(keys)


def _sketch(level: str, key: str, count: int, *, days_ago: int = 0) -> dict[str, set[str]]:
    day = (NOW - timedelta(days=days_ago)).date()
    return {f"secops:hll:{level}:{key}:{day:%Y%m%d}": {f"user-{i}" for i in range(count)}}


async def _user(session, *, email: str = EMAIL, **fields) -> User:
    user = User(email=email, display_name="Private Name", password_hash="unused", **fields)
    session.add(user)
    await session.flush()
    return user


async def _pat(session, user: User, *, family_id: UUID | None = None) -> PersonalAccessToken:
    if family_id is None:
        family = Family(name="Private Family")
        session.add(family)
        await session.flush()
        family_id = family.id
    row = PersonalAccessToken(
        user_id=user.id,
        family_id=family_id,
        name="Private token name",
        token_hash=secrets.token_hex(32),
        last_four="a1b2",
        scopes=["measurements:read", "documents:read"],
        read_only=True,
    )
    session.add(row)
    await session.flush()
    return row


def _alert(session, rule_id: str, entity_type: str, entity_key: str, *, state: str = "open"):
    rule = RULE_BY_ID.get(rule_id)
    row = SecopsAlert(
        id=uuid4(),
        rule_id=rule_id,
        category=rule.category if rule else "exfil",
        severity=rule.severity if rule else "high",
        mode=rule.mode if rule else "live",
        state=state,
        entity_type=entity_type,
        entity_key=entity_key,
        first_seen_at=NOW,
        last_seen_at=NOW,
        evidence={"observed": 1, "threshold": 1, "window_seconds": 60},
        key_id=pseudonym.key_id(),
    )
    session.add(row)
    return row


def _event(session, kind: SignalKind | str, at: datetime = NOW, **fields) -> SecopsEvent:
    row = SecopsEvent(
        bucket=at.replace(second=0, microsecond=0),
        dedupe_key=secrets.token_bytes(32),
        kind=getattr(kind, "value", kind),
        category="account",
        attrs=fields.pop("attrs", {}),
        count=fields.pop("count", 1),
        first_seen_at=at.replace(microsecond=0),
        last_seen_at=at,
        key_id=pseudonym.key_id(),
        **fields,
    )
    session.add(row)
    return row


async def _audit(session, action: AuditAction) -> list[AuditLog]:
    await session.flush()
    return list(await session.scalars(select(AuditLog).where(AuditLog.action == action)))


async def _open(session, row: SecopsAlert, *, reveal_email: bool = False, redis=None):
    await session.flush()
    return await entities.open_entity(
        session,
        entity_type=row.entity_type,
        entity_key=row.entity_key,
        alert_id=row.id,
        reveal_email=reveal_email,
        admin_id=ADMIN,
        redis=redis,
        now=NOW,
    )


async def _lookup(session, kind: str, value: str, *, reason: str = "user_report", redis=None):
    await session.flush()
    return await entities.lookup(
        session, kind=kind, value=value, reason=reason, admin_id=ADMIN, redis=redis, now=NOW
    )


def _text(model) -> str:
    return json.dumps(model.model_dump(mode="json"))


async def test_account_panel_has_no_free_text(db_session):
    user = await _user(db_session, totp_enabled=True)
    await _pat(db_session, user)
    db_session.add(
        UserDevice(
            user_id=user.id,
            client_device_id="private-install-id",
            label="Private device label",
            platform="android",
            last_seen_at=NOW,
            last_ip="203.0.113.9",
            os_name="PrivateOS",
        )
    )
    db_session.add(
        WebauthnCredential(
            user_id=user.id,
            credential_id="private-credential",
            public_key=b"key",
            name="Private passkey name",
        )
    )
    await db_session.flush()

    panel = await entities.account_panel(db_session, user.id, reveal_email=False, now=NOW)

    assert panel.is_active is True and panel.totp_enabled is True and panel.email is None
    [token] = panel.tokens
    assert (token.last_four, token.scope_count, token.read_only) == ("a1b2", 2, True)
    assert token.created_at.tzinfo is not None
    assert [device.platform for device in panel.devices] == ["android"]
    assert panel.devices[0].last_seen_at.tzinfo is not None
    assert len(panel.passkeys) == 1
    dumped = _text(panel)
    for secret in (
        "Private",
        "private",
        "203.0.113.9",
        EMAIL,
        "PrivateOS",
    ):
        assert secret not in dumped


async def test_account_panel_lists_recent_credential_changes_only(db_session):
    user = await _user(db_session)
    other = await _user(db_session, email="other@example.com")
    for action, actor_id, resource, age in (
        (AuditAction.password_change, str(user.id), None, 1),
        (AuditAction.secops_account_secured, str(ADMIN), str(user.id), 2),
        (AuditAction.key_rewrap_recovery, str(user.id), None, 3),
        (AuditAction.key_rewrap_recovery, "recovery", None, 1),
        (AuditAction.password_change, str(other.id), None, 1),
        (AuditAction.passkey_create, str(user.id), None, 45),
        (AuditAction.device_revoke, str(user.id), None, 1),
    ):
        db_session.add(
            AuditLog(
                actor_type=ActorType.user,
                actor_id=actor_id,
                action=action,
                resource=resource,
                created_at=NOW - timedelta(days=age),
            )
        )
    await db_session.flush()
    panel = await entities.account_panel(db_session, user.id, reveal_email=False, now=NOW)
    assert [change.action for change in panel.credential_changes] == [
        "password_change",
        "secops_account_secured",
        "key_rewrap_recovery",
    ]
    assert panel.credential_changes[0].at.tzinfo is not None


async def test_account_panel_for_a_gone_account_is_not_found(db_session):
    with pytest.raises(HTTPException) as refused:
        await entities.account_panel(db_session, uuid4(), reveal_email=False, now=NOW)
    assert (refused.value.status_code, refused.value.detail) == (404, "account_not_found")


async def test_email_only_on_reveal_and_audited(db_session):
    user = await _user(db_session)
    alert = _alert(db_session, ACCOUNT_RULE, "account", str(user.id))

    hidden = await _open(db_session, alert)
    assert hidden.account is not None and hidden.account.email is None
    assert EMAIL not in _text(hidden)
    assert await _audit(db_session, AuditAction.secops_email_reveal) == []

    shown = await _open(db_session, alert, reveal_email=True)
    assert shown.account.email == EMAIL
    [reveal] = await _audit(db_session, AuditAction.secops_email_reveal)
    assert (reveal.actor_type, reveal.actor_id) == (ActorType.admin, str(ADMIN))
    assert (reveal.resource, reveal.reason) == (str(alert.id), "alert")


async def test_reveal_with_no_account_records_no_reveal(db_session):
    key = secrets.token_bytes(32).hex()
    alert = _alert(db_session, NETWORK_RULE, "network", key)
    out = await _open(db_session, alert, reveal_email=True)
    assert out.account is None
    assert await _audit(db_session, AuditAction.secops_email_reveal) == []


async def test_every_view_writes_entity_view(db_session):
    user = await _user(db_session)
    alert = _alert(db_session, ACCOUNT_RULE, "account", str(user.id))

    await _open(db_session, alert)
    await _lookup(db_session, "email", EMAIL, reason="incident")
    await _lookup(db_session, "ip", "203.0.113.9", reason="legal_request")

    rows = await _audit(db_session, AuditAction.secops_entity_view)
    assert sorted((row.reason, row.resource) for row in rows if row.resource) == [
        ("alert", str(alert.id)),
        ("lookup_incident", str(user.id)),
    ]
    assert [row.reason for row in rows if row.resource is None] == ["lookup_legal_request"]
    assert {(row.actor_type, row.actor_id) for row in rows} == {(ActorType.admin, str(ADMIN))}


async def test_unreachable_without_an_open_alert_naming_it(db_session):
    user = await _user(db_session)
    other = await _user(db_session, email="other@example.com")
    resolved = _alert(db_session, ACCOUNT_RULE, "account", str(user.id), state="resolved")
    suppressed = _alert(db_session, PAT_RULE, "account", str(user.id), state="suppressed")
    live = _alert(db_session, ACCOUNT_RULE, "account", str(other.id))
    acknowledged = _alert(db_session, NETWORK_RULE, "account", str(other.id), state="acknowledged")
    await db_session.flush()

    for alert_id, key in (
        (resolved.id, str(user.id)),
        (suppressed.id, str(user.id)),
        (live.id, str(user.id)),
        (uuid4(), str(user.id)),
    ):
        with pytest.raises(HTTPException) as refused:
            await entities.open_entity(
                db_session,
                entity_type="account",
                entity_key=key,
                alert_id=alert_id,
                reveal_email=False,
                admin_id=ADMIN,
                redis=None,
                now=NOW,
            )
        assert (refused.value.status_code, refused.value.detail) == (404, "entity_not_reachable")
    assert await _audit(db_session, AuditAction.secops_entity_view) == []

    with pytest.raises(HTTPException):
        await entities.open_entity(
            db_session,
            entity_type="token",
            entity_key=str(other.id),
            alert_id=live.id,
            reveal_email=False,
            admin_id=ADMIN,
            redis=None,
            now=NOW,
        )
    assert await entities.reachable_by_alert(db_session, live.id, "account", str(other.id)) == live
    assert (
        await entities.reachable_by_alert(db_session, acknowledged.id, "account", str(other.id))
        == acknowledged
    )


async def test_lookup_hashes_server_side_and_needs_a_closed_reason(db_session):
    user = await _user(db_session)
    alert = _alert(db_session, ACCOUNT_RULE, "account", str(user.id))

    found = await _lookup(db_session, "email", "  Panel@Example.COM ")

    assert (found.entity_type, found.entity_key) == ("account", str(user.id))
    assert found.account is not None and found.account.user_id == user.id
    assert found.account.email is None
    assert [row.id for row in found.open_alerts] == [alert.id]
    [row] = await _audit(db_session, AuditAction.secops_entity_view)
    assert (row.reason, row.resource) == ("lookup_user_report", str(user.id))
    assert EMAIL not in " ".join(str(value) for value in (row.reason, row.resource, row.actor_id))

    for kind, value, reason in (
        ("email", EMAIL, "curiosity"),
        ("email", "not-an-address", "incident"),
        ("ip", "not-an-address", "incident"),
        ("ip", "203.0.113.0/24", "incident"),
        ("name", EMAIL, "incident"),
    ):
        with pytest.raises(HTTPException) as refused:
            await _lookup(db_session, kind, value, reason=reason)
        assert (refused.value.status_code, refused.value.detail) == (422, "invalid_lookup")
    assert len(await _audit(db_session, AuditAction.secops_entity_view)) == 1


async def test_lookup_by_ip_returns_network_and_stores_no_address(db_session):
    network, _coarse = pseudonym.network_keys("203.0.113.9")
    assert network is not None
    _event(db_session, SignalKind.LOGIN_FAILED, network_hash=network, user_id=uuid4())

    out = await _lookup(db_session, "ip", "203.0.113.9")

    assert (out.entity_type, out.entity_key) == ("network", network.hex())
    assert out.label == pseudonym.network_label(network)
    assert out.network is not None and out.network.failures == 1
    assert out.account is None
    [row] = await _audit(db_session, AuditAction.secops_entity_view)
    assert row.resource is None
    assert "203.0.113" not in f"{row.reason} {row.resource} {row.evidence_ids}"


async def test_lookup_of_no_account_returns_subject(db_session):
    out = await _lookup(db_session, "email", "nobody@example.com")
    assert out.entity_type == "subject"
    assert out.entity_key == pseudonym.subject_hash("nobody@example.com").hex()
    assert out.label.startswith("Subject ")
    assert (out.account, out.network, out.token_id) == (None, None, None)
    assert "nobody" not in _text(out)
    [row] = await _audit(db_session, AuditAction.secops_entity_view)
    assert row.resource is None


async def test_tombstoned_entity_is_not_reachable(db_session):
    user_id = str(uuid4())
    tombstone = pseudonym.tombstone(user_id)
    for key in (tombstone, "cleared"):
        alert = _alert(db_session, ACCOUNT_RULE, "account", key)
        await db_session.flush()
        with pytest.raises(HTTPException) as refused:
            await _open(db_session, alert)
        assert (refused.value.status_code, refused.value.detail) == (404, "entity_not_reachable")
        alert.state = "resolved"
        await db_session.flush()


async def test_network_panel_counts_without_listing_accounts(db_session):
    network, coarse = pseudonym.network_keys("203.0.113.9")
    first, second = uuid4(), uuid4()
    earliest = NOW - timedelta(hours=3)
    _event(db_session, SignalKind.LOGIN_SUCCESS, network_hash=network, user_id=first, count=3)
    _event(
        db_session, SignalKind.LOGIN_FAILED, earliest, network_hash=network, user_id=first, count=4
    )
    _event(db_session, SignalKind.PASSKEY_FAILED, network_hash=network, coarse_hash=coarse, count=2)
    _event(db_session, SignalKind.TWOFA_FAILED, network_hash=network, user_id=second, count=1)
    _event(db_session, SignalKind.LOGIN_FAILED, network_hash=secrets.token_bytes(32), count=50)
    # A key belongs to its level, so a coarse row under the same bytes is another network.
    _event(db_session, SignalKind.LOGIN_FAILED, coarse_hash=network, count=50)
    block = SecopsBlock(
        id=uuid4(),
        level="network",
        network_hash=network,
        created_via="console",
        created_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        mac=b"x" * 32,
        key_id=pseudonym.key_id(),
    )
    other_level = SecopsBlock(
        id=uuid4(),
        level="coarse",
        network_hash=network,
        created_via="console",
        created_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        mac=b"x" * 32,
        key_id=pseudonym.key_id(),
    )
    db_session.add_all([block, other_level])
    await db_session.flush()
    redis = Sketches(_sketch("network", network.hex(), 7))

    panel = await entities.network_panel(db_session, "network", network.hex(), redis=redis, now=NOW)

    assert panel.accounts_seen_lower_bound == 7
    assert (panel.successes, panel.failures) == (3, 7)
    assert panel.failure_ratio == pytest.approx(0.7)
    assert panel.first_seen_at == earliest.replace(microsecond=0)
    assert panel.first_seen_at.tzinfo is not None
    assert [row.id for row in panel.blocks] == [block.id]
    assert panel.blocks[0].enforced is False  # an unverifiable MAC refuses nobody
    dumped = _text(panel)
    assert str(first) not in dumped and str(second) not in dumped


async def test_accounts_seen_unions_the_last_eight_day_keys(db_session):
    key = secrets.token_bytes(32).hex()
    members: dict[str, set[str]] = {}
    for days_ago in range(9):
        for day_key, users in _sketch("coarse", key, 1, days_ago=days_ago).items():
            members[day_key] = {f"{user}-{days_ago}" for user in users} | {"every-day"}

    panel = await entities.network_panel(
        db_session, "coarse", key, redis=Sketches(members), now=NOW
    )

    assert panel.accounts_seen_lower_bound == 9, "8 days of one user each, and one seen daily"


async def test_network_panel_with_nothing_known(db_session):
    key = secrets.token_bytes(32).hex()
    panel = await entities.network_panel(db_session, "coarse", key, redis=None, now=NOW)
    assert panel.accounts_seen_lower_bound is None
    assert (panel.successes, panel.failures, panel.failure_ratio) == (0, 0, None)
    assert panel.first_seen_at is None and panel.blocks == []
    broken = await entities.network_panel(
        db_session, "coarse", key, redis=BrokenSketches(), now=NOW
    )
    assert broken.accounts_seen_lower_bound is None


@pytest.mark.parametrize("kind", [SignalKind.PAT_DENIED, SignalKind.PAT_LIMITED])
async def test_token_alert_resolves_to_its_account_and_token(db_session, secops_on, kind):
    user = await _user(db_session)
    token = await _pat(db_session, user)
    await db_session.commit()
    key = pseudonym.token_hash(str(token.id))
    collector.emit(kind, token_ref=str(token.id), user_id=user.id)
    session_factory = _factory(db_session)
    await flush_now(session_factory=session_factory)
    alert = _alert(db_session, PAT_RULE, "token", key.hex())

    out = await _open(db_session, alert, reveal_email=True)

    assert out.token_id == token.id
    assert out.account is not None and out.account.user_id == user.id
    assert out.account.email == EMAIL
    assert [row.id for row in out.account.tokens] == [token.id]
    assert [row.id for row in out.open_alerts] == [alert.id]
    assert (await entities.resolve_token(db_session, key.hex())).id == token.id


def _factory(session):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    return async_sessionmaker(session.bind, expire_on_commit=False)


async def test_revoked_token_still_resolves(db_session):
    user = await _user(db_session)
    token = await _pat(db_session, user)
    token.revoked_at = NOW
    key = pseudonym.token_hash(str(token.id))
    _event(db_session, SignalKind.PAT_DENIED, token_hash=key, user_id=user.id)
    await db_session.flush()
    assert (await entities.resolve_token(db_session, key.hex())).id == token.id


async def test_a_device_hash_on_a_network_change_resolves_to_no_token(db_session):
    user = await _user(db_session)
    await _pat(db_session, user)
    device_key = pseudonym.token_hash(str(uuid4()))
    _event(db_session, SignalKind.SESSION_NETWORK_CHANGE, token_hash=device_key, user_id=user.id)
    await db_session.flush()
    assert await entities.resolve_token(db_session, device_key.hex()) is None


async def test_unresolved_token_hash_has_no_panel(db_session, monkeypatch):
    invalid = pseudonym.token_hash("dmk_notarealtok")
    _event(db_session, SignalKind.PAT_INVALID, token_hash=invalid)
    erased = pseudonym.token_hash(str(uuid4()))
    _event(db_session, SignalKind.PAT_DENIED, token_hash=erased, user_id=uuid4())
    user = await _user(db_session)
    token = await _pat(db_session, user)
    rotated = pseudonym.token_hash(str(token.id))
    _event(db_session, SignalKind.PAT_DENIED, token_hash=rotated, user_id=user.id)

    for key in (invalid, erased):
        out = await _open(db_session, _alert(db_session, PAT_RULE, "token", key.hex()))
        assert out.label == f"Token {key.hex()[:8]}"
        assert (out.account, out.network, out.token_id) == (None, None, None)

    alert = _alert(db_session, PAT_RULE, "token", rotated.hex())
    await db_session.flush()
    monkeypatch.setattr(pseudonym, "token_hash", lambda ref: b"\0" * 32)
    out = await _open(db_session, alert)
    assert (out.account, out.network, out.token_id) == (None, None, None)


async def test_signin_rows_carry_a_network_key(db_session):
    user = await _user(db_session)
    home, _ = pseudonym.network_keys("203.0.113.9")
    away, _ = pseudonym.network_keys("198.51.100.7")
    _event(
        db_session,
        SignalKind.LOGIN_SUCCESS,
        NOW - timedelta(days=2),
        network_hash=home,
        user_id=user.id,
    )
    _event(
        db_session,
        SignalKind.LOGIN_SUCCESS,
        NOW - timedelta(days=1),
        network_hash=home,
        user_id=user.id,
    )
    _event(
        db_session,
        SignalKind.LOGIN_SUCCESS,
        network_hash=away,
        user_id=user.id,
        attrs={"new_device": 1},
    )
    await db_session.flush()

    panel = await entities.account_panel(db_session, user.id, reveal_email=False, now=NOW)

    assert [(row.network_key, row.first_seen, row.new_device) for row in panel.signins] == [
        (away.hex(), True, True),
        (home.hex(), False, False),
        (home.hex(), True, False),
    ]
    assert panel.signins[0].network_label == pseudonym.network_label(away)
    assert panel.signins[0].at.tzinfo is not None


async def test_a_signin_under_a_rotated_key_offers_no_network_key(db_session):
    user = await _user(db_session)
    stale = _event(
        db_session,
        SignalKind.LOGIN_SUCCESS,
        network_hash=secrets.token_bytes(32),
        user_id=user.id,
    )
    stale.key_id = "0" * 16
    no_network = _event(
        db_session, SignalKind.LOGIN_SUCCESS, NOW - timedelta(hours=1), user_id=user.id
    )
    await db_session.flush()
    assert no_network.network_hash is None

    panel = await entities.account_panel(db_session, user.id, reveal_email=False, now=NOW)

    assert [row.network_key for row in panel.signins] == [None, None]
    assert [row.network_label is None for row in panel.signins] == [False, True]
    assert [row.first_seen for row in panel.signins] == [False, False]


async def test_block_preview_lower_bound_and_coverage(db_session):
    network, _ = pseudonym.network_keys("203.0.113.9")
    key = network.hex()
    redis = Sketches(_sketch("network", key, 4))
    _event(db_session, SignalKind.LOGIN_SUCCESS, NOW - timedelta(days=2), network_hash=network)
    await db_session.flush()

    short = await entities.block_preview(db_session, "network", key, redis=redis, now=NOW)

    assert short.accounts_seen_lower_bound == 4
    assert (short.coverage_days, short.coverage_complete) == (2, False)
    assert short.confirmation_phrase == "block with no data"
    assert short.label == pseudonym.network_label(network)

    _event(db_session, SignalKind.PAT_USED, NOW - timedelta(days=9))
    await db_session.flush()
    full = await entities.block_preview(db_session, "network", key, redis=redis, now=NOW)
    assert (full.coverage_days, full.coverage_complete) == (9, True)
    assert full.confirmation_phrase is None

    blind = await entities.block_preview(db_session, "network", key, redis=None, now=NOW)
    assert blind.accounts_seen_lower_bound is None
    assert blind.coverage_complete is False
    assert blind.confirmation_phrase == "block with no data"


async def test_block_preview_warns_on_a_key_no_event_carried(db_session):
    network, coarse = pseudonym.network_keys("203.0.113.9")
    _event(db_session, SignalKind.PAT_USED, NOW - timedelta(days=30), network_hash=network)
    await db_session.flush()
    # The right bytes at the wrong level: a block on it would refuse nobody.
    preview = await entities.block_preview(
        db_session, "coarse", network.hex(), redis=Sketches(), now=NOW
    )
    assert (preview.coverage_days, preview.coverage_complete) == (0, False)
    assert preview.confirmation_phrase == "block with no data"
    assert coarse != network


async def test_a_brand_new_attacker_network_needs_no_phrase_on_a_mature_install(db_session):
    network, _ = pseudonym.network_keys("203.0.113.9")
    _event(db_session, SignalKind.PAT_USED, NOW - timedelta(days=30))
    _event(db_session, SignalKind.LOGIN_FAILED, NOW - timedelta(minutes=5), network_hash=network)
    await db_session.flush()
    preview = await entities.block_preview(
        db_session, "network", network.hex(), redis=Sketches(), now=NOW
    )
    assert preview.coverage_complete is True and preview.confirmation_phrase is None
    assert preview.accounts_seen_lower_bound == 0


async def test_block_preview_restarts_coverage_with_the_secret(db_session):
    network, _ = pseudonym.network_keys("203.0.113.9")
    # A pre-rotation alert still offers this key, and a block on it would refuse nobody.
    old = _event(
        db_session, SignalKind.LOGIN_SUCCESS, NOW - timedelta(days=30), network_hash=network
    )
    old.key_id = "0" * 16
    await db_session.flush()

    rotated = await entities.block_preview(
        db_session, "network", network.hex(), redis=Sketches(), now=NOW
    )
    assert (rotated.coverage_days, rotated.coverage_complete) == (0, False)
    assert rotated.confirmation_phrase == "block with no data"

    _event(db_session, SignalKind.LOGIN_FAILED, NOW - timedelta(days=2), network_hash=network)
    await db_session.flush()
    resumed = await entities.block_preview(
        db_session, "network", network.hex(), redis=Sketches(), now=NOW
    )
    assert (resumed.coverage_days, resumed.coverage_complete) == (2, False)


@pytest.mark.parametrize("kind", [SignalKind.LOGIN_SUCCESS, SignalKind.SESSION_NETWORK_CHANGE])
async def test_block_preview_never_reads_a_lost_sketch_as_nobody(db_session, kind):
    network, _ = pseudonym.network_keys("203.0.113.9")
    key = network.hex()
    _event(db_session, SignalKind.PAT_USED, NOW - timedelta(days=30))
    _event(db_session, kind, NOW - timedelta(days=30), network_hash=network, user_id=uuid4())
    await db_session.flush()

    lost = await entities.block_preview(db_session, "network", key, redis=Sketches(), now=NOW)
    assert lost.accounts_seen_lower_bound is None
    assert lost.coverage_complete is False
    assert lost.confirmation_phrase == "block with no data"

    kept = await entities.block_preview(
        db_session, "network", key, redis=Sketches(_sketch("network", key, 3)), now=NOW
    )
    assert kept.accounts_seen_lower_bound == 3
    assert kept.coverage_complete is True and kept.confirmation_phrase is None


async def test_panels_never_decrypt(db_session, monkeypatch):
    import app.security.boundary as cipher_boundary

    def refuse(*_args, **_kwargs):
        raise AssertionError("a panel opened a family cipher")

    monkeypatch.setattr(cipher_boundary, "open_family_cipher", refuse)
    user = await _user(db_session)
    token = await _pat(db_session, user)
    key = pseudonym.token_hash(str(token.id))
    _event(db_session, SignalKind.PAT_DENIED, token_hash=key, user_id=user.id)
    network, _ = pseudonym.network_keys("203.0.113.9")

    await _open(db_session, _alert(db_session, ACCOUNT_RULE, "account", str(user.id)))
    await _open(db_session, _alert(db_session, PAT_RULE, "token", key.hex()))
    await _open(db_session, _alert(db_session, NETWORK_RULE, "network", network.hex()))
    await _lookup(db_session, "email", EMAIL)
    await entities.block_preview(db_session, "network", network.hex(), redis=None, now=NOW)


async def test_open_alerts_list_only_open_rows_naming_the_entity(db_session):
    user = await _user(db_session)
    alert = _alert(db_session, ACCOUNT_RULE, "account", str(user.id))
    _alert(db_session, ACCOUNT_RULE, "account", str(user.id), state="resolved")
    _alert(db_session, ACCOUNT_RULE, "account", str(uuid4()))
    out = await _open(db_session, alert)
    assert [row.id for row in out.open_alerts] == [alert.id]
    assert out.open_alerts[0].first_seen_at == as_utc(NOW)
