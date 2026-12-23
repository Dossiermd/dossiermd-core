"""The custom insider rules, through the real writers and real rediscovery, each with its near miss."""

import argparse
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import select, update

from app import db, operator_cli
from app.audit.log import record_audit
from app.config import get_settings
from app.models.admin_user import AdminUser
from app.models.audit import ActorType, AuditAction
from app.models.instance_setting import InstanceSetting
from app.models.secops import SecopsAlert, SecopsBlock, SecopsMute
from app.models.user import User
from app.security.principal import Principal
from app.services import audit_retention
from app.services.secops import detectors, engine, pseudonym, rediscovery, state
from app.services.secops.actors import console_actor
from app.services.secops.alerts import TransitionFields, transition
from app.services.secops.blocks import create_block
from app.services.secops.db_sensors import DbDeltas
from app.services.secops.mutes import create_mute
from tests.crypto_write_cases import seed_crypto_family
from tests.device_transport import open_family_cipher
from tests.secops_helpers import alerts, tick_now
from tests.test_admin_issuer import _create_args, _private_dir, _seed
from tests.test_auth_session_end import _register

pytestmark = pytest.mark.usefixtures("secops_on")

TAMPER = "insider.audit_tamper"
CLI_UNWRAP = "insider.cli_unwrap"
UNKNOWN_WORKER = "insider.unknown_worker"
PRIVILEGED = "insider.privileged_change"
MUTED = "insider.detection_muted"
HIGH_RULE = "ato.second_factor_burst"
MEDIUM_RULE = "ato.brute_force"
NETWORK_HASH = bytes(range(32))
NO_DELETES = DbDeltas(
    canary_scans=0,
    role_changed=False,
    stats_reset=False,
    unexplained_deletes=0,
    unknown_apps=(),
    copy_out=0,
)


async def _fired(rule_id: str, now: datetime | None = None) -> list[SecopsAlert]:
    result = await tick_now(now)
    assert result.ran and result.failed_rules == ()
    async with db.SessionLocal() as session:
        return await alerts(session, rule_id)


async def _audit(
    action: AuditAction,
    *,
    actor_type: ActorType,
    actor_id: str,
    family_id: UUID | None = None,
    reason: str | None = None,
) -> None:
    async with db.SessionLocal() as session:
        await record_audit(
            session,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            family_id=family_id,
            reason=reason,
        )
        await session.commit()


async def _retention(admin_id: UUID, **days: int) -> None:
    async with db.SessionLocal() as session:
        await audit_retention.set_audit_retention_locked(
            session, update=days, actor_id=str(admin_id)
        )
        await session.commit()


def _change_after_rediscovery(monkeypatch, operator: UUID, **days: int) -> None:
    """Commits once, in the next tick, past the rediscovery that tick has already run."""
    read = engine._read_the_sensors

    async def change_then_read(now, redis):
        monkeypatch.setattr(engine, "_read_the_sensors", read)
        await _retention(operator, **days)
        return await read(now, redis)

    monkeypatch.setattr(engine, "_read_the_sensors", change_then_read)


async def _store_windows(**windows: int) -> None:
    async with db.SessionLocal() as session:
        await state.write_tick(session, {"retention_windows": windows})
        await session.commit()


async def _operator_prune(admin_id: UUID) -> None:
    await _audit(
        AuditAction.audit_prune_request, actor_type=ActorType.admin, actor_id=str(admin_id)
    )


def _unexplained_deletes(monkeypatch, count: int) -> None:
    """Only Postgres reads `pg_stat`: `tests/test_secops_rules_database_pg.py` drives a real one."""

    async def deltas(_now):
        return replace(NO_DELETES, unexplained_deletes=count)

    monkeypatch.setattr(engine, "_read_the_database", deltas)


async def _mute(rule_id: str, admin_id: UUID, *, entity_key: str | None = None) -> SecopsMute:
    async with db.SessionLocal() as session:
        row = await create_mute(
            session,
            mute_id=uuid4(),
            rule_id=rule_id,
            entity_type=None if entity_key is None else "account",
            entity_key=entity_key,
            days=7,
            reason="noisy_rule",
            admin_id=admin_id,
            now=datetime.now(UTC),
        )
        await session.commit()
    return row


async def _block() -> SecopsBlock:
    async with db.SessionLocal() as session:
        row = await create_block(
            session,
            level="network",
            network_hash=NETWORK_HASH,
            duration="24h",
            actor=console_actor(uuid4()),
            alert_id=None,
            now=datetime.now(UTC),
        )
        await session.commit()
    return row


