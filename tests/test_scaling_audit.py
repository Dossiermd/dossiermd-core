"""Scaling of the audit log: retention classes + per-request key_unwrap aggregation.

Two mechanisms bound the dominant read-path volume without losing forensic rows:

1. Every row carries a Tier-0 ``retention_class`` (routine / standard / security) derived
   from its action, so the prune can hit the routine read-path on a tighter window while
   keeping security/standard on the operator's longer, opt-in window.
2. A live request folds all its ``key_unwrap`` audit rows (one per boundary open) into a
   single aggregated row per ``(family, actor)`` — worker/CLI paths (no active request)
   keep writing one row per open.
"""

from __future__ import annotations

import datetime
import re

import pytest
from sqlalchemy import func, select

from app.audit.log import activate_key_unwrap_aggregation, record_audit
from app.models.audit import (
    RETENTION_ROUTINE,
    RETENTION_SECURITY,
    RETENTION_STANDARD,
    ActorType,
    AuditAction,
    AuditLog,
    retention_class_for,
)
from app.models.family import Family
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.audit_retention import AUDIT_RETENTION_KEY, prune_audit_log
from app.services.instance_settings import set_setting
from tests.account_acceptance import valid_acceptance
from tests.device_transport import provision_family_key

pytestmark = pytest.mark.asyncio
NOW = datetime.datetime(2026, 10, 18, 12, tzinfo=datetime.UTC)
MAINTENANCE = (AuditAction.audit_prune_request, AuditAction.audit_prune_result)


async def _provisioned_family(session) -> Family:
    fam = Family(name="Unit", is_personal=True)
    session.add(fam)
    await session.flush()
    await provision_family_key(session, fam.id)
    await session.flush()
    return fam


async def _key_unwrap_rows(session, family_id):
    return list(
        (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.key_unwrap, AuditLog.family_id == family_id
                )
            )
        ).scalars()
    )


# --- (a) retention_class is derived correctly per action --------------------------------


def test_retention_class_for_maps_actions() -> None:
    assert retention_class_for(AuditAction.login) == RETENTION_SECURITY
    assert retention_class_for(AuditAction.key_rewrap_recovery) == RETENTION_SECURITY
    assert retention_class_for(AuditAction.share_link_access) == RETENTION_SECURITY
    # Read path — the aggressive-prune class.
    assert retention_class_for(AuditAction.record_read) == RETENTION_ROUTINE
    assert retention_class_for(AuditAction.measurement_read) == RETENTION_ROUTINE
    assert retention_class_for(AuditAction.key_unwrap) == RETENTION_ROUTINE  # NOT security
    # Everything else.
    assert retention_class_for(AuditAction.record_create) == RETENTION_STANDARD
    assert retention_class_for(AuditAction.rag_query) == RETENTION_STANDARD


async def test_retention_class_stamped_on_insert(db_session) -> None:
    """The class is set by the column default from the action, even for rows built directly
    (not through record_audit)."""
    rows = {
        AuditAction.login: RETENTION_SECURITY,
        AuditAction.record_read: RETENTION_ROUTINE,
        AuditAction.key_unwrap: RETENTION_ROUTINE,
        AuditAction.member_create: RETENTION_STANDARD,
    }
    made = {}
    for action in rows:
        row = AuditLog(actor_type=ActorType.user, actor_id="u", action=action)
        db_session.add(row)
        made[action] = row
    await db_session.flush()
    for action, expected in rows.items():
        assert made[action].retention_class == expected


# --- (b) split retention windows: routine pruned aggressively, security survives --------


async def _add(session, action: AuditAction, age_days: int) -> None:
    row = AuditLog(actor_type=ActorType.user, actor_id="u", action=action)
    session.add(row)
    await session.flush()
    row.created_at = NOW - datetime.timedelta(days=age_days)
    await session.flush()


