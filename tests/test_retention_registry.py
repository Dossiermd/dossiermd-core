"""Retention coverage and real database effects at each approved retention boundary."""

from __future__ import annotations

import datetime
import re
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db
from app.models import Base
from app.models.device import UserDevice
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.family import Family, Invitation, InvitationStatus
from app.models.user import User

_PII = re.compile(r"(^|_)(user_id|email|ip|user_agent)$|^contact_")
NOW = datetime.datetime(2026, 10, 4, 12, tzinfo=datetime.UTC)


def test_every_personal_table_outside_families_has_a_rule():
    """Drift test 5: every flagged table needs a written retention decision."""
    from app.services.retention import RETENTION_RULES

    missing = []
    for table in Base.metadata.tables.values():
        fam = table.c.get("family_id")
        if fam is not None and not fam.nullable:
            continue
        if any(_PII.search(c.name) for c in table.c) and table.name not in RETENTION_RULES:
            missing.append(table.name)
    assert not missing, f"tables with personal columns and no retention rule: {sorted(missing)}"
    assert all(rule.reason for rule in RETENTION_RULES.values())


def test_authentication_state_has_explicit_account_retention_decisions():
    from app.services.retention import RETENTION_RULES

    expected = {
        "auth_sessions": "with_login",
        "totp_used_steps": "with_login",
        "refresh_credentials": "existing",
        "browser_auth_contexts": "existing",
        "legacy_refresh_exchanges": "existing",
        "sse_tickets": "existing",
    }
    for name, action in expected.items():
        assert name in RETENTION_RULES, name
        assert RETENTION_RULES[name].action == action
        assert RETENTION_RULES[name].reason


async def test_account_styles_follow_login_retention_and_keep_legacy_defaults(
    db_session, sweep_sessions
):
    from app.services.retention import RETENTION_RULES, run_retention_sweep

    user = await _user(db_session)
    assert (user.date_style, user.time_style) == (None, None)
    assert RETENTION_RULES["users"].action == "with_login"
    user.date_style, user.time_style = "long", "h12"
    await db_session.commit()
    await run_retention_sweep(now=NOW)
    await db_session.refresh(user)
    assert (user.date_style, user.time_style) == ("long", "h12")


@pytest.fixture
def sweep_sessions(db_session, monkeypatch):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", factory)
    return factory


def _ago(days):
    return NOW - datetime.timedelta(days=days)


async def _user(session):
    user = User(email="retention@example.test", password_hash="unused", display_name="Test")
    session.add(user)
    await session.flush()
    return user


async def _families(session, count=1):
    rows = [Family(name=f"Test {i}") for i in range(count)]
    session.add_all(rows)
    await session.flush()
    return rows


async def _ids(session, model):
    return set((await session.execute(select(model.id))).scalars())


async def test_revoked_devices_use_revocation_time(db_session, sweep_sessions):
    from app.services.retention import run_retention_sweep

    user = await _user(db_session)
    rows = [
        UserDevice(
            user_id=user.id,
            client_device_id=f"device_{i}",
            last_seen_at=_ago(100),
            created_at=_ago(100),
            revoked_at=revoked,
        )
        for i, revoked in enumerate((_ago(31), _ago(30), _ago(29), None))
    ]
    db_session.add_all(rows)
    await db_session.commit()

    counts = await run_retention_sweep(now=NOW)
    assert counts["user_devices"] == 1
    assert await _ids(db_session, UserDevice) == {row.id for row in rows[1:]}
    assert await _ids(db_session, User) == {user.id}


@pytest.mark.parametrize("transport", ["native", "browser"])
@pytest.mark.parametrize("first", ["sessions", "devices"])
async def test_device_rule_respects_session_retention(
    sweep_sessions, monkeypatch, transport, first
):
    from types import SimpleNamespace

    from tests.test_session_retention_pg import (
        test_device_sweep_cannot_cascade_retained_session_evidence,
    )

    await test_device_sweep_cannot_cascade_retained_session_evidence(
        SimpleNamespace(observer=sweep_sessions), monkeypatch, transport, first
    )


