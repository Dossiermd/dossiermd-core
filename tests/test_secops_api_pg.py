"""The console's write paths on real Postgres: row locks, enums and upserts SQLite cannot model."""

import asyncio
import os
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from app import db
from app.config import get_settings
from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import SecopsAlert, SecopsBlock
from app.models.user import User
from app.services import email_budgets
from app.services.email import MailResult
from app.services.secops import blocks, deadman, notify, state
from app.services.secops.actors import console_actor
from app.services.secops.rules import RULE_BY_ID
from tests.operator_cases import with_step_up
from tests.test_secops_api import (
    BASE,
    HIGH_RULE,
    MEDIUM_RULE,
    NETWORK_KEY,
    PURPOSE,
    _alert,
    _block_body,
    _operator,
    _pat,
    _user,
)
from tests.test_secops_notify import Postbox
from tests.test_secops_response_pg import _until_blocked
from tests.test_session_enforcement_http import enforced_mode  # noqa: F401 - pytest fixture

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("secops_pg_clean", "secops_on")]

CRITICAL = RULE_BY_ID["insider.operator_session_reuse"]
HIGH = RULE_BY_ID["ato.second_factor_burst"]
OPERATOR = "ops@example.test"
TWO_YEARS = timedelta(days=730)
ROUNDS = 6


async def _new_alert(rule_id: str, entity_type: str = "instance", entity_key: str = "instance"):
    async with db.SessionLocal() as session:
        row = _alert(session, rule_id, entity_type, entity_key)
        await session.commit()
        return row.id


async def _read_alert(alert_id: UUID) -> SecopsAlert:
    async with db.SessionLocal() as session:
        return await session.get_one(SecopsAlert, alert_id)


async def _audit_rows(action: AuditAction, admin_id: UUID) -> list[AuditLog]:
    """By the operator, who is new in each test: the lane's audit log is additive."""
    async with db.SessionLocal() as session:
        rows = await session.scalars(
            select(AuditLog).where(AuditLog.action == action, AuditLog.actor_id == str(admin_id))
        )
        return list(rows)


async def _audit_rows_for(action: AuditAction, resource: UUID) -> list[AuditLog]:
    async with db.SessionLocal() as session:
        rows = await session.scalars(
            select(AuditLog).where(AuditLog.action == action, AuditLog.resource == str(resource))
        )
        return list(rows)


def _codes(replies: Sequence) -> list[int]:
    return sorted(reply.status_code for reply in replies)


async def test_transition_through_the_route(pg_client):
    headers, admin_id = await _operator(pg_client)
    alert_id = await _new_alert(HIGH_RULE)
    path = f"{BASE}/alerts/{alert_id}/transition"

    acknowledged = await pg_client.post(path, json={"action": "acknowledge"}, headers=headers)
    assert acknowledged.status_code == 200, acknowledged.text
    assert acknowledged.json()["state"] == "acknowledged"

    stepped = await with_step_up(pg_client, headers, PURPOSE, alert_id)
    body = {"action": "resolve", "disposition": "benign"}
    resolved = await pg_client.post(path, json=body, headers=stepped)
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["state"] == "resolved"

    row = await _read_alert(alert_id)
    assert (row.state, row.disposition, row.resolved_by_admin_id) == (
        "resolved",
        "benign",
        admin_id,
    )
    rows = await _audit_rows(AuditAction.secops_alert_transition, admin_id)
    assert [(r.actor_type, r.resource) for r in rows] == [(ActorType.admin, str(alert_id))] * 2


async def test_racing_resolves_land_once(pg_client):
    """Two operators, so neither waits on the other's step-up lock: only the alert's row lock
    decides. Losing that lock does not lose every race, so several rounds."""
    operators = [(await _operator(pg_client))[0] for _ in range(2)]
    body = {"action": "resolve", "disposition": "benign"}
    rounds = []
    for _ in range(ROUNDS):
        alert_id = await _new_alert(HIGH_RULE)
        path = f"{BASE}/alerts/{alert_id}/transition"
        stepped = [await with_step_up(pg_client, each, PURPOSE, alert_id) for each in operators]

        async with asyncio.timeout(30):
            replies = await asyncio.gather(
                *(pg_client.post(path, json=body, headers=each) for each in stepped)
            )

        refused = [reply.json()["detail"] for reply in replies if reply.status_code == 409]
        audited = await _audit_rows_for(AuditAction.secops_alert_transition, alert_id)
        rounds.append((_codes(replies), refused, len(audited)))

    assert rounds == [([200, 409], ["invalid_transition"], 1)] * ROUNDS


async def test_resolve_stays_open_during_a_rollback(pg_client, monkeypatch):
    headers, _ = await _operator(pg_client)
    alert_id = await _new_alert(MEDIUM_RULE)
    path = f"{BASE}/alerts/{alert_id}/transition"
    monkeypatch.setattr(get_settings(), "secops_enabled", False)

    refused = await pg_client.post(path, json={"action": "acknowledge"}, headers=headers)
    assert (refused.status_code, refused.json()["detail"]) == (409, "secops_disabled")

    body = {"action": "resolve", "disposition": "no_action"}
    resolved = await pg_client.post(path, json=body, headers=headers)
    assert resolved.status_code == 200, resolved.text