async def test_routine_window_is_tighter_than_standard(db_session, monkeypatch) -> None:
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "deployment_kind", "self_hosted")
    # days=400 keeps standard/security for >1y; routine_days=30 prunes reads after a month.
    await _add(db_session, AuditAction.record_read, age_days=60)  # routine, older than 30 -> gone
    await _add(db_session, AuditAction.key_unwrap, age_days=60)  # routine -> gone
    await _add(db_session, AuditAction.record_read, age_days=10)  # routine, recent -> kept
    await _add(db_session, AuditAction.record_create, age_days=60)  # standard, < 400 -> kept
    await _add(db_session, AuditAction.login, age_days=60)  # security -> kept
    await set_setting(
        db_session,
        AUDIT_RETENTION_KEY,
        {"days": 400, "routine_days": 30, "exempt_security": True},
    )

    await db_session.commit()
    deleted = await prune_audit_log(db_session, now=NOW)
    assert deleted == 2  # the two old routine rows only
    remaining = {
        r.action
        for r in (
            await db_session.execute(select(AuditLog).where(AuditLog.action.not_in(MAINTENANCE)))
        ).scalars()
    }
    assert AuditAction.record_read in remaining  # the recent routine row
    assert AuditAction.record_create in remaining  # standard kept by the long window
    assert AuditAction.login in remaining  # security kept
    assert AuditAction.key_unwrap not in remaining  # routine key_unwrap pruned


async def test_env_default_retention_applies_when_instance_setting_unset(
    db_session, monkeypatch
) -> None:
    """The config-default flip: with DM_AUDIT_RETENTION_DAYS set and NO admin override, the full
    standard window applies alongside the independent routine/security windows."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "audit_retention_days", 730)
    await _add(db_session, AuditAction.record_read, age_days=800)  # routine, > 90 -> gone
    await _add(db_session, AuditAction.record_create, age_days=800)  # standard, > 730 -> gone
    await _add(db_session, AuditAction.record_create, age_days=400)  # standard, < 730 -> kept
    await _add(db_session, AuditAction.login, age_days=800)  # security, > 730 -> gone
    await _add(db_session, AuditAction.login, age_days=700)  # security, < 730 -> kept
    # No set_setting(AUDIT_RETENTION_KEY) — the env default must drive it.

    await db_session.commit()
    deleted = await prune_audit_log(db_session, now=NOW)
    assert deleted == 3
    remaining = {
        r.action
        for r in (
            await db_session.execute(select(AuditLog).where(AuditLog.action.not_in(MAINTENANCE)))
        ).scalars()
    }
    assert remaining == {AuditAction.record_create, AuditAction.login}


async def test_instance_setting_explicit_zero_overrides_env(db_session, monkeypatch) -> None:
    """An explicit deployment setting of days=0 keeps standard rows indefinitely
    despite a positive env default."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "audit_retention_days", 730)
    await _add(db_session, AuditAction.record_create, age_days=800)
    await set_setting(db_session, AUDIT_RETENTION_KEY, {"days": 0, "exempt_security": True})

    await db_session.commit()
    deleted = await prune_audit_log(db_session, now=NOW)
    assert deleted == 0  # explicit 0 wins -> nothing pruned


async def test_routine_window_defaults_when_unset(db_session) -> None:
    """With only ``days`` set, routine rows still get the tighter default (90d) window."""
    await _add(db_session, AuditAction.record_read, age_days=120)  # routine, > 90 -> gone
    await _add(db_session, AuditAction.record_read, age_days=45)  # routine, < 90 -> kept
    await _add(db_session, AuditAction.record_create, age_days=120)  # standard, < 365 -> kept
    await set_setting(db_session, AUDIT_RETENTION_KEY, {"days": 365, "exempt_security": True})

    await db_session.commit()
    deleted = await prune_audit_log(db_session, now=NOW)
    assert deleted == 1
    total = int(
        (
            await db_session.execute(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action.not_in(MAINTENANCE))
            )
        ).scalar_one()
    )
    assert total == 2


# --- (c) key_unwrap aggregation: N boundary opens in one request -> ONE row, count N -----


async def test_key_unwrap_aggregates_within_active_request(db_session) -> None:
    fam = await _provisioned_family(db_session)
    principal = Principal.user("caller-1")

    activate_key_unwrap_aggregation(db_session)  # what the auth dependency does per request
    for _ in range(5):
        async with open_family_cipher(db_session, fam.id, principal, reason="serve card"):
            pass
    await db_session.flush()

    rows = await _key_unwrap_rows(db_session, fam.id)
    assert len(rows) == 1  # five opens folded into one row
    assert rows[0].reason == "5 key unwraps"  # count preserved, not dropped
    assert rows[0].retention_class == RETENTION_ROUTINE
    assert rows[0].actor_id == "caller-1"


