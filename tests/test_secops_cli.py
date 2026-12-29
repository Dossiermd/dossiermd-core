"""The operator CLI: a shell reaches what the console reaches, and says no more than it must."""

from __future__ import annotations

import argparse
import asyncio
import json
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app import cli, db, secops_cli
from app.config import get_settings
from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import (
    SecopsAlert,
    SecopsBlock,
    SecopsEvent,
    SecopsMute,
    SecopsUnwrapHourly,
)
from app.models.user import User
from app.services.secops import deadman, flusher, mutes, pseudonym, queries, response, state
from app.services.secops.actors import CLI_ACTOR
from app.services.secops.constants import RESTORE_PAUSE_S, TICK_STALE_S
from app.services.secops.rediscovery import roll_up_unwraps
from app.services.secops.rules import RULE_BY_ID
from tests.secops_helpers import tick_now
from tests.test_auth_session_end import _register

OLDER_KEY = "0" * 16
DEVICE = "secops-cli-a"
IP = "203.0.113.9"
EMAIL = "person@example.com"
LIVE_RULE = "ato.credential_stuffing"
NO_SUCH_ID = "00000000-0000-4000-8000-000000000001"


async def run(*argv: str) -> None:
    args = cli.build_parser().parse_args(["secops", *argv])
    await secops_cli.COMMANDS[args.secops_command](args)


async def write_tick(at: datetime) -> None:
    async with db.SessionLocal() as session:
        await state.write_tick(session, {"last_tick_at": at.isoformat()})
        await session.commit()


async def audits(action: AuditAction) -> list[AuditLog]:
    async with db.SessionLocal() as session:
        return list(await session.scalars(select(AuditLog).where(AuditLog.action == action)))


async def only(model):
    async with db.SessionLocal() as session:
        return (await session.scalars(select(model))).one()


async def registered(client, email: str = EMAIL) -> UUID:
    await _register(client, email, DEVICE)
    async with db.SessionLocal() as session:
        return await session.scalar(select(User.id).where(User.email == email))


async def token(user_id: UUID, family_id: UUID, **fields) -> UUID:
    row = PersonalAccessToken(
        user_id=user_id,
        family_id=family_id,
        name="a token",
        token_hash=uuid4().hex + uuid4().hex,
        last_four="a1b2",
        scopes=["measurements:read"],
        **fields,
    )
    async with db.SessionLocal() as session:
        session.add(row)
        await session.commit()
    return row.id


def event(now: datetime, kind: str = "login.failed", **fields) -> SecopsEvent:
    return SecopsEvent(
        bucket=now.replace(minute=0, second=0, microsecond=0),
        dedupe_key=uuid4().bytes * 2,
        kind=kind,
        category="account",
        attrs={},
        count=fields.pop("count", 1),
        first_seen_at=now.replace(microsecond=0),
        last_seen_at=now,
        key_id=fields.pop("key_id", pseudonym.key_id()),
        **fields,
    )


def alert(now: datetime, entity_type: str, entity_key: str, **fields) -> SecopsAlert:
    rule = RULE_BY_ID[LIVE_RULE]
    return SecopsAlert(
        id=uuid4(),
        rule_id=rule.id,
        category=rule.category,
        severity=fields.pop("severity", "high"),
        mode="live",
        entity_type=entity_type,
        entity_key=entity_key,
        first_seen_at=now,
        last_seen_at=now,
        evidence={"observed": 1, "threshold": 1, "window_seconds": 60},
        key_id=fields.pop("key_id", pseudonym.key_id()),
        **fields,
    )


async def person_mute(entity_type: str, entity_key: str, **fields) -> None:
    async with db.SessionLocal() as session:
        row = await mutes.create_mute(
            session,
            mute_id=uuid4(),
            rule_id=LIVE_RULE,
            entity_type=entity_type,
            entity_key=entity_key,
            days=7,
            reason="known_test",
            admin_id=uuid4(),
            now=datetime.now(UTC),
        )
        for name, value in fields.items():
            setattr(row, name, value)
        await session.commit()


async def test_status_exits_nonzero_when_stale(client, secops_on, capsys):
    await write_tick(datetime.now(UTC) - timedelta(seconds=TICK_STALE_S + 60))

    with pytest.raises(SystemExit) as stopped:
        await run("status")

    assert stopped.value.code == 1
    assert "stale" in capsys.readouterr().out