async def _tamper_with(model: type[SecopsMute] | type[SecopsBlock], row_id: UUID) -> None:
    async with db.SessionLocal() as session:
        await session.execute(
            update(model)
            .where(model.id == row_id)
            .values(expires_at=datetime.now(UTC) + timedelta(days=365))
        )
        await session.commit()


async def _acknowledge(alert: SecopsAlert, actor_admin_id: UUID) -> SecopsAlert:
    async with db.SessionLocal() as session:
        row = await session.get(SecopsAlert, alert.id)
        done = await transition(
            session,
            row,
            action="acknowledge",
            actor_admin_id=actor_admin_id,
            fields=TransitionFields(),
            now=datetime.now(UTC),
        )
        await session.commit()
        return done


async def _close(alert: SecopsAlert, *, now: datetime) -> None:
    async with db.SessionLocal() as session:
        row = await session.get(SecopsAlert, alert.id)
        await transition(
            session,
            row,
            action="resolve",
            actor_admin_id=uuid4(),
            fields=TransitionFields(disposition="benign"),
            now=now,
        )
        await session.commit()


# --- insider.audit_tamper ------------------------------------------------------------------


async def test_audit_tamper_fires(client, monkeypatch):
    _unexplained_deletes(monkeypatch, 4)

    [alert] = await _fired(TAMPER)

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.severity == "critical"
    assert alert.evidence["observed"] == 4


async def test_audit_tamper_fires_on_a_shrunk_window(client):
    await tick_now()
    await _retention(uuid4(), days=100)

    [alert] = await _fired(TAMPER)

    assert alert.severity == "critical"


async def test_audit_tamper_fires_when_keep_forever_becomes_a_window(client):
    operator = uuid4()
    await _retention(operator, security_days=0)
    await tick_now()
    await _retention(operator, security_days=1000)

    assert [row.entity_key for row in await _fired(TAMPER)] == [str(operator)]


async def test_a_lowering_inside_the_window_lag_fires(client):
    """The tick ends by storing the new policy, so this tick is the only one that can compare."""
    await tick_now(datetime.now(UTC) - timedelta(seconds=180))
    operator = uuid4()
    await _retention(operator, days=100)

    # 10 s after the change, so the row is still behind the 30-second lag.
    [alert] = await _fired(TAMPER, datetime.now(UTC) - timedelta(seconds=50))
    [again] = await _fired(TAMPER, datetime.now(UTC) + timedelta(seconds=60))

    assert alert.entity_key == str(operator)
    assert (again.id, again.occurrences) == (alert.id, 1)


async def test_a_lowering_during_a_tick_names_the_operator(client):
    await tick_now(datetime.now(UTC) - timedelta(seconds=180))
    operator = uuid4()
    await _retention(operator, days=100)

    # Rediscovery reads past the clock the tick started on, so the row is dated after `now`.
    [alert] = await _fired(TAMPER, datetime.now(UTC) - timedelta(seconds=90))

    assert alert.entity_key == str(operator)


async def test_a_lowering_committed_after_rediscovery_names_the_operator(client, monkeypatch):
    """Next tick the baseline has moved, so this one is the only chance to name them."""
    await tick_now()
    operator = uuid4()
    _change_after_rediscovery(monkeypatch, operator, days=100)

    [alert] = await _fired(TAMPER, datetime.now(UTC) + timedelta(seconds=120))
    [again] = await _fired(TAMPER, datetime.now(UTC) + timedelta(seconds=180))

    assert (alert.entity_type, alert.entity_key) == ("operator", str(operator))
    assert again.id == alert.id
    with pytest.raises(HTTPException) as refused:
        await _acknowledge(alert, operator)
    assert refused.value.detail == "own_alert_refused"


async def test_a_lowering_names_every_operator_however_far_rediscovery_read(client, monkeypatch):
    await tick_now()
    reached, unreached = uuid4(), uuid4()
    await _retention(reached, days=100)
    _change_after_rediscovery(monkeypatch, unreached, routine_days=80)

    fired = await _fired(TAMPER, datetime.now(UTC) + timedelta(seconds=120))

    assert {row.entity_key: row.evidence["observed"] for row in fired} == {
        str(reached): 1,
        str(unreached): 1,
    }


