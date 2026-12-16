"""Audit-log retention pruning — independent windows, exemptions and email redaction."""

from __future__ import annotations

import datetime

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
)
from app.services.audit_retention import AUDIT_RETENTION_KEY, prune_audit_log
from app.services.instance_settings import set_setting

pytestmark = pytest.mark.asyncio
MAINTENANCE = (AuditAction.audit_prune_request, AuditAction.audit_prune_result)
NOW = datetime.datetime(2026, 10, 18, 12, tzinfo=datetime.UTC)


async def _add(session, action: AuditAction, age_days: int) -> None:
    row = AuditLog(actor_type=ActorType.user, actor_id="u", action=action)
    session.add(row)
    await session.flush()
    # Backdate created_at (Timestamps defaults to now on insert).
    row.created_at = NOW - datetime.timedelta(days=age_days)
    await session.flush()


async def _count(session) -> int:
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action.not_in(MAINTENANCE))
            )
        ).scalar_one()
    )


async def test_prune_routine_rows_by_default(db_session):
    await _add(db_session, AuditAction.record_read, age_days=400)
    await db_session.commit()
    assert await prune_audit_log(db_session, now=NOW) == 1
    assert await _count(db_session) == 0


async def test_prune_window_and_security_exemption(db_session):
    await _add(db_session, AuditAction.record_read, age_days=400)  # old routine, prunable
    await _add(db_session, AuditAction.rag_query, age_days=400)  # old standard, prunable
    await _add(db_session, AuditAction.login, age_days=800)  # old but security-exempt
    await _add(db_session, AuditAction.record_read, age_days=5)  # recent, kept
    await set_setting(db_session, AUDIT_RETENTION_KEY, {"days": 90, "exempt_security": True})

    await db_session.commit()
    deleted = await prune_audit_log(db_session, now=NOW)
    assert deleted == 2  # the two old non-security rows
    remaining = {
        r.action
        for r in (
            await db_session.execute(select(AuditLog).where(AuditLog.action.not_in(MAINTENANCE)))
        ).scalars()
    }
    assert AuditAction.login in remaining  # exempt
    assert AuditAction.record_read in remaining  # the recent one


async def test_prune_without_exemption(db_session, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "deployment_kind", "self_hosted")
    await _add(db_session, AuditAction.login, age_days=400)  # a security-class row
    await set_setting(
        db_session,
        AUDIT_RETENTION_KEY,
        {"days": 30, "security_days": 30, "exempt_security": False},
    )
    await db_session.commit()
    assert await prune_audit_log(db_session, now=NOW) == 1  # even security rows go when not exempt


async def test_routine_rows_pruned_even_when_standard_window_off(db_session):
    """Disabling the standard window must not disable the 90-day routine window."""
    now = NOW
    routine = AuditLog(
        actor_type=ActorType.system,
        actor_id="t",
        action=AuditAction.key_unwrap,
        created_at=now - datetime.timedelta(days=120),
        retention_class=RETENTION_ROUTINE,
    )
    standard = AuditLog(
        actor_type=ActorType.system,
        actor_id="t",
        action=AuditAction.record_create,
        created_at=now - datetime.timedelta(days=120),
        retention_class=RETENTION_STANDARD,
    )
    db_session.add_all([routine, standard])
    await set_setting(db_session, AUDIT_RETENTION_KEY, {"days": 0, "routine_days": 90})
    await db_session.commit()

    await db_session.commit()
    assert await prune_audit_log(db_session, now=now) == 1
    assert list(
        (
            await db_session.execute(select(AuditLog.id).where(AuditLog.action.not_in(MAINTENANCE)))
        ).scalars()
    ) == [standard.id]


async def test_security_rows_pruned_after_730_days_by_default(db_session):
    now = NOW
    old = AuditLog(
        actor_type=ActorType.system,
        actor_id="t",
        action=AuditAction.account_close,
        created_at=now - datetime.timedelta(days=800),
        retention_class=RETENTION_SECURITY,
    )
    recent = AuditLog(
        actor_type=ActorType.system,
        actor_id="t",
        action=AuditAction.account_close,
        created_at=now - datetime.timedelta(days=700),
        retention_class=RETENTION_SECURITY,
    )
    db_session.add_all([old, recent])
    await db_session.commit()

    await db_session.commit()
    assert await prune_audit_log(db_session, now=now) == 1
    assert list(
        (
            await db_session.execute(select(AuditLog.id).where(AuditLog.action.not_in(MAINTENANCE)))
        ).scalars()
    ) == [recent.id]