async def test_status_exits_nonzero_when_no_tick_ever(client, secops_on, monkeypatch, capsys):
    monkeypatch.setattr(deadman, "PROCESS_STARTED", datetime.now(UTC))

    with pytest.raises(SystemExit) as stopped:
        await run("status")

    assert stopped.value.code == 1
    assert "never" in capsys.readouterr().out


async def test_status_is_zero_when_fresh_or_disabled(client, capsys, monkeypatch):
    await write_tick(datetime.now(UTC) - timedelta(seconds=30))
    monkeypatch.setattr(get_settings(), "secops_enabled", True)
    await run("status")
    assert "enabled: yes" in capsys.readouterr().out

    await write_tick(datetime.now(UTC) - timedelta(days=30))
    monkeypatch.setattr(get_settings(), "secops_enabled", False)
    await run("status")
    assert "enabled: no" in capsys.readouterr().out


async def test_status_json_has_no_identifiers(client, secops_on, capsys):
    now = datetime.now(UTC)
    await write_tick(now - timedelta(seconds=30))
    user_id = uuid4()
    network = bytes(range(32))
    async with db.SessionLocal() as session:
        session.add(alert(now, "account", str(user_id), severity="critical"))
        session.add(alert(now, "network", network.hex()))
        session.add(event(now, user_id=user_id, network_hash=network))
        await session.commit()

    await run("status", "--json")

    out = capsys.readouterr().out
    report = json.loads(out)
    assert set(report) == {
        "enabled",
        "tick_at",
        "tick_age_seconds",
        "tick_stale",
        "open_critical",
        "open_high",
        "sensors",
    }
    assert report["enabled"] is True and report["tick_stale"] is False
    assert (report["open_critical"], report["open_high"]) == (1, 1)
    assert {"id", "state", "since"} == set(report["sensors"][0])
    assert str(user_id) not in out
    assert network.hex() not in out
    assert network.hex()[:8] not in out


async def test_test_alert_creates_a_pending_critical(client, secops_on, capsys):
    await run("test-alert")

    row = await only(SecopsAlert)
    assert (row.rule_id, row.severity, row.mode, row.state) == (
        "secops.test",
        "critical",
        "live",
        "open",
    )
    assert (row.entity_type, row.entity_key) == ("instance", "instance")
    assert row.notify_state == "pending"
    assert row.first_seen_at.microsecond == 0
    assert row.key_id == pseudonym.key_id()
    assert row.evidence == {"observed": 1, "threshold": 1, "window_seconds": 0}
    [audit] = await audits(AuditAction.secops_test_alert)
    assert (audit.actor_type, audit.actor_id) == (ActorType.worker, "cli")
    assert (audit.resource, audit.reason) == (str(row.id), "cli")
    assert str(row.id) in capsys.readouterr().out


async def test_test_alert_takes_a_severity(client, secops_on):
    await run("test-alert", "--severity", "high")

    assert (await only(SecopsAlert)).severity == "high"


async def test_test_alert_opens_in_the_detail_view(client, secops_on):
    await run("test-alert")

    row = await only(SecopsAlert)
    async with db.SessionLocal() as session:
        detail = await queries.alert_detail(session, row.id, now=datetime.now(UTC))
    assert detail.title == "Test alert"
    assert detail.evidence.window_seconds == 0
    assert detail.notify_state == "pending"
    assert detail.model_dump_json()


async def test_a_second_test_alert_is_refused_while_the_first_is_open(client, secops_on, capsys):
    await run("test-alert")

    with pytest.raises(SystemExit) as stopped:
        await run("test-alert")

    assert stopped.value.code == 1
    assert "error: test_alert_active" in capsys.readouterr().err
    assert len(await audits(AuditAction.secops_test_alert)) == 1


@pytest.mark.parametrize(("level", "index"), [("network", 0), ("coarse", 1)])
async def test_block_by_ip_stores_only_the_hash(client, secops_on, capsys, level, index):
    await run("block", "--level", level, "--ip", IP, "--duration", "1h")

    row = await only(SecopsBlock)
    assert row.level == level
    assert row.network_hash == pseudonym.network_keys(IP)[index]
    assert row.created_by_admin_id is None
    expires_in = row.expires_at.replace(tzinfo=UTC) - row.created_at.replace(tzinfo=UTC)
    assert expires_in == timedelta(hours=1)
    [audit] = await audits(AuditAction.secops_block_create)
    assert (audit.actor_type, audit.actor_id) == (ActorType.worker, "cli")
    assert IP not in f"{audit.resource}{audit.reason}"
    captured = capsys.readouterr()
    assert IP not in captured.out + captured.err
    assert str(row.id) in captured.out


