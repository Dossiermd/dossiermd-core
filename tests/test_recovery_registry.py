"""The invalidation registry ``regional-restore`` runs on a restored database
and its drift gate.

Discovery walks mapper metadata for authority-bearing columns, scheduled dispatch tables and
outbox/job kinds; every discovery needs a handler or a written non-authority exclusion, so a new
token/secret column, scheduled table or outbox kind fails here until it is classified. Fictional
users and synthetic tokens only.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db
from app.models import erasure as erasure_models
from app.models.ai_job import AiJob
from app.models.api_key import PersonalAccessToken
from app.models.auth_security_notice import AuthSecurityNotice
from app.models.connection_code import ConnectionCode
from app.models.export_job import ExportJob
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.models.integration import Integration
from app.models.record import MedicalRecord
from app.models.user import User
from app.security.principal import Principal
from app.services.recovery import registry
from app.services.recovery.registry import (
    RECOVERY_CANCELLED,
    RegistryDriftError,
    admit_registry,
    invalidate_restored_authority,
    unclassified,
)
from tests.device_transport import open_family_cipher
from tests.erasure_helpers import _add_member, _add_record, _auth, _ctx

pytestmark = [pytest.mark.asyncio, pytest.mark.security_foundation]


def _observer():
    return async_sessionmaker(db.SessionLocal.kw["bind"], expire_on_commit=False)()


async def test_the_live_schema_is_fully_classified():
    assert unclassified() == []


async def test_every_invalidation_has_a_handler_and_every_exclusion_a_reason():
    for name, policy in registry.TABLE_POLICIES.items():
        assert policy.action in ("invalidate", "preserve"), name
        assert policy.reason.strip(), name
        assert (policy.handler is not None) == (policy.action == "invalidate"), name


async def test_an_injected_claim_token_column_fails_drift_admission(monkeypatch):
    table = Table(
        "gift_claims_v2",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("claim_token_hash", String(64)),
    )
    monkeypatch.setattr(registry, "_extra_tables_for_tests", [table])
    with pytest.raises(RegistryDriftError) as drift:
        admit_registry()
    assert "gift_claims_v2.claim_token_hash" in drift.value.items


async def test_an_injected_scheduled_table_fails_drift_admission(monkeypatch):
    table = Table(
        "webhook_outbox",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("next_attempt_at", DateTime(timezone=True)),
    )
    monkeypatch.setattr(registry, "_extra_tables_for_tests", [table])
    with pytest.raises(RegistryDriftError) as drift:
        admit_registry()
    assert drift.value.items == ["webhook_outbox:schedule"]


async def test_a_new_dispatch_kind_fails_drift_admission(monkeypatch):
    monkeypatch.setattr(
        erasure_models, "SIDE_EFFECT_KINDS", (*erasure_models.SIDE_EFFECT_KINDS, "webhook_post")
    )
    with pytest.raises(RegistryDriftError) as drift:
        admit_registry()
    assert drift.value.items == ["erasure_side_effects:kind=webhook_post"]


async def test_a_stale_policy_fails_drift_admission(monkeypatch):
    stale = dict(registry.TABLE_POLICIES)
    stale["retired_links"] = registry.Policy("preserve", frozenset({"token"}), "gone")
    monkeypatch.setattr(registry, "TABLE_POLICIES", stale)
    with pytest.raises(RegistryDriftError) as drift:
        admit_registry()
    assert drift.value.items == ["stale:retired_links"]


async def test_drift_refuses_before_any_write(client, monkeypatch):
    token, _ = await _ctx(client, "drift-first@example.com")
    monkeypatch.setattr(
        erasure_models, "SIDE_EFFECT_KINDS", (*erasure_models.SIDE_EFFECT_KINDS, "webhook_post")
    )
    async with _observer() as session:
        before = await session.scalar(select(func.sum(User.token_version)))
        with pytest.raises(RegistryDriftError):
            await invalidate_restored_authority(session)
        await session.rollback()
        assert await session.scalar(select(func.sum(User.token_version))) == before
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


async def test_invalidation_kills_restored_authority_and_keeps_health_data(client):
    token, unit_id = await _ctx(client, "invalidate@example.com")
    family_id = uuid.UUID(unit_id)
    member = await _add_member(client, token, unit_id, "Fictional Relative")
    await _add_record(client, token, unit_id, member["id"], "Fictional condition")
    now = datetime.datetime.now(datetime.UTC)
    async with _observer() as session:
        user = await session.scalar(select(User).where(User.email == "invalidate@example.com"))
        member_id = uuid.UUID(member["id"])
        session.add_all(
            [
                PersonalAccessToken(
                    user_id=user.id,
                    family_id=family_id,
                    name="pat",
                    token_hash="a" * 64,
                    last_four="abcd",
                    scopes=["measurements:read"],
                    read_only=True,
                ),
                ConnectionCode(
                    family_id=family_id,
                    token_hash="b" * 64,
                    created_at=now,
                    expires_at=now + datetime.timedelta(days=1),
                ),
                ExportJob(
                    family_id=family_id, kind="archive", status="ready", artifact_bytes=b"zip"
                ),
                ExportJob(family_id=family_id, kind="backup", status="pending"),
                AiJob(family_id=family_id, kind="parse_document", payload={}, status="queued"),
                AuthSecurityNotice(user_id=user.id, event_key="reuse:1", kind="session_reuse"),
                Integration(
                    family_id=family_id,
                    member_id=member_id,
                    provider="oura",
                    connected_by_user_id=user.id,
                    credentials_ciphertext=b"restored-vendor-grant",
                ),
            ]
        )
        await session.commit()
        before = {
            "version": user.token_version,
            "password": user.password_hash,
            "records": await session.scalar(select(func.count()).select_from(MedicalRecord)),
            "people": await session.scalar(select(func.count()).select_from(FamilyMember)),
            "wraps": [
                (k.wrapped_dek, k.recovery_wrapped_dek)
                for k in await session.scalars(select(FamilyKey))
            ],
        }
    async with _observer() as session:
        counts = await invalidate_restored_authority(session)
        await session.commit()
    assert counts["integrations"] == 1 and counts["users"] >= 1
    async with _observer() as session:
        user = await session.scalar(select(User).where(User.email == "invalidate@example.com"))
        assert user.token_version == before["version"] + 1
        assert user.password_hash == before["password"]
        assert (
            await session.scalar(select(func.count()).select_from(MedicalRecord))
            == before["records"]
        )
        assert (
            await session.scalar(select(func.count()).select_from(FamilyMember)) == before["people"]
        )
        assert [
            (k.wrapped_dek, k.recovery_wrapped_dek)
            for k in await session.scalars(select(FamilyKey))
        ] == before["wraps"]
        assert all(p.revoked_at for p in await session.scalars(select(PersonalAccessToken)))
        assert all(c.revoked_at for c in await session.scalars(select(ConnectionCode)))
        jobs = {
            kind: (status, artifact)
            for kind, status, artifact in await session.execute(
                select(ExportJob.kind, ExportJob.status, ExportJob.artifact_bytes)
            )
        }
        assert jobs["archive"] == ("ready", b"zip")  # expired now: the prune cron deletes it
        assert jobs["backup"][0] == "failed"
        assert (await session.scalar(select(AiJob))).status == "queued"  # resumes
        assert not await session.scalar(select(func.count()).select_from(AuthSecurityNotice))
        integration = await session.scalar(select(Integration))
        assert integration.status == "disabled" and integration.connected_by_user_id is None
        async with open_family_cipher(
            session, family_id, Principal.worker("test"), reason="test", for_write=False
        ) as cipher:
            assert (
                cipher.decrypt_str(
                    integration.credentials_ciphertext,
                    context=integration.aad_context("credentials_ciphertext"),
                )
                == "{}"
            )
        await session.rollback()
    # The restored bearer token is dead; the preserved password still signs in.
    assert (await client.get("/me", headers=_auth(token))).status_code == 401
    login = await client.post(
        "/auth/login",
        json={"email": "invalidate@example.com", "password": "correct horse battery staple"},
    )
    assert login.status_code == 200, login.text


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ("code", "promo_codes.code"),
        ("notify_state", "promo_codes.notify_state"),
        ("attempts", "promo_codes.attempts"),
    ],
)
async def test_redeemable_codes_states_and_attempts_are_discovered(monkeypatch, column, expected):
    """A bare redeemable ``code``, any ``*state`` and any ``*attempts`` column (an outbox
    without SCHEDULE_COLUMN names) must be classified."""
    table = Table(
        "promo_codes",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column(column, String(32)),
    )
    monkeypatch.setattr(registry, "_extra_tables_for_tests", [table])
    with pytest.raises(RegistryDriftError) as drift:
        admit_registry()
    assert drift.value.items == [expected]


async def test_restored_export_files_are_expired_for_the_prune_never_orphaned(
    client, tmp_path, monkeypatch
):
    """A ready archive and a pending import's uploaded source keep their refs, so the daily
    prune deletes their objects from a store that survived the restore."""
    from app.config import get_settings
    from app.services.blobstore import FsBlobStore
    from app.services.export_jobs import prune_expired_exports

    settings = get_settings()
    monkeypatch.setattr(settings, "blob_backend", "fs")
    monkeypatch.setattr(settings, "blob_fs_root", str(tmp_path))
    store = FsBlobStore(str(tmp_path))
    _token, unit_id = await _ctx(client, "restore-exports@example.com")
    family_id = uuid.UUID(unit_id)
    archive_ref, source_ref = f"{family_id}/archive.zip", f"{family_id}/source.zip"
    for ref in (archive_ref, source_ref):
        await store.put(ref, b"synthetic plaintext zip")
    later = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1)
    async with _observer() as session:
        session.add_all(
            [
                ExportJob(
                    family_id=family_id,
                    kind="archive",
                    status="ready",
                    storage_backend="fs",
                    artifact_ref=archive_ref,
                    expires_at=later,
                ),
                ExportJob(
                    family_id=family_id,
                    kind="import",
                    status="pending",
                    storage_backend="fs",
                    artifact_ref=source_ref,
                ),
            ]
        )
        await session.commit()
    async with _observer() as session:
        await invalidate_restored_authority(session)
        await session.commit()
    now = datetime.datetime.now(datetime.UTC)
    async with _observer() as session:
        rows = {job.kind: job for job in await session.scalars(select(ExportJob))}
        assert rows["archive"].status == "ready" and rows["archive"].artifact_ref == archive_ref
        assert rows["import"].status == "failed" and rows["import"].artifact_ref == source_ref
        # A fixed code every client maps, never a sentence.
        assert rows["import"].error == RECOVERY_CANCELLED
        for job in rows.values():
            expiry = job.expires_at.replace(tzinfo=job.expires_at.tzinfo or datetime.UTC)
            assert expiry < now
        assert await prune_expired_exports(session, now=now) == 2
    async with _observer() as session:
        rows = {job.kind: job for job in await session.scalars(select(ExportJob))}
        assert (rows["archive"].status, rows["archive"].artifact_ref) == ("expired", None)
        assert (rows["import"].status, rows["import"].artifact_ref) == ("failed", None)
    assert not (tmp_path / archive_ref).exists() and not (tmp_path / source_ref).exists()


async def test_a_restored_staged_reset_is_dropped_and_stale_wrap_notes_survive(client):
    """``users.staged_credential`` is pending authority to replace a login's
    credential (a staged zero-knowledge reset, or a released-escrow grant). A restored one must
    never apply: it goes with its hold. ``rekeyed_family_wraps`` only describes which restored
    family-key wraps the current credential cannot open; it grants nothing and stays."""
    from sqlalchemy import text

    await _ctx(client, "staged-restore@example.com")
    stale = [{"family_id": str(uuid.uuid4()), "key_epoch": 1, "digest": "d" * 64}]
    async with _observer() as session:
        user = await session.scalar(select(User).where(User.email == "staged-restore@example.com"))
        user.staged_credential = {
            "kind": "grant",
            "grant_hash": "f" * 64,
            "expires_at": (
                datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
            ).isoformat(),
        }
        user.rekeyed_family_wraps = stale
        await session.commit()
        user_id = user.id
    async with _observer() as session:
        await invalidate_restored_authority(session)
        await session.commit()
    async with _observer() as session:
        user = await session.get(User, user_id)
        assert user.staged_credential is None
        assert user.rekeyed_family_wraps == stale
        # Dropped as SQL NULL (the model's "nothing"), not a JSON null.
        assert (
            await session.scalar(
                text("SELECT count(*) FROM users WHERE staged_credential IS NOT NULL")
            )
            == 0
        )


async def test_a_paused_schedule_and_a_switched_off_grant_lose_their_restored_keys(client):
    """A schedule paused before the backup, or a grant switched off, still holds its
    device-sealed key and can be resumed later: a restore clears those keys too."""
    from app.models.breakglass import BreakGlassGrant
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.models.report import ReportSchedule, ReportTemplate

    token, unit_id = await _ctx(client, "paused-restore@example.com")
    _, other_unit = await _ctx(client, "paused-other@example.com")
    family_id = uuid.UUID(unit_id)
    member = await _add_member(client, token, unit_id, "Fictional Relative")
    now = datetime.datetime.now(datetime.UTC)
    async with _observer() as session:
        user = await session.scalar(select(User).where(User.email == "paused-restore@example.com"))
        connection = UnitConnection(
            requester_family_id=family_id,
            addressee_family_id=uuid.UUID(other_unit),
            requested_by_user_id=user.id,
            status=ConnectionStatus.accepted,
        )
        template = ReportTemplate(
            family_id=family_id, member_id=uuid.UUID(member["id"]), name="Summary"
        )
        session.add_all([connection, template])
        await session.flush()
        schedule = ReportSchedule(
            family_id=family_id,
            template_id=template.id,
            recipient_email="gp@example.com",
            cadence="weekly",
            next_run_at=now + datetime.timedelta(days=1),
            created_by_user_id=user.id,
            active=False,
            wrapped_schedule_key=b"k" * 60,
        )
        grant = BreakGlassGrant(
            family_id=family_id,
            member_id=uuid.UUID(member["id"]),
            connection_id=connection.id,
            created_by_user_id=user.id,
            active=False,
            wrapped_emergency_key=b"e" * 60,
            sealed_approval=b"a" * 60,
        )
        session.add_all([schedule, grant])
        await session.commit()
        ids = (schedule.id, grant.id)
    async with _observer() as session:
        counts = await invalidate_restored_authority(session)
        await session.commit()
    assert counts["report_schedules"] == 1 and counts["break_glass_grants"] == 1
    async with _observer() as session:
        schedule = await session.get(ReportSchedule, ids[0])
        grant = await session.get(BreakGlassGrant, ids[1])
        assert (schedule.active, schedule.wrapped_schedule_key) == (False, None)
        assert (grant.active, grant.wrapped_emergency_key, grant.sealed_approval) == (
            False,
            None,
            None,
        )