async def test_a_lowering_behind_a_rediscovery_backlog_names_the_operator(client, monkeypatch):
    """Even a commit long before the tick has no event once rediscovery stops at its batch."""
    await tick_now()
    monkeypatch.setattr(rediscovery, "REDISCOVERY_BATCH", 0)
    operator = uuid4()
    await _retention(operator, days=100)

    [alert] = await _fired(TAMPER)

    assert (alert.entity_type, alert.entity_key) == ("operator", str(operator))


async def test_a_raise_committed_after_rediscovery_stays_quiet(client, monkeypatch):
    await tick_now()
    _change_after_rediscovery(monkeypatch, uuid4(), days=4000)

    assert await _fired(TAMPER, datetime.now(UTC) + timedelta(seconds=120)) == []


async def test_a_lowering_with_no_audit_row_fires(client):
    """A stolen `DATABASE_URL` writes the policy and no audit row."""
    await tick_now()
    async with db.SessionLocal() as session:
        session.add(InstanceSetting(key=audit_retention.AUDIT_RETENTION_KEY, value={"days": 1}))
        await session.commit()

    [alert] = await _fired(TAMPER)
    [again] = await _fired(TAMPER, datetime.now(UTC) + timedelta(seconds=60))

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.evidence["observed"] == 1
    assert (again.id, again.occurrences) == (alert.id, 1)


async def test_an_unreadable_policy_with_no_change_stays_quiet(client):
    """A read fault looks the same, and the prune refuses a policy it cannot read."""
    await tick_now()
    async with db.SessionLocal() as session:
        session.add(InstanceSetting(key=audit_retention.AUDIT_RETENTION_KEY, value=[]))
        await session.commit()

    assert await _fired(TAMPER) == []


async def test_a_security_exemption_is_a_window_of_zero(client):
    await _retention(uuid4(), security_days=730, exempt_security=True)
    await _store_windows(routine_days=90, days=365, security_days=0)

    assert await _fired(TAMPER) == []


async def test_dropping_the_security_exemption_fires(client):
    operator = uuid4()
    await _store_windows(routine_days=90, days=365, security_days=0)
    await _retention(operator, security_days=730, exempt_security=False)

    assert [row.entity_key for row in await _fired(TAMPER)] == [str(operator)]


async def test_dropping_the_security_exemption_fires_across_real_ticks(client):
    operator = uuid4()
    await _retention(operator, security_days=730, exempt_security=True)
    await tick_now()
    await _retention(operator, security_days=730, exempt_security=False)

    fired = await _fired(TAMPER, datetime.now(UTC) + timedelta(seconds=120))

    assert [row.entity_key for row in fired] == [str(operator)]


async def test_a_lowering_committed_after_the_rule_ran_fires_on_the_next_tick(client, monkeypatch):
    await tick_now()
    operator = uuid4()
    close_out = engine._close_out

    async def lower_once(now):
        monkeypatch.setattr(engine, "_close_out", close_out)
        await _retention(operator, days=100)
        await close_out(now)

    monkeypatch.setattr(engine, "_close_out", lower_once)
    await tick_now(datetime.now(UTC) + timedelta(seconds=120))

    fired = await _fired(TAMPER, datetime.now(UTC) + timedelta(seconds=180))

    assert [row.entity_key for row in fired] == [str(operator)]


async def test_a_lowering_survives_a_failed_run_of_the_rule(client, monkeypatch):
    """The unexplained-deletes half is `test_catalog_evidence_survives_a_failed_rule`."""
    await tick_now()
    operator = uuid4()
    await _retention(operator, days=100)

    async def refused(*_args):
        raise OSError

    with monkeypatch.context() as during:
        during.setitem(detectors.CUSTOM, TAMPER, refused)
        failed = await tick_now(datetime.now(UTC) + timedelta(seconds=120))
    assert failed.failed_rules == (TAMPER,)

    fired = await _fired(TAMPER, datetime.now(UTC) + timedelta(seconds=180))

    assert [row.entity_key for row in fired] == [str(operator)]


async def test_audit_tamper_fires_on_an_operator_prune(client):
    await _operator_prune(uuid4())
    assert len(await _fired(TAMPER)) == 1


async def test_audit_tamper_fires_on_a_bad_block_mac(client):
    row = await _block()
    await _tamper_with(SecopsBlock, row.id)

    [alert] = await _fired(TAMPER)

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.evidence["observed"] == 1


