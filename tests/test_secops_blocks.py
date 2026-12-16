"""Network blocks, short, MACed, and never able to read as a session ending."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select, update
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from app import db
from app.config import get_settings
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import SecopsBlock
from app.services.ratelimit import ClientIdentity
from app.services.secops import blocks, pseudonym
from app.services.secops.actors import CLI_ACTOR, console_actor
from app.services.secops.blocks import (
    BLOCK_MESSAGE,
    NetworkBlockMiddleware,
    bad_macs,
    block_refusal,
    clear_active,
    create_block,
    is_blocked,
    is_enforced,
    lift_block,
    list_blocks,
    refresh_active,
)
from app.services.secops.constants import BLOCK_DURATIONS, BLOCK_RETRY_AFTER_MAX_S

NOW = datetime(2026, 11, 6, 12, 0, 5, 123456, tzinfo=UTC)
IP = "203.0.113.7"
NEIGHBOUR = "203.0.113.8"
ROTATED = SecretStr("rotated-" * 8)


async def _ok(_request):
    return PlainTextResponse("through")


def _wrapped() -> NetworkBlockMiddleware:
    routes = [Route("/{path:path}", _ok, methods=["GET", "POST"])]
    return NetworkBlockMiddleware(Starlette(routes=routes))


async def call(path: str = "/members", *, ip: str = IP, method: str = "GET") -> httpx.Response:
    transport = httpx.ASGITransport(app=_wrapped(), client=(ip, 4242))
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as http:
        return await http.request(method, path)


def hash_of(ip: str, level: str = "network") -> bytes:
    network, coarse = pseudonym.network_keys(ip)
    value = network if level == "network" else coarse
    assert value is not None
    return value


async def add(session, ip: str = IP, *, level="network", duration="1h", actor=CLI_ACTOR, now=None):
    return await create_block(
        session,
        level=level,
        network_hash=hash_of(ip, level),
        duration=duration,
        actor=actor,
        alert_id=None,
        now=now or datetime.now(UTC),
    )


async def enforce(ip: str = IP, *, level="network", duration="1h") -> SecopsBlock:
    async with db.SessionLocal() as session:
        row = await add(session, ip, level=level, duration=duration)
        await session.commit()
    await refresh_active()
    return row


async def test_refusal_shape(client):
    await enforce()
    response = await call()

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": {"code": "network_blocked", "message": BLOCK_MESSAGE}}
    assert 0 < int(response.headers["retry-after"]) <= BLOCK_RETRY_AFTER_MAX_S
    assert "no-store" in response.headers["cache-control"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"


async def test_a_long_block_caps_the_wait_so_a_lift_reaches_an_open_tab(client):
    """The web session holds a 503's Retry-After as a cooldown, and only the deadline ends it."""
    row = await enforce(duration="7d")

    response = await call("/auth/session/refresh", method="POST")

    assert response.headers["retry-after"] == str(BLOCK_RETRY_AFTER_MAX_S)
    left = is_blocked(hash_of(IP), None, datetime.now(UTC))
    assert left is not None
    assert left > BLOCK_RETRY_AFTER_MAX_S
    assert (row.expires_at - datetime.now(UTC)).total_seconds() <= left


async def test_a_block_near_its_end_names_what_is_left(client, monkeypatch):
    row = await enforce()
    expires_at = row.expires_at

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return expires_at - timedelta(seconds=10)

    monkeypatch.setattr(blocks, "datetime", Later)

    assert (await call()).headers["retry-after"] == "10"


async def test_api_v1_shape(client):
    await enforce()
    response = await call("/api/v1/measurements")

    assert response.status_code == 503
    assert response.json() == {"error": {"code": "network_blocked", "message": BLOCK_MESSAGE}}


def test_block_refusal_names_the_wait():
    response = block_refusal("/members", 17)

    assert response.status_code == 503
    assert response.headers["retry-after"] == "17"
    assert response.headers["cache-control"] == "no-store"


async def test_refresh_is_503_never_401_or_403(client):
    await enforce()
    for path in ("/auth/refresh", "/auth/session/refresh", "/auth/login", "/api/v1/me"):
        response = await call(path, method="POST")
        assert response.status_code == 503, path


@pytest.mark.parametrize(
    "path",
    [
        "/admin/stats",
        "/admin/auth/login",
        "/health",
        "/healthz",
        "/health/ready",
        "/readyz",
        "/webhooks/billing",
        "/webhooks/inbound-mail/postmark",
        "/auth/logout",
    ],
)
async def test_exemptions(client, path):
    await enforce()
    method = "POST" if path.startswith(("/webhooks", "/auth")) else "GET"
    assert (await call(path, method=method)).status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "/administrator",
        "/healthcheck",
        "/health/ready/extra",
        "/webhooksx",
        "/auth/logout/extra",
        "/api/v1/admin/stats",
        "/shared/abc",
    ],
)
async def test_an_exempt_lookalike_is_refused(client, path):
    await enforce()
    assert (await call(path)).status_code == 503