@pytest.mark.parametrize("status", list(InvitationStatus))
async def test_invitations_expire_from_the_terminal_event(db_session, sweep_sessions, status):
    from app.services.retention import run_retention_sweep

    user = await _user(db_session)
    (family,) = await _families(db_session)
    rows = [
        Invitation(
            family_id=family.id,
            invited_by_user_id=user.id,
            email="invited@example.test",
            token=uuid.uuid4().hex,
            status=status,
            created_at=_ago(100),
            # Pending expires from expires_at, even if updated_at is recent.
            # Accepted/revoked expires from updated_at, even if expires_at is old.
            expires_at=_ago(age) if status == InvitationStatus.pending else _ago(90),
            updated_at=NOW if status == InvitationStatus.pending else _ago(age),
        )
        for age in (31, 30, 29, -30)
    ]
    db_session.add_all(rows)
    await db_session.commit()

    counts = await run_retention_sweep(now=NOW)
    assert counts["invitations"] == 1
    assert await _ids(db_session, Invitation) == {row.id for row in rows[1:]}


async def test_only_completed_side_effects_expire_and_requests_are_kept(db_session, sweep_sessions):
    from app.services.retention import run_retention_sweep

    request = ErasureRequest(
        scope="login",
        requested_via="self",
        target_user_id=uuid.uuid4(),
        accepted_at=_ago(500),
        next_attempt_at=NOW,
    )
    db_session.add(request)
    await db_session.flush()
    rows = [
        ErasureSideEffect(
            request_id=request.id,
            kind="notice",
            completed_at=completed,
            next_attempt_at=NOW,
            created_at=_ago(100),
        )
        for completed in (_ago(31), _ago(30), _ago(29), None)
    ]
    db_session.add_all(rows)
    await db_session.commit()

    assert (await run_retention_sweep(now=NOW))["erasure_side_effects"] == 1
    assert await _ids(db_session, ErasureSideEffect) == {row.id for row in rows[1:]}
    assert await _ids(db_session, ErasureRequest) == {request.id}


async def test_email_codes_go_a_day_after_use_or_expiry(db_session, sweep_sessions):
    from app.models.email_challenge import EmailChallenge
    from app.services import email_verification as ev
    from app.services.retention import run_retention_sweep

    hours = {
        "live": (None, -1),
        "just used": (1, 100),
        "used": (25, -1),
        "just expired": (None, 23),
        "expired": (None, 25),
    }
    rows = {}
    for name, (used, expired) in hours.items():
        issued = await ev.issue_challenge(
            db_session,
            purpose=ev.ChallengePurpose.signup,
            email=f"{name.replace(' ', '-')}@example.com",
        )
        row = issued.challenge
        if used is not None:
            ev.consume(row)
            assert row.payload is None
            row.consumed_at = NOW - datetime.timedelta(hours=used)
        row.expires_at = NOW - datetime.timedelta(hours=expired)
        rows[name] = row.id
    await db_session.commit()

    assert (await run_retention_sweep(now=NOW))["email_challenges"] == 2
    kept = await _ids(db_session, EmailChallenge)
    assert kept == {rows["live"], rows["just used"], rows["just expired"]}


async def test_metric_snapshots_go_after_ninety_days(db_session, sweep_sessions):
    from app.models.metric_snapshot import MetricSnapshot
    from app.services.retention import run_retention_sweep

    rows = [
        MetricSnapshot(role="api", payload={}, captured_at=captured)
        for captured in (_ago(91), _ago(90), _ago(1))
    ]
    db_session.add_all(rows)
    await db_session.commit()

    assert (await run_retention_sweep(now=NOW))["metric_snapshots"] == 1
    assert await _ids(db_session, MetricSnapshot) == {row.id for row in rows[1:]}


async def test_a_failing_table_fails_the_job_but_never_stops_the_others(
    db_session, sweep_sessions, monkeypatch, caplog
):
    from sqlalchemy import text

    from app.models.metric_snapshot import MetricSnapshot
    from app.services import retention

    rules = retention.RETENTION_RULES
    broken = retention.dataclasses.replace(
        rules["user_devices"], where=lambda t: text("no_such_column = 'private value'")
    )
    # The broken table runs first; the snapshot rule follows it.
    monkeypatch.setattr(
        retention,
        "RETENTION_RULES",
        {"user_devices": broken, "metric_snapshots": rules["metric_snapshots"]},
    )
    db_session.add(MetricSnapshot(role="api", payload={}, captured_at=_ago(91)))
    await db_session.commit()

    with pytest.raises(RuntimeError, match="retention sweep failed for user_devices"):
        await retention.run_retention_sweep(now=NOW)
    assert await _ids(db_session, MetricSnapshot) == set()
    assert "private value" not in caplog.text


def test_daily_worker_cron_schedules_the_retention_sweep():
    from app.worker.main import WorkerSettings

    jobs = [job for job in WorkerSettings.cron_jobs if job.coroutine.__name__ == "retention_sweep"]
    assert len(jobs) == 1
    assert (jobs[0].hour, jobs[0].minute) == (4, 50)