async def test_audit_tamper_fires_on_a_bad_mute_mac(client):
    row = await _mute(HIGH_RULE, await _seed())
    await _tamper_with(SecopsMute, row.id)

    [alert] = await _fired(TAMPER)

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.evidence["observed"] == 1


async def test_audit_tamper_adds_unexplained_deletes_and_bad_macs_into_one_alert(
    client, monkeypatch
):
    row = await _block()
    await _tamper_with(SecopsBlock, row.id)
    _unexplained_deletes(monkeypatch, 4)

    [alert] = await _fired(TAMPER)

    assert alert.evidence["observed"] == 5


async def test_audit_tamper_near_miss(client):
    await _audit(
        AuditAction.audit_prune_request, actor_type=ActorType.worker, actor_id="audit-retention"
    )
    assert await _fired(TAMPER) == []


async def test_raising_a_window_stays_quiet(client):
    await tick_now()
    await _retention(uuid4(), days=4000, routine_days=0)
    assert await _fired(TAMPER) == []


async def test_a_change_before_the_first_tick_stays_quiet(client):
    await _retention(uuid4(), days=100)
    assert await _fired(TAMPER) == []


async def test_a_lowering_is_reported_once(client):
    await tick_now()
    await _retention(uuid4(), days=100)

    [alert] = await _fired(TAMPER)
    [again] = await _fired(TAMPER, datetime.now(UTC) + timedelta(seconds=60))

    assert again.id == alert.id
    assert again.occurrences == 1


async def test_a_lowering_names_every_operator_with_a_change_in_the_window(client):
    await tick_now()
    first, second = uuid4(), uuid4()
    await _retention(first, days=100)
    await _retention(second, routine_days=80)

    fired = await _fired(TAMPER)

    assert {row.entity_key for row in fired} == {str(first), str(second)}


async def test_audit_tamper_names_the_operator(client, monkeypatch):
    await tick_now()
    pruner, lowerer = uuid4(), uuid4()
    await _operator_prune(pruner)
    await _retention(lowerer, days=100)
    row = await _block()
    await _tamper_with(SecopsBlock, row.id)
    _unexplained_deletes(monkeypatch, 2)

    fired = {(alert.entity_type, alert.entity_key): alert for alert in await _fired(TAMPER)}

    assert set(fired) == {
        ("operator", str(pruner)),
        ("operator", str(lowerer)),
        ("instance", "instance"),
    }
    assert fired["instance", "instance"].evidence["observed"] == 3
    with pytest.raises(HTTPException) as refused:
        await _acknowledge(fired["operator", str(pruner)], pruner)
    assert (refused.value.status_code, refused.value.detail) == (403, "own_alert_refused")
    assert (await _acknowledge(fired["operator", str(pruner)], lowerer)).state == "acknowledged"


async def test_an_unattributed_lowering_stays_instance(client):
    await tick_now()
    await _audit(AuditAction.audit_retention_change, actor_type=ActorType.system, actor_id="secops")
    async with db.SessionLocal() as session:
        session.add(InstanceSetting(key=audit_retention.AUDIT_RETENTION_KEY, value={"days": 100}))
        await session.commit()

    [alert] = await _fired(TAMPER)

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")


async def test_an_unattributed_lowering_rediscovery_has_not_read_stays_instance(
    client, monkeypatch
):
    await tick_now()
    monkeypatch.setattr(rediscovery, "REDISCOVERY_BATCH", 0)
    await _audit(AuditAction.audit_retention_change, actor_type=ActorType.system, actor_id="secops")
    async with db.SessionLocal() as session:
        session.add(InstanceSetting(key=audit_retention.AUDIT_RETENTION_KEY, value={"days": 100}))
        await session.commit()

    [alert] = await _fired(TAMPER)

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")


async def test_an_unreadable_policy_after_a_change_fires(client):
    await tick_now()
    operator = uuid4()
    await _audit(
        AuditAction.audit_retention_change, actor_type=ActorType.admin, actor_id=str(operator)
    )
    async with db.SessionLocal() as session:
        session.add(InstanceSetting(key=audit_retention.AUDIT_RETENTION_KEY, value={"days": "x"}))
        await session.commit()

    [alert] = await _fired(TAMPER)

    assert alert.entity_key == str(operator)