async def test_unverified_identity_is_never_blocked(client, monkeypatch):
    await enforce()
    monkeypatch.setattr(get_settings(), "client_ip_mode", "caddy")
    assert (await call()).status_code == 200

    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    monkeypatch.setattr(
        blocks, "client_identity", lambda _request: ClientIdentity(IP, "direct", False)
    )
    assert (await call()).status_code == 200


async def test_empty_set_skips_all_work(client, monkeypatch):
    def banned(*_args, **_kwargs):
        raise AssertionError("work done with no blocks")

    monkeypatch.setattr(blocks, "client_identity", banned)
    monkeypatch.setattr(pseudonym, "network_keys", banned)
    monkeypatch.setattr(pseudonym, "_keys", banned)

    assert (await call()).status_code == 200


async def test_expiry_is_evaluated_in_memory(client, monkeypatch):
    row = await enforce()
    expires_at = row.expires_at

    async def banned() -> int:
        raise AssertionError("expiry must not need a refresh")

    monkeypatch.setattr(blocks, "refresh_active", banned)
    network = hash_of(IP)
    assert is_blocked(network, None, expires_at - timedelta(seconds=1)) == 1
    assert is_blocked(network, None, expires_at) is None

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return expires_at + timedelta(seconds=1)

    monkeypatch.setattr(blocks, "datetime", Later)
    assert (await call()).status_code == 200


async def test_coarse_block_covers_the_slash_24(client):
    await enforce(level="coarse")

    assert (await call(ip="203.0.113.200")).status_code == 503
    assert (await call(ip="::ffff:203.0.113.200")).status_code == 503
    assert (await call(ip="203.0.114.7")).status_code == 200


async def test_blocking_one_ipv4_leaves_a_neighbour_unblocked(client):
    await enforce(f"::ffff:{IP}")

    assert (await call(ip=IP)).status_code == 503
    assert (await call(ip=f"::ffff:{IP}")).status_code == 503
    assert (await call(ip=NEIGHBOUR)).status_code == 200
    assert (await call(ip=f"::ffff:{NEIGHBOUR}")).status_code == 200


async def test_an_ipv6_block_covers_its_slash_64_only(client):
    await enforce("2001:db8:0:1::5")

    assert (await call(ip="2001:db8:0:1::9")).status_code == 503
    assert (await call(ip="2001:db8:0:2::5")).status_code == 200


async def test_the_longer_of_two_blocks_sets_the_wait(client):
    await enforce(duration="1h")
    await enforce(level="coarse", duration="24h")
    now = datetime.now(UTC)

    left = is_blocked(hash_of(IP), hash_of(IP, "coarse"), now)

    assert left is not None
    assert 3600 < left <= 86400
    assert is_blocked(None, None, now) is None


async def test_a_network_hash_never_matches_as_coarse(client):
    await enforce()

    assert is_blocked(None, hash_of(IP), datetime.now(UTC)) is None


async def test_last_good_set_kept_on_failure(client, monkeypatch):
    await enforce()

    def broken():
        raise OSError("database unreachable")

    monkeypatch.setattr(db, "SessionLocal", broken)
    with pytest.raises(OSError):
        await refresh_active()

    assert (await call()).status_code == 503


async def test_clear_active_empties_the_set(client):
    await enforce()
    clear_active()

    assert (await call()).status_code == 200


async def test_durations_only(db_session):
    with pytest.raises(ValueError):
        await add(db_session, duration="permanent", now=NOW)
    for index, (label, seconds) in enumerate(BLOCK_DURATIONS.items()):
        row = await add(db_session, f"198.51.100.{index}", duration=label, now=NOW)
        assert row.expires_at == NOW + timedelta(seconds=seconds)
    assert set(BLOCK_DURATIONS) == {"1h", "24h", "7d"}


async def test_a_stored_row_verifies_after_read_back(client):
    row = await enforce()

    async with db.SessionLocal() as session:
        stored = await session.get(SecopsBlock, row.id)
        assert stored is not None
        assert stored.created_at.microsecond == row.created_at.microsecond
        assert is_enforced(stored)
        assert await bad_macs(session) == 0
    assert stored.key_id == pseudonym.key_id()


TAMPERS = {
    "id": lambda row: {"id": uuid4()},
    "level": lambda row: {"level": "coarse"},
    "network_hash": lambda row: {"network_hash": hash_of(NEIGHBOUR)},
    "created_at": lambda row: {"created_at": row.created_at - timedelta(seconds=1)},
    "expires_at": lambda row: {"expires_at": row.expires_at + timedelta(days=365)},
}