async def test_block_by_key_keeps_the_alert_evidence(client, secops_on):
    key = pseudonym.network_keys(IP)[0]
    evidence = alert(datetime.now(UTC), "network", key.hex())
    alert_id = evidence.id
    async with db.SessionLocal() as session:
        session.add(evidence)
        await session.commit()

    await run(
        "block",
        "--level",
        "network",
        "--network-key",
        key.hex(),
        "--duration",
        "24h",
        "--alert-id",
        str(alert_id),
    )

    row = await only(SecopsBlock)
    assert (row.network_hash, row.alert_id) == (key, alert_id)


async def test_block_refuses_an_alert_that_does_not_exist(client, secops_on, capsys):
    """The id is evidence on the record, and no foreign key stops a typo leaving it dangling."""
    with pytest.raises(SystemExit) as stopped:
        await run(
            "block",
            "--level",
            "network",
            "--ip",
            IP,
            "--duration",
            "1h",
            "--alert-id",
            NO_SUCH_ID,
        )

    assert stopped.value.code == 1
    assert "error: alert_not_found" in capsys.readouterr().err
    assert await audits(AuditAction.secops_block_create) == []
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(SecopsBlock)) == 0


@pytest.mark.parametrize(
    "selector",
    [
        (),
        ("--ip", IP, "--network-key", "ab" * 32),
        ("--network-key", "ab" * 31),
        ("--network-key", "zz" * 32),
    ],
)
async def test_block_needs_one_of_key_or_ip(client, secops_on, capsys, selector):
    with pytest.raises(SystemExit) as stopped:
        await run("block", "--level", "network", "--duration", "1h", *selector)

    assert stopped.value.code == 2
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(SecopsBlock)) == 0


async def test_block_refuses_an_address_it_cannot_read(client, secops_on, capsys):
    with pytest.raises(SystemExit) as stopped:
        await run("block", "--level", "network", "--ip", "not-an-address", "--duration", "1h")

    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert "error: invalid_ip" in captured.err
    assert "not-an-address" not in captured.out + captured.err


async def test_a_second_live_block_answers_its_refusal_code(client, secops_on, capsys):
    await run("block", "--level", "network", "--ip", IP, "--duration", "1h")

    with pytest.raises(SystemExit) as stopped:
        await run("block", "--level", "network", "--ip", IP, "--duration", "1h")

    assert stopped.value.code == 1
    assert "error: block_active" in capsys.readouterr().err


async def test_unblock(client, secops_on, capsys):
    await run("block", "--level", "network", "--ip", IP, "--duration", "1h")
    row = await only(SecopsBlock)

    await run("unblock", "--id", str(row.id))

    assert (await only(SecopsBlock)).lifted_at is not None
    [audit] = await audits(AuditAction.secops_block_lift)
    assert (audit.actor_type, audit.actor_id) == (ActorType.worker, "cli")

    with pytest.raises(SystemExit) as stopped:
        await run("unblock", "--id", str(row.id))
    assert stopped.value.code == 1
    assert "error: block_not_found" in capsys.readouterr().err


async def test_secure_account_by_email(client, secops_on, mail, monkeypatch, capsys):
    user_id = await registered(client)
    family, grant = uuid4(), uuid4()
    change = response.EmergencyChange(family, grant, "off", datetime(2026, 12, 1, tzinfo=UTC))
    after = AsyncMock(
        return_value=response.PlantedEnded(document_links=2, emergency_changes=(change,))
    )
    monkeypatch.setattr(response, "after_secure", after)
    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)

    await run("secure-account", "--email", f"  {EMAIL.upper()} ")

    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        assert user.password_hash.startswith("$argon2id$")
    [audit] = await audits(AuditAction.secops_account_secured)
    assert (audit.actor_type, audit.actor_id) == (ActorType.worker, "cli")
    assert (audit.resource, audit.reason) == (str(user_id), "cli")
    assert after.await_count == 1
    assert after.await_args.args[1].user_id == user_id
    await mail.flush()
    assert [m["subject"] for m in mail.to(EMAIL)][-1] == response.SECURED_SUBJECT
    captured = capsys.readouterr()
    assert EMAIL not in captured.out + captured.err
    assert str(user_id) in captured.out
    assert "notice: sent" in captured.out
    assert "also ended: 2 document_links\n" in captured.out
    assert (
        f"left in place: emergency access {grant} of family {family}, set up by another admin, "
        "changed 2026-12-01T00:00:00+00:00, now off"
    ) in captured.out