async def test_standard_rows_pruned_after_365_days_by_default(db_session):
    now = NOW
    rows = [
        AuditLog(
            actor_type=ActorType.system,
            actor_id="t",
            action=AuditAction.record_create,
            created_at=now - datetime.timedelta(days=age),
            retention_class=RETENTION_STANDARD,
        )
        for age in (366, 365)
    ]
    db_session.add_all(rows)
    await db_session.commit()

    await db_session.commit()
    assert await prune_audit_log(db_session, now=now) == 1
    assert list(
        (
            await db_session.execute(select(AuditLog.id).where(AuditLog.action.not_in(MAINTENANCE)))
        ).scalars()
    ) == [rows[1].id]


@pytest.mark.parametrize("routine_days", [0, -1])
async def test_disabled_routine_window_keeps_routine_rows(db_session, routine_days):
    await _add(db_session, AuditAction.key_unwrap, age_days=800)
    await _add(db_session, AuditAction.record_create, age_days=800)
    await _add(db_session, AuditAction.account_close, age_days=800)
    await set_setting(db_session, AUDIT_RETENTION_KEY, {"days": 30, "routine_days": routine_days})
    await db_session.commit()
    assert await prune_audit_log(db_session, now=NOW) == 2
    assert list(
        (
            await db_session.execute(
                select(AuditLog.action).where(AuditLog.action.not_in(MAINTENANCE))
            )
        ).scalars()
    ) == [AuditAction.key_unwrap]


@pytest.mark.parametrize("security_days", [0, -1])
async def test_disabled_security_window_keeps_security_rows(db_session, security_days):
    await _add(db_session, AuditAction.record_create, age_days=800)
    await _add(db_session, AuditAction.account_close, age_days=800)
    await set_setting(db_session, AUDIT_RETENTION_KEY, {"days": 30, "security_days": security_days})
    await db_session.commit()
    assert await prune_audit_log(db_session, now=NOW) == 1
    assert list(
        (
            await db_session.execute(
                select(AuditLog.action).where(AuditLog.action.not_in(MAINTENANCE))
            )
        ).scalars()
    ) == [AuditAction.account_close]


async def test_all_windows_disabled_keeps_every_class(db_session):
    for action in (AuditAction.key_unwrap, AuditAction.record_create, AuditAction.account_close):
        await _add(db_session, action, age_days=800)
    await set_setting(
        db_session, AUDIT_RETENTION_KEY, {"days": 0, "routine_days": 0, "security_days": 0}
    )
    await db_session.commit()
    assert await prune_audit_log(db_session, now=NOW) == 0
    assert await _count(db_session) == 3


async def test_audit_reason_redacts_emails(db_session):
    await record_audit(
        db_session,
        actor_type=ActorType.system,
        actor_id="t",
        action=AuditAction.report_template_create,
        resource="to bob@example.com",
        reason="Weekly → alice@example.org (weekly)",
    )
    await db_session.commit()
    row = (await db_session.execute(select(AuditLog))).scalar_one()
    assert row.resource is None
    assert row.reason == "Action recorded."
    assert "@" not in (row.reason or "") and "@" not in (row.resource or "")


async def test_aggregated_key_unwrap_redacts_resource(db_session):
    activate_key_unwrap_aggregation(db_session)
    for _ in range(2):
        await record_audit(
            db_session,
            actor_type=ActorType.system,
            actor_id="t",
            action=AuditAction.key_unwrap,
            resource="to bob+report@example.org",
        )
    await db_session.commit()
    row = (await db_session.execute(select(AuditLog))).scalar_one()
    assert row.resource is None
    assert row.reason == "2 key unwraps"


@pytest.mark.parametrize("text", [None, "report print/preview", ""])
async def test_audit_policy_discards_non_uuid_context(db_session, text):
    await record_audit(
        db_session,
        actor_type=ActorType.system,
        actor_id="t",
        action=AuditAction.report_template_create,
        resource=text,
        reason=text,
    )
    await db_session.commit()
    row = (await db_session.execute(select(AuditLog))).scalar_one()
    assert row.resource is None
    assert row.reason == "Action recorded."