async def test_every_maced_field_has_a_tamper_case(client):
    row = await enforce()

    assert len(blocks._fields(row)) == len(TAMPERS)


@pytest.mark.parametrize("field", TAMPERS)
async def test_mac_tamper_is_not_enforced(client, field):
    row = await enforce()

    async with db.SessionLocal() as session:
        await session.execute(
            update(SecopsBlock).where(SecopsBlock.id == row.id).values(**TAMPERS[field](row))
        )
        await session.commit()
    async with db.SessionLocal() as session:
        stored = (await session.scalars(select(SecopsBlock))).one()
        assert not is_enforced(stored)
        assert await bad_macs(session) == 1

    assert await refresh_active() == 0
    assert (await call()).status_code == 200
    assert (await call(ip=NEIGHBOUR)).status_code == 200


async def test_rotated_secret_block_is_not_enforced(client, monkeypatch):
    row = await enforce()
    monkeypatch.setattr(get_settings(), "jwt_secret", ROTATED)

    assert not is_enforced(row)
    async with db.SessionLocal() as session:
        assert await bad_macs(session) == 0
        assert [item.id for item in await list_blocks(session, now=datetime.now(UTC))] == [row.id]

    assert await refresh_active() == 0
    assert (await call()).status_code == 200


async def test_lift_propagates_on_refresh(client):
    row = await enforce()
    admin = uuid4()
    now = datetime.now(UTC)

    async with db.SessionLocal() as session:
        lifted = await lift_block(session, row.id, actor=console_actor(admin), now=now)
        await session.commit()
    assert lifted.lifted_at == now
    assert lifted.lifted_by_admin_id == admin
    assert (await call()).status_code == 503

    assert await refresh_active() == 0
    assert (await call()).status_code == 200

    async with db.SessionLocal() as session:
        stored = await session.get(SecopsBlock, row.id)
        assert stored is not None
        assert not is_enforced(stored)
        assert await bad_macs(session) == 0, "a lift must not read as tamper"
        audits = await session.scalars(
            select(AuditLog).where(AuditLog.action == AuditAction.secops_block_lift)
        )
        audit = audits.one()
    assert (audit.actor_type, audit.actor_id) == (ActorType.admin, str(admin))
    assert (audit.resource, audit.reason) == (str(row.id), "lifted")


async def lift(row: SecopsBlock, now: datetime | None = None) -> None:
    async with db.SessionLocal() as session:
        await lift_block(session, row.id, actor=CLI_ACTOR, now=now or datetime.now(UTC))
        await session.commit()


async def edit(row: SecopsBlock, **values) -> None:
    async with db.SessionLocal() as session:
        await session.execute(update(SecopsBlock).where(SecopsBlock.id == row.id).values(**values))
        await session.commit()


async def stored_block(block_id) -> SecopsBlock:
    async with db.SessionLocal() as session:
        stored = await session.get(SecopsBlock, block_id)
    assert stored is not None
    return stored


async def tamper_count() -> int:
    async with db.SessionLocal() as session:
        return await bad_macs(session)


async def test_reviving_a_lifted_block_is_tamper(client):
    """A revived block would refuse a whole network until its original expiry, up to seven days."""
    row = await enforce(duration="7d")
    await lift(row)
    await refresh_active()

    await edit(row, lifted_at=None, lifted_by_admin_id=None)

    assert not is_enforced(await stored_block(row.id))
    assert await tamper_count() == 1
    assert await refresh_active() == 0
    assert (await call()).status_code == 200


async def test_editing_a_lift_time_is_tamper(client):
    row = await enforce()
    lifted_at = datetime.now(UTC)
    await lift(row, lifted_at)

    await edit(row, lifted_at=lifted_at + timedelta(days=1))

    assert await tamper_count() == 1


async def test_a_tampered_block_stays_tamper_after_a_lift(client):
    """A fresh MAC on the lift would launder the edit."""
    row = await enforce()
    await edit(row, mac=b"\0" * 32)

    await lift(row)

    assert (await stored_block(row.id)).mac == b"\0" * 32
    assert await tamper_count() == 1


async def test_a_block_under_an_old_key_is_left_alone_when_lifted(client, monkeypatch):
    """No current MAC can vouch for it, and a rollback of the secret must not read as tamper."""
    row = await enforce()
    old_mac = row.mac
    old_secret = get_settings().jwt_secret

    monkeypatch.setattr(get_settings(), "jwt_secret", ROTATED)
    await lift(row)
    stored = await stored_block(row.id)
    assert (stored.mac, stored.key_id) == (old_mac, row.key_id)
    assert await tamper_count() == 0

    monkeypatch.setattr(get_settings(), "jwt_secret", old_secret)
    assert await tamper_count() == 0