def test_removed_wearable_cleanup_has_no_retention_rule():
    from app.services.retention import RETENTION_RULES

    assert "openwearables_cleanup" not in RETENTION_RULES


def test_actor_and_repair_checkpoint_retention_classification():
    from app.services.retention import RETENTION_RULES

    table = Base.metadata.tables["integrations"]
    assert table.c.family_id.nullable is False
    assert {(fk.target_fullname, fk.ondelete) for fk in table.c.family_id.foreign_keys} == {
        ("families.id", "CASCADE")
    }
    assert table.c.connected_by_user_id.nullable is True
    assert {
        (fk.target_fullname, fk.ondelete) for fk in table.c.connected_by_user_id.foreign_keys
    } == {("users.id", "SET NULL")}
    for name in ("integrations", "instance_settings"):
        assert RETENTION_RULES[name].action == "kept"
        assert RETENTION_RULES[name].window_days is None
        assert RETENTION_RULES[name].reason


def test_assistant_operational_retention_classification():
    from app.services.retention import RETENTION_RULES

    for name in ("assistant_threads", "assistant_thread_subjects", "assistant_thread_sources"):
        assert name in RETENTION_RULES, name
        assert RETENTION_RULES[name].action == "existing"
        assert RETENTION_RULES[name].window_days is None
        assert RETENTION_RULES[name].reason
    for name in ("assistant_thread_subjects", "assistant_thread_sources"):
        table = Base.metadata.tables[name]
        for column, target in (("family_id", "families.id"), ("thread_id", "assistant_threads.id")):
            assert table.c[column].nullable is False
            assert {(fk.target_fullname, fk.ondelete) for fk in table.c[column].foreign_keys} == {
                (target, "CASCADE")
            }
        assert not table.c.member_id.foreign_keys
    subjects = Base.metadata.tables["assistant_thread_subjects"]
    sources = Base.metadata.tables["assistant_thread_sources"]
    assert subjects.c.member_id.nullable is False
    assert sources.c.member_id.nullable is True
    assert sources.c.source_kind.nullable is False
    assert sources.c.source_id.nullable is False
    assert not sources.c.source_id.foreign_keys
    complete = Base.metadata.tables["assistant_threads"].c.provenance_complete
    assert complete.nullable is False
    assert complete.default.arg is False


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["pending", "complete"])
async def test_retention_keeps_actor_and_all_authority_checkpoints(
    db_session, sweep_sessions, state
):
    from app.models.family import FamilyMember
    from app.models.instance_setting import InstanceSetting
    from app.models.integration import Integration
    from app.services.retention import run_retention_sweep

    user = await _user(db_session)
    family = (await _families(db_session))[0]
    member = FamilyMember(family_id=family.id, display_name="Managed synthetic person")
    db_session.add(member)
    await db_session.flush()
    row = Integration(
        family_id=family.id,
        member_id=member.id,
        connected_by_user_id=user.id,
        provider="oura",
        credentials_ciphertext=b"synthetic-test-only",
    )
    value = dict(state=state, stage="connections", cursor=None, scanned=3, invalidated=2)
    db_session.add(row)
    keys = (
        "authority_repair_actors_v1",
        "authority_repair_bridges_v1",
        "authority_repair_assistant_v1",
    )
    for key in keys:
        db_session.add(InstanceSetting(key=key, value=dict(value)))
    await db_session.commit()
    await run_retention_sweep(now=datetime.datetime(2028, 11, 1, 12, tzinfo=datetime.UTC))
    await db_session.refresh(row)
    assert row.connected_by_user_id == user.id
    for key in keys:
        assert (await db_session.get(InstanceSetting, key, populate_existing=True)).value == value