async def test_a_failed_planted_step_sends_the_partial_notice(
    client, secops_on, mail, monkeypatch, capsys
):
    """The patient must not be told their links ended when that step rolled back."""
    await registered(client)
    failed = response.PlantedEnded(failed=True, emergency_changes=None)
    monkeypatch.setattr(response, "after_secure", AsyncMock(return_value=failed))
    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)

    await run("secure-account", "--email", EMAIL)

    await mail.flush()
    [body] = [m["text"] for m in mail.to(EMAIL)][-1:]
    assert body == response.SECURED_PARTIAL_TEXT
    out = capsys.readouterr().out
    assert "warning: some links" in out and "warning: could not list emergency access" in out


async def test_secure_account_by_user_id_finds_the_same_account(client, secops_on, monkeypatch):
    user_id = await registered(client)
    monkeypatch.setattr(response, "after_secure", AsyncMock(return_value=response.PlantedEnded()))

    await run("secure-account", "--user-id", str(user_id))

    assert len(await audits(AuditAction.secops_account_secured)) == 1


@pytest.mark.parametrize("selector", [("--email", "nobody@example.com"), ("--user-id", NO_SUCH_ID)])
async def test_secure_account_of_nobody_is_refused(client, secops_on, capsys, selector):
    with pytest.raises(SystemExit) as stopped:
        await run("secure-account", *selector)

    assert stopped.value.code == 1
    assert "error: account_not_found" in capsys.readouterr().err
    assert await audits(AuditAction.secops_account_secured) == []


async def test_secure_account_survives_a_lost_link_store(client, secops_on, monkeypatch, capsys):
    """`after_secure` swallows the outage: the epoch comparison stays authoritative."""
    user_id = await registered(client)
    monkeypatch.setattr(get_settings(), "redis_url", "redis://127.0.0.1:1/0")

    await run("secure-account", "--user-id", str(user_id))

    assert str(user_id) in capsys.readouterr().out
    assert len(await audits(AuditAction.secops_account_secured)) == 1


async def test_a_spawned_notice_finishes_before_the_command_returns(
    client, secops_on, monkeypatch, capsys
):
    """`asyncio.run` cancels whatever the command leaves running, and that loses the mail."""
    user_id = await registered(client)
    monkeypatch.setattr(response, "after_secure", AsyncMock(return_value=response.PlantedEnded()))
    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)
    monkeypatch.setattr(response, "EMAIL_WAIT_S", 0.01)
    delivered = []

    async def slow(intent, subject, text):
        await asyncio.sleep(0.1)
        delivered.append(subject)
        return "sent"

    monkeypatch.setattr(response, "send_email", slow)

    await run("secure-account", "--user-id", str(user_id))

    assert delivered == [response.SECURED_SUBJECT]
    captured = capsys.readouterr()
    assert "notice: unconfirmed" in captured.out
    assert "notice: pending" not in captured.out
    assert "check delivery" in captured.err


async def test_a_notice_that_fails_after_the_wait_does_not_read_as_in_progress(
    client, secops_on, monkeypatch, capsys
):
    """Nothing is pending once the command ends, so `pending` would hide a refused send."""
    user_id = await registered(client)
    monkeypatch.setattr(response, "after_secure", AsyncMock(return_value=response.PlantedEnded()))
    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)
    monkeypatch.setattr(response, "EMAIL_WAIT_S", 0.01)

    async def refused(intent, subject, text):
        await asyncio.sleep(0.1)
        return "failed"

    monkeypatch.setattr(response, "send_email", refused)

    await run("secure-account", "--user-id", str(user_id))

    assert "notice: unconfirmed" in capsys.readouterr().out