async def test_an_unreadable_policy_does_not_blind_the_other_sources(client, monkeypatch):
    await tick_now()
    await _audit(
        AuditAction.audit_retention_change, actor_type=ActorType.admin, actor_id=str(uuid4())
    )
    async with db.SessionLocal() as session:
        session.add(InstanceSetting(key=audit_retention.AUDIT_RETENTION_KEY, value=[]))
        await session.commit()
    _unexplained_deletes(monkeypatch, 2)

    assert {row.entity_type for row in await _fired(TAMPER)} == {"operator", "instance"}


async def test_rotated_secret_raises_no_audit_tamper(client, monkeypatch):
    await _mute(HIGH_RULE, await _seed())
    await _block()
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr("rotated-" * 8))

    assert await _fired(TAMPER) == []


async def test_a_closed_prune_does_not_refire_from_the_same_evidence(client):
    await _operator_prune(uuid4())
    [alert] = await _fired(TAMPER)
    later = datetime.now(UTC) + timedelta(seconds=120)

    await _close(alert, now=later)

    assert [row.state for row in await _fired(TAMPER, later)] == ["resolved"]


async def test_a_bad_mac_refires_after_a_closure_because_the_row_is_still_bad(client):
    """A standing condition, not an event in a window: closing it repairs nothing."""
    row = await _block()
    await _tamper_with(SecopsBlock, row.id)
    [alert] = await _fired(TAMPER)
    later = datetime.now(UTC) + timedelta(seconds=120)

    await _close(alert, now=later - timedelta(seconds=30))

    assert [row.state for row in await _fired(TAMPER, later)] == ["resolved", "open"]


# --- insider.cli_unwrap --------------------------------------------------------------------


async def _unwrap(actor_id: str, family_id: UUID | None = None) -> None:
    await _audit(
        AuditAction.key_unwrap,
        actor_type=ActorType.worker,
        actor_id=actor_id,
        family_id=family_id,
        reason="1 key unwrap",
    )


async def test_cli_unwrap_fires(client):
    async with db.SessionLocal() as session:
        seed = await seed_crypto_family(session)
        await session.commit()
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, seed.family_id, Principal.worker("cli"), reason="test"
        ):
            pass
        await session.commit()

    [alert] = await _fired(CLI_UNWRAP)

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.severity == "high"
    assert alert.evidence["observed"] == 1


async def test_cli_unwrap_is_critical_at_three_families(client):
    for _ in range(3):
        await _unwrap("cli", uuid4())

    [alert] = await _fired(CLI_UNWRAP)

    assert alert.severity == "critical"
    assert alert.evidence["observed"] == 3


async def test_cli_unwrap_stays_high_below_three_families(client):
    family_id = uuid4()
    await _unwrap("cli", family_id)
    await _unwrap("cli", family_id)
    await _unwrap("cli", uuid4())
    await _unwrap("cli")

    [alert] = await _fired(CLI_UNWRAP)

    assert alert.severity == "high"
    assert alert.evidence["observed"] == 4


async def test_cli_unwrap_near_miss(client):
    await _unwrap("export", uuid4())
    assert await _fired(CLI_UNWRAP) == []


async def test_a_closed_cli_unwrap_waits_for_a_new_unwrap(client):
    family_id = uuid4()
    await _unwrap("cli", family_id)
    [alert] = await _fired(CLI_UNWRAP)
    closed_at = datetime.now(UTC) + timedelta(seconds=120)
    await _close(alert, now=closed_at)

    assert [row.state for row in await _fired(CLI_UNWRAP, closed_at)] == ["resolved"]

    await _unwrap("cli", family_id)
    fired = await _fired(CLI_UNWRAP, closed_at + timedelta(seconds=60))

    assert [row.state for row in fired] == ["resolved", "open"]


# --- insider.unknown_worker ----------------------------------------------------------------


async def test_unknown_worker_fires(client):
    await _unwrap("not-in-the-registry", uuid4())

    [alert] = await _fired(UNKNOWN_WORKER)

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.evidence["observed"] == 1


async def test_unknown_worker_near_miss(client):
    await _unwrap("rag-indexer", uuid4())
    await _unwrap("cli", uuid4())
    assert await _fired(UNKNOWN_WORKER) == []


async def test_unknown_worker_reads_workers_only(client):
    await _audit(
        AuditAction.key_unwrap,
        actor_type=ActorType.user,
        actor_id=str(uuid4()),
        family_id=uuid4(),
        reason="1 key unwrap",
    )
    assert await _fired(UNKNOWN_WORKER) == []