@pytest.mark.parametrize(
    "value,minimum,expected",
    [(1, 90, 90), (89, 90, 90), (90, 90, 90), (100, 90, 100), (0, 730, 0), (-1, 730, 0)],
)
async def test_effective_retention_days(value, minimum, expected):
    from app.services.audit_retention import effective_retention_days

    assert effective_retention_days(value, minimum=minimum) == expected


@pytest.mark.parametrize("environment", ["development", "staging", "production"])
async def test_hosted_legacy_short_windows_are_clamped(db_session, monkeypatch, environment):
    from app.config import get_settings
    from app.services.audit_retention import get_audit_retention

    settings = get_settings()
    monkeypatch.setattr(settings, "deployment_kind", "hosted")
    monkeypatch.setattr(settings, "environment", environment)
    for name in (
        "audit_retention_days",
        "audit_retention_days_routine",
        "audit_retention_days_security",
    ):
        monkeypatch.setattr(settings, name, 1)
    raw = {"routine_days": 1, "days": 2, "security_days": 3, "exempt_security": False}
    await set_setting(db_session, AUDIT_RETENTION_KEY, raw)
    await db_session.commit()
    assert await get_audit_retention(db_session) == {
        "routine_days": 90,
        "days": 365,
        "security_days": 730,
        "exempt_security": False,
    }
    from app.services.instance_settings import get_setting

    assert await get_setting(db_session, AUDIT_RETENTION_KEY) == raw


@pytest.mark.parametrize(
    "raw,expected",
    [
        ({}, (90, 365, 730, False)),
        ({"days": None, "routine_days": None, "security_days": None}, (90, 365, 730, False)),
        ({"days": 0, "routine_days": -1, "security_days": 0}, (0, 0, 0, False)),
        (
            {"days": 500, "routine_days": 100, "security_days": 900, "exempt_security": True},
            (100, 500, 900, True),
        ),
    ],
)
async def test_effective_policy_defaults_zero_and_custom(db_session, monkeypatch, raw, expected):
    from app.config import get_settings
    from app.services.audit_retention import get_audit_retention

    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    await set_setting(db_session, AUDIT_RETENTION_KEY, raw)
    await db_session.commit()
    cfg = await get_audit_retention(db_session)
    assert (
        tuple(cfg[k] for k in ("routine_days", "days", "security_days", "exempt_security"))
        == expected
    )


async def test_self_hosted_explicit_short_env_policy(db_session, monkeypatch):
    from app.config import get_settings
    from app.services.audit_retention import get_audit_retention

    settings = get_settings()
    monkeypatch.setattr(settings, "deployment_kind", "self_hosted")
    for name in (
        "audit_retention_days",
        "audit_retention_days_routine",
        "audit_retention_days_security",
    ):
        monkeypatch.setattr(settings, name, 2)
    assert await get_audit_retention(db_session) == {
        "routine_days": 2,
        "days": 2,
        "security_days": 2,
        "exempt_security": False,
    }


@pytest.mark.parametrize(
    "raw",
    [
        [],
        None,
        "PHI_SENTINEL",
        {"days": True},
        {"days": 1.0},
        {"days": "1"},
        {"routine_days": False},
        {"security_days": []},
        {"exempt_security": 1},
        {"exempt_security": "false"},
        {"exempt_security": None},
        {"days": 10**100},
    ],
)
async def test_malformed_policy_fails_closed(db_session, raw):
    from app.models.instance_setting import InstanceSetting
    from app.services.audit_retention import AuditRetentionPolicyError, get_audit_retention

    db_session.add(InstanceSetting(key=AUDIT_RETENTION_KEY, value=raw))
    await _add(db_session, AuditAction.record_read, age_days=800)
    await db_session.commit()
    for operation in (
        lambda: get_audit_retention(db_session),
        lambda: prune_audit_log(db_session, now=NOW),
    ):
        with pytest.raises(AuditRetentionPolicyError, match="^audit_retention_policy_unavailable$"):
            await operation()
        await db_session.rollback()
    assert await _count(db_session) == 1