async def test_revoke_token(client, secops_on, mail, monkeypatch, capsys):
    registration = await _register(client, EMAIL, DEVICE)
    user_id = await registered_id(EMAIL)
    family_id = await first_family(client, registration)
    token_id = await token(user_id, family_id)
    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)

    await run("revoke-token", "--token-id", str(token_id))

    async with db.SessionLocal() as session:
        row = await session.get(PersonalAccessToken, token_id)
        assert row.revoked_at is not None
    [audit] = await audits(AuditAction.api_token_revoke)
    assert (audit.actor_type, audit.actor_id) == (ActorType.worker, "cli")
    await mail.flush()
    assert [m["subject"] for m in mail.to(EMAIL)][-1] == response.TOKEN_REVOKED_SUBJECT
    captured = capsys.readouterr()
    assert EMAIL not in captured.out + captured.err
    assert "notice: sent" in captured.out

    with pytest.raises(SystemExit) as stopped:
        await run("revoke-token", "--token-id", str(token_id))
    assert stopped.value.code == 1
    assert "error: token_already_revoked" in capsys.readouterr().err


async def test_revoke_token_refuses_an_expired_token(client, secops_on, mail, monkeypatch, capsys):
    registration = await _register(client, EMAIL, DEVICE)
    user_id = await registered_id(EMAIL)
    family_id = await first_family(client, registration)
    token_id = await token(user_id, family_id, expires_at=datetime.now(UTC) - timedelta(hours=1))
    monkeypatch.setattr(response, "email_delivery_configured", lambda: True)

    with pytest.raises(SystemExit) as stopped:
        await run("revoke-token", "--token-id", str(token_id))

    assert stopped.value.code == 1
    assert "error: token_expired" in capsys.readouterr().err
    async with db.SessionLocal() as session:
        assert (await session.get(PersonalAccessToken, token_id)).revoked_at is None
    assert await audits(AuditAction.api_token_revoke) == []
    await mail.flush()
    assert all(m["subject"] != response.TOKEN_REVOKED_SUBJECT for m in mail.to(EMAIL))


async def registered_id(email: str) -> UUID:
    async with db.SessionLocal() as session:
        return await session.scalar(select(User.id).where(User.email == email))


async def first_family(client, registration: dict) -> UUID:
    headers = {"Authorization": f"Bearer {registration['access_token']}"}
    return UUID((await client.get("/me", headers=headers)).json()["units"][0]["id"])


async def test_subject_report_has_counts_only(client, tmp_path: Path, capsys):
    registration = await _register(client, EMAIL, DEVICE)
    user_id = await registered_id(EMAIL)
    family_id = await first_family(client, registration)
    token_id = await token(user_id, family_id)
    november = datetime(2026, 11, 3, 9, tzinfo=UTC)
    october = datetime(2026, 10, 3, 9, tzinfo=UTC)
    subject = pseudonym.subject_hash(EMAIL)
    token_key = pseudonym.token_hash(str(token_id)).hex()
    network = pseudonym.network_keys(IP)[0]
    async with db.SessionLocal() as session:
        session.add(event(november, user_id=user_id, count=3, network_hash=network))
        session.add(
            event(november.replace(hour=11), user_id=user_id, count=2, network_hash=network)
        )
        session.add(event(october, user_id=user_id))
        session.add(event(november, "reset.requested", subject_hash=subject))
        session.add(event(november, user_id=uuid4(), count=50))
        session.add(event(november, subject_hash=pseudonym.subject_hash("other@example.com")))
        session.add(alert(november, "account", str(user_id)))
        session.add(alert(november, "subject", subject.hex()))
        session.add(alert(november, "token", token_key))
        session.add(alert(november, "account", str(uuid4())))
        session.add(alert(november, "network", network.hex()))
        await session.commit()
    out = tmp_path / "report.json"

    await run("subject-report", "--email", EMAIL, "--out", str(out))

    text = out.read_text()
    report = json.loads(text)
    assert report["alerts"] == 3
    assert report["events"] == [
        {"month": "2026-10", "kind": "login.failed", "count": 1},
        {"month": "2026-11", "kind": "login.failed", "count": 5},
        {"month": "2026-11", "kind": "reset.requested", "count": 1},
    ]
    assert set(report) == {
        "generated_at",
        "events",
        "alerts",
        "unwrap_rows",
        "mutes",
        "rows_under_older_keys",
    }
    assert (report["unwrap_rows"], report["mutes"], report["rows_under_older_keys"]) == (0, 0, 0)
    for secret in (EMAIL, str(user_id), subject.hex(), network.hex(), token_key, IP):
        assert secret not in text
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    captured = capsys.readouterr()
    assert EMAIL not in captured.out + captured.err