@pytest.mark.parametrize("mode", ["prepare", "enforce"])
async def test_secure_account_through_the_route(pg_client, request, mode):
    if mode == "enforce":
        request.getfixturevalue("enforced_mode")
    headers, admin_id = await _operator(pg_client)
    async with db.SessionLocal() as session:
        user = await _user(session)
        user_id, old_hash, version = user.id, user.password_hash, user.token_version
        token_id = (await _pat(session, user)).id
        await session.commit()
    alert_id = await _new_alert(HIGH_RULE, "account", str(user_id))
    stepped = await with_step_up(pg_client, headers, PURPOSE, user_id)

    reply = await pg_client.post(
        f"{BASE}/respond/secure-account",
        json={"target": str(user_id), "alert_id": str(alert_id), "user_id": str(user_id)},
        headers=stepped,
    )

    assert reply.status_code == 200, reply.text
    assert reply.json()["tokens_revoked"] == 1
    assert reply.json()["password_invalidated"] is True
    async with db.SessionLocal() as session:
        secured = await session.get_one(User, user_id)
        assert secured.password_hash != old_hash
        assert secured.token_version > version
        assert (await session.get_one(PersonalAccessToken, token_id)).revoked_at is not None
    rows = await _audit_rows(AuditAction.secops_account_secured, admin_id)
    assert [row.resource for row in rows] == [str(user_id)]


async def test_block_create_through_the_route(pg_client):
    headers, admin_id = await _operator(pg_client)
    target = uuid4()
    body = _block_body(None, target)
    stepped = await with_step_up(pg_client, headers, PURPOSE, target)

    created = await pg_client.post(f"{BASE}/blocks", json=body, headers=stepped)

    assert created.status_code == 200, created.text
    assert created.json()["enforced"] is True
    async with db.SessionLocal() as session:
        row = await session.scalar(select(SecopsBlock))
        assert (row.network_hash.hex(), row.created_by_admin_id) == (NETWORK_KEY, admin_id)
        assert row.created_via == "console"

    stepped = await with_step_up(pg_client, headers, PURPOSE, target)
    repeated = await pg_client.post(f"{BASE}/blocks", json=body, headers=stepped)
    assert (repeated.status_code, repeated.json()["detail"]) == (409, "block_active")


async def _block(session, admin_id: UUID) -> SecopsBlock:
    return await blocks.create_block(
        session,
        level="network",
        network_hash=bytes.fromhex(NETWORK_KEY),
        duration="1h",
        actor=console_actor(admin_id),
        alert_id=None,
        now=datetime.now(UTC),
    )


async def test_racing_block_creates_leave_one_row(pg_client):
    """Two live rows for one network would let a lift report success with the block still on."""
    admin_id = uuid4()
    async with db.SessionLocal() as first, db.SessionLocal() as second:
        await _block(first, admin_id)
        racing = asyncio.create_task(_block(second, admin_id))
        # The second create is past its live check, or waiting to make it, before this one lands.
        await asyncio.sleep(0.5)
        await first.commit()
        async with asyncio.timeout(30):
            with pytest.raises(HTTPException) as refused:
                await racing
        await second.commit()

    assert (refused.value.status_code, refused.value.detail) == (409, "block_active")
    async with db.SessionLocal() as session:
        assert len(list(await session.scalars(select(SecopsBlock)))) == 1


async def test_racing_revokes_land_once(pg_client):
    """Two operators: a second revoke would write a second audit row and send a second notice."""
    operators = [(await _operator(pg_client))[0] for _ in range(2)]
    rounds = []
    for _ in range(ROUNDS):
        async with db.SessionLocal() as session:
            token_id = (await _pat(session, await _user(session))).id
            await session.commit()
        body = {"target": str(token_id), "token_id": str(token_id)}
        stepped = [await with_step_up(pg_client, each, PURPOSE, token_id) for each in operators]

        async with asyncio.timeout(30):
            replies = await asyncio.gather(
                *(
                    pg_client.post(f"{BASE}/respond/revoke-token", json=body, headers=each)
                    for each in stepped
                )
            )

        refused = [reply.json()["detail"] for reply in replies if reply.status_code == 409]
        audited = await _audit_rows_for(AuditAction.api_token_revoke, token_id)
        rounds.append((_codes(replies), refused, len(audited)))

    assert rounds == [([200, 409], ["token_already_revoked"], 1)] * ROUNDS