async def test_policy_store_failure_is_fixed_and_not_defaulted(db_session, monkeypatch):
    from sqlalchemy.exc import DBAPIError

    from app.services.audit_retention import AuditRetentionPolicyError, get_audit_retention

    async def unavailable(*args, **kwargs):
        raise DBAPIError("PHI_SENTINEL SQL", {"secret": "PHI_SENTINEL"}, Exception("PHI_SENTINEL"))

    monkeypatch.setattr(db_session, "execute", unavailable)
    with pytest.raises(
        AuditRetentionPolicyError, match="^audit_retention_policy_unavailable$"
    ) as caught:
        await get_audit_retention(db_session)
    assert caught.value.__suppress_context__


@pytest.mark.parametrize(
    "reference,zone,expected",
    [
        ((2026, 3, 29, 2, 30), "Europe/London", (2025, 12, 29, 1, 30)),
        ((2026, 10, 25, 1, 30), "Europe/London", (2026, 7, 27, 0, 30)),
        ((2026, 10, 18, 12, 0), "Asia/Kathmandu", (2026, 7, 20, 6, 15)),
    ],
)
async def test_retention_cutoffs_use_elapsed_utc_days(reference, zone, expected):
    from zoneinfo import ZoneInfo

    from app.services.audit_retention import retention_cutoffs

    cfg = {"routine_days": 90, "days": 0, "security_days": 0, "exempt_security": False}
    actual = retention_cutoffs(cfg, datetime.datetime(*reference, tzinfo=ZoneInfo(zone)))
    assert actual == (datetime.datetime(*expected, tzinfo=datetime.UTC), None, None)


async def test_retention_cutoffs_reject_naive_reference():
    from app.services.audit_retention import retention_cutoffs

    with pytest.raises(ValueError, match="^audit_retention_reference_requires_timezone$"):
        retention_cutoffs(
            {"routine_days": 90, "days": 365, "security_days": 730, "exempt_security": False},
            datetime.datetime(2026, 10, 18),
        )


async def test_prune_audits_request_and_every_committed_result(db_session):
    from app.security.principal import Principal

    await _add(db_session, AuditAction.record_read, age_days=91)
    await db_session.commit()
    assert (
        await prune_audit_log(
            db_session, now=NOW, batch_size=1, principal=Principal.worker("audit-retention")
        )
        == 1
    )
    rows = list((await db_session.execute(select(AuditLog))).scalars())
    assert len(rows) == 3
    assert {row.action for row in rows} == {
        AuditAction.audit_prune_request,
        AuditAction.audit_prune_result,
    }
    assert len({row.resource for row in rows}) == 1
    assert all(
        row.actor_type == ActorType.worker and row.actor_id == "audit-retention" for row in rows
    )
    assert all(
        row.retention_class == RETENTION_SECURITY and row.format_version == 1 for row in rows
    )
    assert all(
        row.created_at.replace(tzinfo=datetime.UTC) == NOW
        and row.updated_at.replace(tzinfo=datetime.UTC) == NOW
        for row in rows
    )
    assert all(row.evidence_ids == [row.resource] for row in rows)
    assert any("Prune batch completed. deleted=1" in row.reason for row in rows)
    assert any("2026-07-20T12:00:00+00:00" in row.reason for row in rows)
    assert any("Prune completed. deleted=1" in row.reason for row in rows)


@pytest.mark.parametrize(
    "actor_type,actor_id",
    [
        (ActorType.user, "patient"),
        (ActorType.admin, "operator"),
        (ActorType.worker, "arbitrary"),
        (ActorType.system, "arbitrary"),
    ],
)
async def test_prune_rejects_patient_or_unverified_operator_principal(
    db_session, actor_type, actor_id
):
    from app.security.principal import Principal

    await _add(db_session, AuditAction.record_read, age_days=800)
    await db_session.commit()
    with pytest.raises(PermissionError, match="^audit_prune_authority_unavailable$"):
        await prune_audit_log(db_session, now=NOW, principal=Principal(actor_type, actor_id))
    assert await _count(db_session) == 1


@pytest.mark.parametrize("batch_size", [0, -1, 10001, True, 1.0])
async def test_prune_rejects_unbounded_batch_size(db_session, batch_size):
    with pytest.raises(ValueError, match="^invalid_audit_prune_batch_size$"):
        await prune_audit_log(db_session, now=NOW, batch_size=batch_size)
    assert await _count(db_session) == 0