async def test_subject_report_is_audited_as_the_cli(client, tmp_path: Path):
    await _register(client, EMAIL, DEVICE)
    user_id = await registered_id(EMAIL)

    await run("subject-report", "--email", EMAIL, "--out", str(tmp_path / "report.json"))

    [audit] = await audits(AuditAction.secops_entity_view)
    assert (audit.actor_type, audit.actor_id) == (ActorType.worker, "cli")
    assert audit.reason == "lookup_legal_request"
    assert audit.resource == str(user_id)
    assert audit.family_id is None


async def test_subject_report_for_no_account_records_no_address(client, tmp_path: Path):
    await run("subject-report", "--email", EMAIL, "--out", str(tmp_path / "report.json"))

    [audit] = await audits(AuditAction.secops_entity_view)
    assert audit.resource is None
    assert audit.evidence_ids == []
    assert audit.reason == "lookup_legal_request"


async def test_subject_report_lands_its_audit_before_the_file(client, tmp_path: Path, monkeypatch):
    def lost(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(secops_cli, "_write_private", lost)

    with pytest.raises(OSError, match="disk full"):
        await run("subject-report", "--email", EMAIL, "--out", str(tmp_path / "report.json"))

    assert len(await audits(AuditAction.secops_entity_view)) == 1


async def test_subject_report_by_user_id_reaches_the_address_too(client, tmp_path: Path):
    user_id = await registered(client)
    now = datetime(2026, 11, 3, 9, tzinfo=UTC)
    async with db.SessionLocal() as session:
        session.add(event(now, subject_hash=pseudonym.subject_hash(EMAIL)))
        await session.commit()
    out = tmp_path / "report.json"

    await run("subject-report", "--user-id", str(user_id), "--out", str(out))

    assert json.loads(out.read_text())["events"] == [
        {"month": "2026-11", "kind": "login.failed", "count": 1}
    ]


async def test_subject_report_for_an_address_with_no_account(client, tmp_path: Path):
    now = datetime(2026, 11, 3, 9, tzinfo=UTC)
    subject = pseudonym.subject_hash("no-account@example.com")
    async with db.SessionLocal() as session:
        session.add(event(now, subject_hash=subject))
        await session.commit()
    out = tmp_path / "report.json"

    await run("subject-report", "--email", "No-Account@example.com", "--out", str(out))

    assert json.loads(out.read_text())["events"][0]["count"] == 1


async def test_subject_report_counts_unwraps_and_mutes(client, tmp_path: Path):
    """Erasure treats both as this person's data, so a report that skips them undercounts."""
    registration = await _register(client, EMAIL, DEVICE)
    user_id = await registered_id(EMAIL)
    family_id = await first_family(client, registration)
    token_id = await token(user_id, family_id)
    hour = datetime(2026, 11, 3, 9, tzinfo=UTC)
    async with db.SessionLocal() as session:
        for at, actor_type, actor_id in (
            (hour, "user", str(user_id)),
            (hour + timedelta(hours=1), "user", str(user_id)),
            (hour, "user", str(uuid4())),
            (hour, "worker", str(user_id)),
        ):
            session.add(
                SecopsUnwrapHourly(
                    hour=at, actor_type=actor_type, actor_id=actor_id, scope_ref="none", requests=4
                )
            )
            await session.flush()
        await session.commit()
    await person_mute("account", str(user_id))
    await person_mute("subject", pseudonym.subject_hash(EMAIL).hex())
    await person_mute("token", pseudonym.token_hash(str(token_id)).hex())
    await person_mute("account", str(user_id), ended_at=datetime.now(UTC), end_reason="lifted")
    await person_mute("account", str(uuid4()))
    await person_mute("network", pseudonym.network_keys(IP)[0].hex())
    out = tmp_path / "report.json"

    await run("subject-report", "--email", EMAIL, "--out", str(out))

    report = json.loads(out.read_text())
    assert report["unwrap_rows"] == 2
    assert report["mutes"] == 4


async def test_subject_report_says_what_an_older_key_hides(client, tmp_path: Path):
    """A rotated `DM_JWT_SECRET` changes every hash, so an empty report must not read as nothing."""
    user_id = await registered(client)
    now = datetime(2026, 11, 3, 9, tzinfo=UTC)
    async with db.SessionLocal() as session:
        session.add(event(now, subject_hash=bytes(32), key_id=OLDER_KEY))
        session.add(event(now, user_id=user_id, count=2, key_id=OLDER_KEY))
        session.add(event(now, subject_hash=pseudonym.subject_hash("other@example.com")))
        session.add(alert(now, "subject", "ab" * 32, key_id=OLDER_KEY))
        session.add(alert(now, "token", "cd" * 32, key_id=OLDER_KEY))
        session.add(alert(now, "network", "ef" * 32, key_id=OLDER_KEY))
        await session.commit()
    await person_mute("subject", "ab" * 32, key_id=OLDER_KEY)
    out = tmp_path / "report.json"

    await run("subject-report", "--email", EMAIL, "--out", str(out))

    report = json.loads(out.read_text())
    assert report["events"] == [{"month": "2026-11", "kind": "login.failed", "count": 2}]
    assert report["rows_under_older_keys"] == 4


@pytest.mark.parametrize("blank", ["", "   "])
async def test_subject_report_refuses_a_blank_address(client, tmp_path: Path, capsys, blank):
    """An unset `$ADDR` must not file the whole table as one person's answer."""
    now = datetime(2026, 11, 3, 9, tzinfo=UTC)
    async with db.SessionLocal() as session:
        session.add(event(now, user_id=uuid4(), count=50))
        session.add(alert(now, "account", str(uuid4())))
        await session.commit()
    out = tmp_path / "report.json"

    with pytest.raises(SystemExit) as stopped:
        await run("subject-report", "--email", blank, "--out", str(out))

    assert stopped.value.code == 1
    assert "error: invalid_email" in capsys.readouterr().err
    assert not out.exists()
    assert await audits(AuditAction.secops_entity_view) == []


async def test_subject_report_refuses_an_existing_file(client, tmp_path: Path, capsys):
    """An existing file keeps its mode, so writing into it would break the 0600 promise."""
    out = tmp_path / "report.json"
    out.write_text("kept")
    out.chmod(0o644)

    with pytest.raises(SystemExit) as stopped:
        await run("subject-report", "--email", EMAIL, "--out", str(out))

    assert stopped.value.code == 1
    assert "error: out_exists" in capsys.readouterr().err
    assert out.read_text() == "kept"
    assert stat.S_IMODE(out.stat().st_mode) == 0o644
    assert await audits(AuditAction.secops_entity_view) == []


async def test_after_restore_pauses_and_lists(client, secops_on, capsys):
    now = datetime.now(UTC)
    snapshot = now - timedelta(hours=3)
    await write_tick(snapshot)
    await run("block", "--level", "network", "--ip", IP, "--duration", "7d")
    block = await only(SecopsBlock)
    mute_id = uuid4()
    async with db.SessionLocal() as session:
        await mutes.create_mute(
            session,
            mute_id=mute_id,
            rule_id=LIVE_RULE,
            entity_type=None,
            entity_key=None,
            days=7,
            reason="planned_maintenance",
            admin_id=uuid4(),
            now=now,
        )
        await session.commit()
    capsys.readouterr()

    await run("after-restore")

    async with db.SessionLocal() as session:
        restore = await state.read_restore(session)
    restored_at = datetime.fromisoformat(restore["restored_at"])
    paused_until = datetime.fromisoformat(restore["paused_until"])
    assert paused_until - restored_at == timedelta(seconds=RESTORE_PAUSE_S) == timedelta(minutes=60)
    [audit] = await audits(AuditAction.secops_after_restore)
    assert (audit.actor_type, audit.actor_id, audit.reason) == (ActorType.worker, "cli", "marked")
    assert audit.resource is None
    out = capsys.readouterr().out
    assert snapshot.isoformat() in out
    assert str(block.id) in out
    assert str(mute_id) in out
    assert LIVE_RULE in out

    await tick_now()

    async with db.SessionLocal() as session:
        kinds = await session.scalars(
            select(SecopsEvent.kind).where(SecopsEvent.kind == "audit.secops_after_restore")
        )
        assert list(kinds) == ["audit.secops_after_restore"]
        listed = await queries.list_events(
            session,
            hours=24,
            kind="audit.secops_after_restore",
            category=None,
            route_class=None,
            limit=10,
            offset=0,
            now=datetime.now(UTC) + timedelta(seconds=60),
        )
    assert [item.kind for item in listed.items] == ["audit.secops_after_restore"]


async def test_after_restore_says_when_no_snapshot_time_is_known(client, secops_on, capsys):
    await run("after-restore")

    assert "snapshot: unknown" in capsys.readouterr().out


async def test_after_restore_works_while_disabled(client, capsys):
    """It is a step in the restore runbooks, which a disabled install follows too."""
    await run("after-restore")

    assert len(await audits(AuditAction.secops_after_restore)) == 1


@pytest.mark.parametrize(
    "argv",
    [
        ("test-alert",),
        ("block", "--level", "network", "--ip", IP, "--duration", "1h"),
        ("unblock", "--id", NO_SUCH_ID),
        ("secure-account", "--email", EMAIL),
        ("revoke-token", "--token-id", NO_SUCH_ID),
    ],
)
async def test_every_console_action_refuses_while_disabled(client, capsys, argv):
    """A block made here would refuse nobody, and a test alert would mail on some later enable."""
    with pytest.raises(SystemExit) as stopped:
        await run(*argv)

    assert stopped.value.code == 1
    assert "error: secops_disabled" in capsys.readouterr().err
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(SecopsAlert)) == 0
        assert await session.scalar(select(func.count()).select_from(SecopsBlock)) == 0
        assert await session.scalar(select(func.count()).select_from(SecopsMute)) == 0