@pytest.mark.asyncio
async def test_retention_keeps_dependency_unions_until_explicit_thread_person_family_deletion(
    db_session, sweep_sessions
):
    from sqlalchemy import delete

    from app.models.assistant import (
        AssistantMessage,
        AssistantThread,
        AssistantThreadSource,
        AssistantThreadSubject,
    )
    from app.models.family import FamilyMember
    from app.models.record import MedicalRecord, RecordType
    from app.services.erasure.sweep import sweep_family, sweep_person
    from app.services.retention import run_retention_sweep

    user = await _user(db_session)
    family, other_family = await _families(db_session, 2)
    members = [
        FamilyMember(family_id=fid, display_name="Synthetic subject")
        for fid in (family.id, family.id, other_family.id)
    ]
    db_session.add_all(members)
    await db_session.flush()
    originals = [
        MedicalRecord(
            family_id=member.family_id,
            member_id=member.id,
            record_type=RecordType.condition,
            title_ciphertext=b"synthetic hereditary original",
            is_hereditary=True,
        )
        for member in members
    ]
    db_session.add_all(originals)
    await db_session.flush()
    source_ids = {row.member_id: row.id for row in originals}
    # Selected member is intentionally null; complete dependency evidence, rather
    # than that UI selection, must drive person cleanup. Incomplete rows fail closed.
    threads = [
        AssistantThread(
            family_id=fid,
            created_by=user.id if index != 3 else None,
            member_id=None,
            provenance_complete=complete,
            title_ciphertext=b"synthetic cache",
            created_at=_ago(800),
        )
        for index, (fid, complete) in enumerate(
            (
                (family.id, True),
                (family.id, True),
                (family.id, False),
                (family.id, True),
                (other_family.id, True),
            )
        )
    ]
    db_session.add_all(threads)
    await db_session.flush()
    subjects = []
    sources = []
    messages = []
    for index, thread in enumerate(threads):
        subject_ids = (
            [members[0].id, members[1].id]
            if index == 0
            else [members[2].id]
            if index == 4
            else [members[1].id]
        )
        for mid in subject_ids:
            subjects.append(
                AssistantThreadSubject(
                    family_id=thread.family_id, thread_id=thread.id, member_id=mid
                )
            )
            sources.append(
                AssistantThreadSource(
                    family_id=thread.family_id,
                    thread_id=thread.id,
                    source_kind="medical_records",
                    source_id=source_ids[mid],
                    member_id=mid,
                )
            )
        messages.append(
            AssistantMessage(
                thread_id=thread.id,
                role="assistant",
                position=0,
                sent_at=_ago(800),
                content_ciphertext=b"synthetic cache",
            )
        )
    db_session.add_all([*subjects, *sources, *messages])
    await db_session.commit()
    snapshots = {
        model: await _ids(db_session, model)
        for model in (
            AssistantThread,
            AssistantMessage,
            AssistantThreadSubject,
            AssistantThreadSource,
        )
    }
    subject_evidence = {(row.thread_id, row.member_id) for row in subjects}
    source_evidence = {
        (row.thread_id, row.source_kind, row.source_id, row.member_id) for row in sources
    }
    await run_retention_sweep(now=datetime.datetime(2028, 11, 1, 12, tzinfo=datetime.UTC))
    for model, ids in snapshots.items():
        assert await _ids(db_session, model) == ids
    assert (
        set(
            (
                await db_session.execute(
                    select(AssistantThreadSubject.thread_id, AssistantThreadSubject.member_id)
                )
            ).all()
        )
        == subject_evidence
    )
    assert (
        set(
            (
                await db_session.execute(
                    select(
                        AssistantThreadSource.thread_id,
                        AssistantThreadSource.source_kind,
                        AssistantThreadSource.source_id,
                        AssistantThreadSource.member_id,
                    )
                )
            ).all()
        )
        == source_evidence
    )
    await db_session.refresh(threads[2])
    assert threads[2].provenance_complete is False
    await db_session.refresh(threads[3])
    assert threads[3].created_by is None

    # A direct parent deletion must remove all operational children together.
    removed = threads[3].id
    await db_session.execute(delete(AssistantThread).where(AssistantThread.id == removed))
    await db_session.commit()
    for model in (AssistantMessage, AssistantThreadSubject, AssistantThreadSource):
        assert not (
            await db_session.execute(select(model.id).where(model.thread_id == removed))
        ).all()

    # Keep-all departure is no erasure; a real person erasure removes multi-subject
    # and incomplete history, while the unrelated complete conversation survives.
    assert await sweep_person(db_session, family.id, members[0].id, stays="everything") == {}
    assert threads[0].id in await _ids(db_session, AssistantThread)
    await sweep_person(db_session, family.id, members[0].id, stays="placeholder_hereditary")
    await db_session.commit()
    assert await _ids(db_session, MedicalRecord) == {row.id for row in originals}
    assert await _ids(db_session, AssistantThread) == {threads[1].id, threads[4].id}
    for model in (AssistantMessage, AssistantThreadSubject, AssistantThreadSource):
        assert set((await db_session.execute(select(model.thread_id))).scalars()) == {
            threads[1].id,
            threads[4].id,
        }
    await sweep_family(db_session, family.id)
    await db_session.commit()
    assert await _ids(db_session, AssistantThread) == {threads[4].id}
    for model in (AssistantMessage, AssistantThreadSubject, AssistantThreadSource):
        assert set((await db_session.execute(select(model.thread_id))).scalars()) == {threads[4].id}