@pytest.mark.parametrize("flush_before_rollback", [False, True])
async def test_key_unwrap_aggregation_recovers_after_savepoint_rollback(
    db_session, flush_before_rollback
) -> None:
    fam = await _provisioned_family(db_session)
    family_id = fam.id
    activate_key_unwrap_aggregation(db_session)

    async with db_session.begin_nested() as savepoint:
        await record_audit(
            db_session,
            actor_type=ActorType.user,
            actor_id="caller-rollback",
            action=AuditAction.key_unwrap,
            family_id=family_id,
            reason="refused batch",
        )
        if flush_before_rollback:
            await db_session.flush()
        await savepoint.rollback()
    assert await _key_unwrap_rows(db_session, family_id) == []

    await record_audit(
        db_session,
        actor_type=ActorType.user,
        actor_id="caller-rollback",
        action=AuditAction.key_unwrap,
        family_id=family_id,
        reason="successful batch",
    )
    await db_session.flush()
    await db_session.commit()

    rows = await _key_unwrap_rows(db_session, family_id)
    assert len(rows) == 1
    assert rows[0].actor_type == ActorType.user
    assert rows[0].actor_id == "caller-rollback"
    # The refused batch opened the key too.
    assert rows[0].reason == "2 key unwraps"


async def test_key_unwrap_aggregation_survives_a_replayed_create(db_session) -> None:
    """A create that loses to its own retry expires the session, then opens the family again.
    Reading the expired audit row there would lazy-load it and answer 500."""
    fam = await _provisioned_family(db_session)
    family_id = fam.id
    activate_key_unwrap_aggregation(db_session)
    for _ in range(2):
        await record_audit(
            db_session,
            actor_type=ActorType.user,
            actor_id="caller-replay",
            action=AuditAction.key_unwrap,
            family_id=family_id,
        )
        await db_session.flush()
        db_session.expire_all()
    await db_session.commit()

    rows = await _key_unwrap_rows(db_session, family_id)
    assert [row.reason for row in rows] == ["2 key unwraps"]


async def test_aggregation_keys_by_actor(db_session) -> None:
    """Distinct principals in one request each get their own aggregated row."""
    fam = await _provisioned_family(db_session)
    activate_key_unwrap_aggregation(db_session)
    user = Principal.user("u1")
    worker = Principal.worker("propagation")
    async with open_family_cipher(db_session, fam.id, user, reason="a"):
        pass
    async with open_family_cipher(db_session, fam.id, worker, reason="b"):
        pass
    async with open_family_cipher(db_session, fam.id, user, reason="c"):
        pass
    await db_session.flush()

    rows = await _key_unwrap_rows(db_session, fam.id)
    by_actor = {(r.actor_type, r.actor_id): r.reason for r in rows}
    assert by_actor[(ActorType.user, "u1")] == "2 key unwraps"
    assert by_actor[(ActorType.worker, "propagation")] == "1 key unwrap"


# --- (d) no active buffer (worker / CLI) -> one row per open (per-op attribution) --------


async def test_no_aggregation_without_active_request(db_session) -> None:
    fam = await _provisioned_family(db_session)
    principal = Principal.worker("nightly-reindex")
    # No activate_key_unwrap_aggregation() call — mimics a worker job / CLI invocation.
    for i in range(3):
        async with open_family_cipher(db_session, fam.id, principal, reason=f"reindex {i}"):
            pass
    await db_session.flush()

    rows = await _key_unwrap_rows(db_session, fam.id)
    assert len(rows) == 3  # one attributable row per boundary open
    assert {r.reason for r in rows} == {"Action recorded."}


# --- end-to-end wiring over the real ASGI app -------------------------------------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Ada",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def test_key_unwrap_aggregation_active_on_real_requests(client) -> None:
    """Every real request activates aggregation (via the auth dependency), so each
    key_unwrap row carries an 'N key unwrap(s)' count and is per-request scoped — not one
    row per boundary open, and not one giant row merged across requests."""
    token, unit_id, self_id = await _register(client, "kuagg@example.com")
    await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "condition", "title": "Asthma"},
        headers=_auth(token),
    )
    # A read request — opens the boundary to decrypt the list.
    await client.get(f"/families/{unit_id}/records", headers=_auth(token))

    log = (
        await client.get(
            f"/families/{unit_id}/audit", params={"action": "key_unwrap"}, headers=_auth(token)
        )
    ).json()
    assert log, "boundary opens should still be audited"
    pattern = re.compile(r"^\d+ key unwraps?$")
    assert all(pattern.match(e["reason"] or "") for e in log)
    # Per-request scoping: the boundary is opened across several distinct requests, so
    # there is more than one aggregated row (not a single merged one).
    assert len(log) > 1