def test_main_flushes_on_exit(monkeypatch, capsys):
    sync_flush = Mock()
    monkeypatch.setattr(flusher, "sync_flush", sync_flush)

    cli.main(["gen-key"])
    assert sync_flush.call_count == 1

    def boom(_args: argparse.Namespace) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(cli, "_gen_key", boom)
    with pytest.raises(RuntimeError):
        cli.main(["gen-key"])
    assert sync_flush.call_count == 2


def test_main_flushes_on_a_nonzero_status(monkeypatch):
    sync_flush = Mock()
    monkeypatch.setattr(flusher, "sync_flush", sync_flush)

    async def stale(_args: argparse.Namespace) -> None:
        raise SystemExit(1)

    monkeypatch.setitem(secops_cli.COMMANDS, "status", stale)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["secops", "status"])

    assert stopped.value.code == 1
    assert sync_flush.call_count == 1


def test_main_prints_no_exception_text(monkeypatch, capsys):
    """A driver error names its SQL parameters, and `--email` puts an address there."""

    async def fails(_args: argparse.Namespace) -> None:
        raise RuntimeError(EMAIL)

    monkeypatch.setattr(flusher, "sync_flush", Mock())
    monkeypatch.setitem(secops_cli.COMMANDS, "secure-account", fails)

    with pytest.raises(SystemExit) as stopped:
        cli.main(["secops", "secure-account", "--email", EMAIL])

    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert EMAIL not in captured.out + captured.err
    assert "RuntimeError" in captured.err


async def test_cli_unwrap_attribution(client, secops_on, monkeypatch, capsys):
    """`insider.cli_unwrap` keys on this actor, so a CLI export must audit as it."""
    assert (CLI_ACTOR.actor_type, CLI_ACTOR.actor_id) == (ActorType.worker, "cli")
    assert cli._OPERATOR.actor_type is ActorType.worker and cli._OPERATOR.actor_id == "cli"
    registration = await _register(client, EMAIL, DEVICE)
    family_id = await first_family(client, registration)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)

    await cli._export(
        argparse.Namespace(
            family=str(family_id),
            format="json",
            out=None,
            recovery_code=registration["recovery_code"],
        )
    )

    [unwrap] = [row for row in await audits(AuditAction.key_unwrap) if row.actor_id == "cli"]
    assert unwrap.actor_type is ActorType.worker
    async with db.SessionLocal() as session:
        await roll_up_unwraps(session, datetime.now(UTC))
        rows = await session.scalars(
            select(SecopsUnwrapHourly).where(SecopsUnwrapHourly.actor_id == "cli")
        )
        assert [row.actor_type for row in rows] == [ActorType.worker.value]