async def test_prune_rejects_caller_owned_transaction(db_session):
    from app.models.instance_setting import InstanceSetting

    row = InstanceSetting(key="unrelated", value={})
    db_session.add(row)
    with pytest.raises(ValueError, match="^audit_prune_requires_dedicated_session$"):
        await prune_audit_log(db_session, now=NOW)
    assert row in db_session.new
    await db_session.rollback()


@pytest.mark.parametrize(
    "action,days",
    [
        (AuditAction.record_read, 90),
        (AuditAction.record_create, 365),
        (AuditAction.account_close, 730),
    ],
)
async def test_prune_strict_boundaries_each_class(db_session, monkeypatch, action, days):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    rows = [
        AuditLog(
            actor_type=ActorType.system,
            actor_id="seed",
            action=action,
            created_at=NOW - datetime.timedelta(days=days, microseconds=offset),
        )
        for offset in (1, 0, -1)
    ]
    db_session.add_all(rows)
    await set_setting(
        db_session, AUDIT_RETENTION_KEY, {"days": 1, "routine_days": 1, "security_days": 1}
    )
    await db_session.commit()
    ids = [row.id for row in rows]
    assert await prune_audit_log(db_session, now=NOW) == 1
    remaining = set(
        (await db_session.execute(select(AuditLog.id).where(AuditLog.id.in_(ids)))).scalars()
    )
    assert remaining == set(ids[1:])


@pytest.mark.parametrize("exempt", [False, True])
async def test_prune_zero_deletions_still_records_request_and_completion(db_session, exempt):
    await set_setting(
        db_session,
        AUDIT_RETENTION_KEY,
        {"routine_days": 0, "days": 0, "security_days": 0, "exempt_security": exempt},
    )
    await db_session.commit()
    assert await prune_audit_log(db_session, now=NOW) == 0
    rows = list((await db_session.execute(select(AuditLog))).scalars())
    assert len(rows) == 2
    assert all(
        "deleted=0 routine_cutoff=none standard_cutoff=none security_cutoff=none" in row.reason
        for row in rows
    )


async def test_prune_caps_total_work_per_run(db_session, monkeypatch):
    from app.services import audit_retention

    monkeypatch.setattr(audit_retention, "PRUNE_MAX_BATCHES", 2)
    for _ in range(5):
        await _add(db_session, AuditAction.record_read, age_days=91)
    await db_session.commit()
    assert await prune_audit_log(db_session, now=NOW, batch_size=2) == 4
    rows = list((await db_session.execute(select(AuditLog))).scalars())
    assert sum(row.action == AuditAction.record_read for row in rows) == 1
    assert (
        sum(row.reason.startswith("Prune batch completed. deleted=2") for row in rows if row.reason)
        == 2
    )
    assert (
        sum(row.reason.startswith("Prune completed. deleted=4") for row in rows if row.reason) == 1
    )


@pytest.mark.parametrize("failure", ["database", "cancelled", "unavailable"])
async def test_prune_failed_batch_is_atomic_and_keeps_prior_counts(
    db_session, monkeypatch, caplog, failure
):
    import asyncio
    import traceback

    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.dml import Delete

    from app.services.audit_retention import AuditPruneError

    for _ in range(3):
        await _add(db_session, AuditAction.record_read, age_days=91)
    await db_session.commit()
    real_execute, real_commit = db_session.execute, db_session.commit
    batches = 0
    failed = False

    async def fail_after_delete(statement, *args, **kwargs):
        nonlocal batches
        result = await real_execute(statement, *args, **kwargs)
        if isinstance(statement, Delete):
            batches += 1
        return result

    async def fail_second_batch_commit():
        nonlocal failed
        if batches == 2 and (not failed or failure == "unavailable"):
            failed = True
            if failure == "cancelled":
                raise asyncio.CancelledError
            raise DBAPIError(
                "PHI_SENTINEL SQL", {"secret": "PHI_SENTINEL"}, Exception("PHI_SENTINEL")
            )
        await real_commit()

    monkeypatch.setattr(db_session, "execute", fail_after_delete)
    monkeypatch.setattr(db_session, "commit", fail_second_batch_commit)
    expected = asyncio.CancelledError if failure == "cancelled" else AuditPruneError
    with pytest.raises(expected) as caught:
        await prune_audit_log(db_session, now=NOW, batch_size=1)
    assert "PHI_SENTINEL" not in "".join(traceback.format_exception(caught.value))
    assert "PHI_SENTINEL" not in caplog.text
    async with AsyncSession(db_session.bind) as observer:
        rows = list((await observer.execute(select(AuditLog))).scalars())
        assert sum(row.action == AuditAction.record_read for row in rows) == 2
        assert (
            sum((row.reason or "").startswith("Prune batch completed. deleted=1") for row in rows)
            == 1
        )
        assert not any((row.reason or "").startswith("Prune completed.") for row in rows)
        stopped = [
            row for row in rows if (row.reason or "").startswith("Prune stopped. deleted=1 ")
        ]
        assert len(stopped) == (failure != "unavailable")