@pytest.mark.asyncio
async def test_real_login_erasure_clears_managed_connector_actor_then_person_family_cuts_remove_it(
    client, mail, tmp_path, monkeypatch, frozen_app_clock
):
    from unittest.mock import AsyncMock

    import app.schemas as schemas
    from app.config import get_settings
    from app.models.family import FamilyMember
    from app.models.instance_setting import InstanceSetting
    from app.models.integration import Integration
    from app.security.principal import Principal
    from app.services import oauth_health

    # This new lifecycle uses cut timestamps as well as the explicit sweep reference.
    from app.services.erasure import cut as cut_module
    from app.services.erasure.cut import cut_family, cut_login, cut_person
    from app.services.erasure.engine import run_due_erasures
    from app.services.integrations import sync_integration
    from tests.erasure_helpers import _add_co_member, _add_member, _auth, _ctx

    monkeypatch.setattr(cut_module, "datetime", schemas.datetime)
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path))
    owner, fid_text = await _ctx(client, "retention-connector-owner@example.com")
    actor = await _add_co_member(client, owner, fid_text, "retention-actor@example.com", mail=mail)
    uid = uuid.UUID((await client.get("/me", headers=_auth(actor))).json()["id"])
    person = await _add_member(client, owner, fid_text, "Managed synthetic person")
    fid, mid = uuid.UUID(fid_text), uuid.UUID(person["id"])
    async with db.SessionLocal() as session:
        row = Integration(
            family_id=fid,
            member_id=mid,
            connected_by_user_id=uid,
            provider="oura",
            credentials_ciphertext=b"synthetic-test-only",
        )
        session.add(row)
        await session.commit()
        iid = row.id
        await cut_login(
            session,
            await session.get(User, uid),
            shared={fid: ("everything", None)},
            sole_family_ids=set(),
            via="self",
            actor_id=str(uid),
        )
        await session.commit()
    assert await run_due_erasures(now=frozen_app_clock) == 1
    opens = AsyncMock(side_effect=AssertionError("erased actor opened credentials"))
    monkeypatch.setattr(oauth_health, "_load_bundle", opens)
    async with db.SessionLocal() as session:
        assert await session.get(User, uid) is None
        assert await session.get(FamilyMember, mid) is not None
        row = await session.get(Integration, iid)
        assert row is not None and row.connected_by_user_id is None
        assert await sync_integration(session, row, Principal.worker("integrations")) == 0
        assert row.status == "disabled"
        await session.commit()
        await cut_person(
            session,
            fid,
            member_id=mid,
            stays="nothing",
            new_owner_user_id=None,
            via="operator",
            actor_id="cli",
        )
        await session.commit()
    opens.assert_not_awaited()
    assert await run_due_erasures(now=frozen_app_clock) == 1
    async with db.SessionLocal() as session:
        assert await session.get(Integration, iid) is None
        # A second managed connector disappears with its family's actual erasure.
        member = await session.scalar(select(FamilyMember).where(FamilyMember.family_id == fid))
        another = Integration(
            family_id=fid,
            member_id=member.id,
            provider="oura",
            credentials_ciphertext=b"synthetic-test-only",
        )
        session.add(another)
        await session.commit()
        iid2 = another.id
        await cut_family(session, fid, via="operator", actor_id="cli", requested_by=None)
        await session.commit()
    assert await run_due_erasures(now=frozen_app_clock) == 1
    async with db.SessionLocal() as session:
        assert await session.get(Integration, iid2) is None
        for key in (
            "authority_repair_actors_v1",
            "authority_repair_bridges_v1",
            "authority_repair_assistant_v1",
        ):
            assert (await session.get(InstanceSetting, key)).value["state"] == "complete"


def test_public_intake_receipt_is_body_free_and_has_existing_retention_job():
    from app.models.intake import IntakeSubmitReceipt
    from app.services.retention import RETENTION_RULES

    table = IntakeSubmitReceipt.__table__
    assert set(table.c.keys()) == {"link_id", "key", "created_at"}
    assert {c.name for c in table.primary_key} == {"link_id", "key"}
    assert table.c.key.type.length == 64
    assert next(iter(table.c.link_id.foreign_keys)).ondelete == "CASCADE"
    assert "prune_idempotency_keys_job" in RETENTION_RULES[table.name].reason