async def test_a_block_ended_by_sql_refuses_nobody_and_reads_clean(client):
    """A row cannot show this, as it cannot show a DELETE: the design puts the secops tables out of
    reach of the MAC, and this is the harmless direction for a forged block."""
    row = await enforce()

    await edit(row, lifted_at=datetime.now(UTC))

    assert await tamper_count() == 0
    assert await refresh_active() == 0
    assert (await call()).status_code == 200


async def test_lift_refuses_an_unknown_or_already_lifted_block(db_session):
    with pytest.raises(HTTPException) as unknown:
        await lift_block(db_session, uuid4(), actor=CLI_ACTOR, now=NOW)
    assert (unknown.value.status_code, unknown.value.detail) == (404, "block_not_found")

    row = await add(db_session, now=NOW)
    await db_session.flush()
    await lift_block(db_session, row.id, actor=CLI_ACTOR, now=NOW)
    await db_session.flush()
    with pytest.raises(HTTPException) as again:
        await lift_block(db_session, row.id, actor=CLI_ACTOR, now=NOW)
    assert again.value.detail == "block_not_found"


@pytest.mark.parametrize(
    ("level", "duration", "reason"),
    [
        ("network", "24h", "network_24h"),
        ("coarse", "7d", "coarse_7d"),
        ("network", "1h", "network_1h"),
    ],
)
async def test_create_is_audited_with_fixed_reason(db_session, level, duration, reason):
    admin = uuid4()
    alert = uuid4()
    row = await create_block(
        db_session,
        level=level,
        network_hash=hash_of(IP, level),
        duration=duration,
        actor=console_actor(admin),
        alert_id=alert,
        now=NOW,
    )
    await db_session.flush()

    audit = (await db_session.scalars(select(AuditLog))).one()
    assert audit.action is AuditAction.secops_block_create
    assert (audit.actor_type, audit.actor_id) == (ActorType.admin, str(admin))
    assert (audit.resource, audit.reason) == (str(row.id), reason)
    assert (row.created_via, row.created_by_admin_id, row.alert_id) == ("console", admin, alert)
    assert row.created_at == NOW


async def test_the_cli_is_recorded_as_the_worker_actor(db_session):
    row = await add(db_session, now=NOW)
    await db_session.flush()

    audit = (await db_session.scalars(select(AuditLog))).one()
    assert (audit.actor_type, audit.actor_id) == (ActorType.worker, "cli")
    assert (row.created_via, row.created_by_admin_id) == ("cli", None)


async def test_ids_are_minted_and_a_live_duplicate_is_refused(db_session):
    first = await add(db_session, now=NOW)
    await db_session.flush()

    with pytest.raises(HTTPException) as refused:
        await add(db_session, now=NOW + timedelta(minutes=1))
    assert (refused.value.status_code, refused.value.detail) == (409, "block_active")

    second = await create_block(
        db_session,
        level="coarse",
        network_hash=hash_of(IP, "network"),
        duration="1h",
        actor=CLI_ACTOR,
        alert_id=None,
        now=NOW,
    )
    assert first.id != second.id


async def test_a_lifted_or_expired_block_can_be_replaced(db_session):
    first = await add(db_session, now=NOW)
    await db_session.flush()
    await lift_block(db_session, first.id, actor=CLI_ACTOR, now=NOW)
    await db_session.flush()

    second = await add(db_session, now=NOW)
    await db_session.flush()
    third = await add(db_session, now=second.expires_at)

    assert len({first.id, second.id, third.id}) == 3


async def test_a_row_no_longer_enforced_does_not_hold_the_key(db_session):
    """A tampered row blocks nothing, so refusing a real block over it would leave a gap."""
    row = await add(db_session, now=NOW)
    await db_session.flush()
    await db_session.execute(
        update(SecopsBlock)
        .where(SecopsBlock.id == row.id)
        .values(mac=b"\0" * 32)
        .execution_options(synchronize_session=False)
    )

    replacement = await add(db_session, now=NOW)

    assert replacement.id != row.id


async def test_list_blocks_is_live_rows_newest_first(db_session):
    lifted = await add(db_session, "198.51.100.1", now=NOW)
    await add(db_session, "198.51.100.2", now=NOW - timedelta(hours=2))  # expired by NOW
    older = await add(db_session, "198.51.100.3", duration="7d", now=NOW)
    newer = await add(db_session, "198.51.100.4", now=NOW + timedelta(minutes=1))
    await db_session.flush()
    await lift_block(db_session, lifted.id, actor=CLI_ACTOR, now=NOW)
    await db_session.flush()

    rows = await list_blocks(db_session, now=NOW + timedelta(minutes=2))
    assert [row.id for row in rows] == [newer.id, older.id]

    assert len(await list_blocks(db_session, now=NOW + timedelta(minutes=2), limit=1)) == 1