async def test_racing_lifts_land_once(pg_client):
    """The second lift waits on the first's row lock, then finds no live row to lift."""
    async with db.SessionLocal() as session:
        block_id = (await _block(session, uuid4())).id
        await session.commit()

    async def lift(session) -> None:
        await blocks.lift_block(
            session, block_id, actor=console_actor(uuid4()), now=datetime.now(UTC)
        )
        await session.commit()

    async with db.SessionLocal() as first, db.SessionLocal() as second:
        await blocks.lift_block(
            first, block_id, actor=console_actor(uuid4()), now=datetime.now(UTC)
        )
        await first.flush()
        racing = asyncio.create_task(lift(second))
        async with asyncio.timeout(30):
            await _until_blocked(racing)
            await first.commit()
            with pytest.raises(HTTPException) as refused:
                await racing

    assert (refused.value.status_code, refused.value.detail) == (404, "block_not_found")
    assert len(await _audit_rows_for(AuditAction.secops_block_lift, block_id)) == 1


async def _stale_tick(now: datetime, monkeypatch) -> None:
    # A process younger than the stale limit is in its start grace, whatever the stored tick says.
    monkeypatch.setattr(deadman, "PROCESS_STARTED", now - timedelta(hours=2))
    async with db.SessionLocal() as session:
        await state.write_tick(session, {"last_tick_at": (now - timedelta(hours=1)).isoformat()})
        await session.commit()


async def _replica(now: datetime) -> bool:
    async with db.SessionLocal() as session:
        return await deadman.check_tick_age(session, redis=None, now=now)


async def test_replicas_racing_the_first_dead_man_row(pg_client, monkeypatch):
    """Both read no row, both alert, and the loser's insert must not end its loop."""
    now = datetime.now(UTC)
    await _stale_tick(now, monkeypatch)
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [OPERATOR])
    both_past_the_read = asyncio.Barrier(2)
    writes = []
    real_write = state.write_deadman

    async def webhook(_payload) -> bool:
        await both_past_the_read.wait()
        return True

    async def write(session, value):
        writes.append(value)
        await real_write(session, value)

    async def mail(*_args, **_kwargs) -> MailResult:
        return MailResult("sent")

    monkeypatch.setattr(deadman, "post_webhook", webhook)
    monkeypatch.setattr(deadman, "send_email", mail)
    monkeypatch.setattr(state, "write_deadman", write)

    async with asyncio.timeout(30):
        results = await asyncio.gather(_replica(now), _replica(now))

    assert results == [True, True]
    assert len(writes) == 2
    async with db.SessionLocal() as session:
        stored = await state.read_deadman(session)
    assert stored["alerted_for_tick"] == (now - timedelta(hours=1)).isoformat()


async def test_real_redis_replicas_share_one_dead_man_mail(pg_client, mail, monkeypatch):
    now = datetime.now(UTC)
    await _stale_tick(now, monkeypatch)
    recipient = f"{uuid4().hex}@example.test"
    settings = get_settings()
    monkeypatch.setattr(settings, "redis_url", os.environ["DM_TEST_REDIS_URL"])
    monkeypatch.setattr(settings, "secops_alert_emails", [recipient])
    monkeypatch.setattr(email_budgets, "_use_console_store", lambda: False)
    monkeypatch.setattr(deadman, "email_delivery_configured", lambda: True)

    async with asyncio.timeout(30):
        results = await asyncio.gather(_replica(now), _replica(now))

    # Every operator in this additive lane is a recipient too, and each hears once.
    sent = Counter(item["to"] for item in mail.sent)
    assert sent[recipient] == 1
    assert set(sent.values()) == {1}
    assert any(results)


async def test_settle_writes_each_severity_and_leaves_a_rise_pending(pg_client, monkeypatch):
    now = datetime.now(UTC)
    box = Postbox()
    monkeypatch.setattr(notify, "send_email", box.send)
    monkeypatch.setattr(notify, "email_delivery_configured", lambda: True)
    monkeypatch.setattr(notify, "_IDS_PER_WRITE", 1)
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [OPERATOR])
    async with db.SessionLocal() as session:
        await state.write_tick(session, {"first_tick_at": (now - TWO_YEARS).isoformat()})
        steady, also_steady, rising = (
            _alert(session, CRITICAL.id, "account", str(uuid4()), notify_state="pending"),
            _alert(session, CRITICAL.id, "account", str(uuid4()), notify_state="pending"),
            _alert(session, HIGH.id, "account", str(uuid4()), notify_state="pending"),
        )
        await session.commit()

    async def rise() -> None:
        async with db.SessionLocal() as session:
            await session.execute(
                update(SecopsAlert).where(SecopsAlert.id == rising.id).values(severity="critical")
            )
            await session.commit()

    box.during = rise

    result = await notify.run_notify(now=now)

    assert result.alerts == 3
    for alert_id in (steady.id, also_steady.id):
        row = await _read_alert(alert_id)
        assert (row.notify_state, row.notified_severity) == ("sent", "critical")
        assert row.notified_at is not None
    raised = await _read_alert(rising.id)
    assert (raised.notify_state, raised.notified_at) == ("pending", None)