async def test_prune_rolls_back_delete_when_batch_evidence_cannot_be_written(
    db_session, monkeypatch
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services import audit_retention

    await _add(db_session, AuditAction.record_read, age_days=91)
    await db_session.commit()
    original = audit_retention.record_audit

    async def reject_result(*args, **kwargs):
        if kwargs["details"].phase == "batch":
            raise ValueError("PHI_SENTINEL")
        return await original(*args, **kwargs)

    monkeypatch.setattr(audit_retention, "record_audit", reject_result)
    with pytest.raises(audit_retention.AuditPruneError, match="^audit_prune_retryable$"):
        await prune_audit_log(db_session, now=NOW)
    async with AsyncSession(db_session.bind) as observer:
        rows = list((await observer.execute(select(AuditLog))).scalars())
        assert sum(row.action == AuditAction.record_read for row in rows) == 1
        assert sum((row.reason or "").startswith("Prune stopped. deleted=0 ") for row in rows) == 1
        assert not any((row.reason or "").startswith("Prune batch completed.") for row in rows)


async def test_prune_naive_reference_refused_before_any_request(db_session):
    with pytest.raises(ValueError, match="^audit_retention_reference_requires_timezone$"):
        await prune_audit_log(db_session, now=NOW.replace(tzinfo=None))
    assert await _count(db_session) == 0


@pytest.mark.parametrize("failure", ["database", "cancelled"])
@pytest.mark.parametrize("phase,commit_number", [("request", 1), ("batch", 2), ("complete", 3)])
async def test_prune_lost_commit_acknowledgement_reconciles_durable_evidence(
    db_session, monkeypatch, failure, phase, commit_number
):
    import asyncio
    import traceback

    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.audit_retention import AuditPruneError

    await _add(db_session, AuditAction.record_read, age_days=91)
    await db_session.commit()
    real_commit = db_session.commit
    commits = 0

    async def lose_acknowledgement():
        nonlocal commits
        await real_commit()
        commits += 1
        if commits == commit_number:
            if failure == "cancelled":
                raise asyncio.CancelledError
            raise DBAPIError("PHI_SENTINEL SQL", {}, Exception("PHI_SENTINEL"))

    monkeypatch.setattr(db_session, "commit", lose_acknowledgement)
    expected = asyncio.CancelledError if failure == "cancelled" else AuditPruneError
    with pytest.raises(expected) as caught:
        await prune_audit_log(db_session, now=NOW, batch_size=1)
    assert "PHI_SENTINEL" not in "".join(traceback.format_exception(caught.value))
    async with AsyncSession(db_session.bind) as observer:
        rows = list((await observer.execute(select(AuditLog))).scalars())
        deleted = 0 if phase == "request" else 1
        assert sum(row.action == AuditAction.record_read for row in rows) == 1 - deleted
        assert (
            sum((row.reason or "").startswith("Prune batch completed. deleted=1 ") for row in rows)
            == deleted
        )
        stopped = [row for row in rows if (row.reason or "").startswith("Prune stopped.")]
        completed = [row for row in rows if (row.reason or "").startswith("Prune completed.")]
        if phase == "complete":
            assert len(completed) == 1 and not stopped
        else:
            assert not completed and len(stopped) == 1
            assert stopped[0].reason.startswith(f"Prune stopped. deleted={deleted} ")


async def test_sleep_repair_audit_uses_standard_retention(db_session):
    await _add(db_session, AuditAction.sleep_semantics_repair, age_days=400)
    await db_session.commit()
    row = (await db_session.scalars(select(AuditLog))).one()
    assert row.retention_class == RETENTION_STANDARD
    await db_session.commit()  # the bounded pruner needs a dedicated session
    assert await prune_audit_log(db_session, now=NOW) == 1