# --- insider.privileged_change -------------------------------------------------------------


async def test_privileged_change_fires(client):
    admin_id = uuid4()
    for action in (
        AuditAction.admin_account_create,
        AuditAction.admin_account_update,
        AuditAction.admin_account_delete,
    ):
        await _audit(action, actor_type=ActorType.admin, actor_id=str(admin_id))

    [alert] = await _fired(PRIVILEGED)

    assert (alert.entity_type, alert.entity_key) == ("operator", str(admin_id))
    assert alert.severity == "high"
    assert alert.evidence["observed"] == 3


async def test_privileged_change_fires_once_per_operator(client):
    first, second = uuid4(), uuid4()
    await _audit(AuditAction.admin_account_update, actor_type=ActorType.admin, actor_id=str(first))
    await _audit(AuditAction.admin_account_update, actor_type=ActorType.admin, actor_id=str(second))

    fired = await _fired(PRIVILEGED)

    assert {(row.entity_type, row.entity_key) for row in fired} == {
        ("operator", str(first)),
        ("operator", str(second)),
    }


async def test_privileged_change_fires_from_the_shell(client, tmp_path):
    folder = _private_dir(tmp_path)
    await operator_cli.create_admin(_create_args(folder, enrollment_file=str(folder / "created")))
    async with db.SessionLocal() as session:
        admin_id = await session.scalar(select(AdminUser.id))

    await operator_cli.reset_admin_factor(
        argparse.Namespace(admin_id=str(admin_id), enrollment_file=str(folder / "reset"))
    )

    [alert] = await _fired(PRIVILEGED)
    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.evidence["observed"] == 2


async def test_privileged_change_near_miss(client):
    await _audit(
        AuditAction.admin_account_update,
        actor_type=ActorType.system,
        actor_id="operator-cli",
        reason="restored_operator_auth_invalidated",
    )
    assert await _fired(PRIVILEGED) == []


async def test_privileged_change_names_no_patient(client):
    email = "not-an-operator@example.com"
    await _register(client, email, "insider-device")
    async with db.SessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == email))
    await _audit(AuditAction.admin_account_update, actor_type=ActorType.user, actor_id=str(user_id))
    assert await _fired(PRIVILEGED) == []


async def test_a_factor_reset_by_a_second_operator_fires(client):
    actor = uuid4()
    await _audit(
        AuditAction.admin_account_update,
        actor_type=ActorType.admin,
        actor_id=str(actor),
        reason="online_factor_reset",
    )

    [alert] = await _fired(PRIVILEGED)

    assert alert.entity_key == str(actor)


# --- insider.detection_muted ---------------------------------------------------------------


async def test_detection_muted_fires(client):
    admin_id = await _seed()
    await _mute(HIGH_RULE, admin_id)

    [alert] = await _fired(MUTED)

    assert (alert.entity_type, alert.entity_key) == ("operator", str(admin_id))
    assert alert.severity == "high"
    assert alert.evidence["observed"] == 1


async def test_detection_muted_fires_on_one_entity_too(client):
    admin_id = await _seed()
    await _mute(HIGH_RULE, admin_id, entity_key=str(uuid4()))
    await _mute("ato.credential_stuffing", admin_id)

    [alert] = await _fired(MUTED)

    assert alert.evidence["observed"] == 2


async def test_detection_muted_near_miss(client):
    await _mute(MEDIUM_RULE, await _seed())
    assert await _fired(MUTED) == []


async def test_detection_muted_skips_a_mute_outside_the_window(client):
    admin_id = await _seed()
    row = await _mute(HIGH_RULE, admin_id)
    async with db.SessionLocal() as session:
        await session.execute(
            update(SecopsMute)
            .where(SecopsMute.id == row.id)
            .values(created_at=datetime.now(UTC) - timedelta(hours=1))
        )
        await session.commit()

    assert await _fired(MUTED) == []


async def test_a_mute_on_a_retired_rule_does_not_stop_the_detector(client):
    admin_id = await _seed()
    now = datetime.now(UTC)
    async with db.SessionLocal() as session:
        session.add(
            SecopsMute(
                rule_id="retired.rule",
                reason="noisy_rule",
                created_by_admin_id=admin_id,
                created_at=now,
                expires_at=now + timedelta(days=1),
                mac=bytes(32),
                key_id=pseudonym.key_id(),
            )
        )
        await session.commit()

    assert await _fired(MUTED) == []
