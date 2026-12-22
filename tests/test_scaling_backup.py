"""Scaling regression tests for backup & the portable archive.

Covers the streamed builders introduced for scale:

* the portable archive endpoint streams a real zip (spooled temp file, not one
  giant in-RAM Response) and still round-trips end-to-end through the API;
* the encrypted backup v2 container (a ZIP with per-document ciphertext members)
  round-trips with ids + document bytes preserved, and the legacy v1 JSON is
  still restorable (sniffed by magic);
* a coverage guard: every family-scoped model must be either carried by the v2
  backup or on the explicit exclusion list — a new domain can't silently fall
  out of disaster recovery;
* archive import fidelity with pre-assigned ids + batched flushes (measurements
  and supplements decrypt correctly after import).
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import undefer

from app import db
from app.backup.archive import (
    BACKUP_EXCLUDED_TABLES,
    BACKUP_TABLES,
    _blob_chunks,
    create_backup,
    create_backup_archive,
    restore_backup_archive,
)
from app.export.portable import ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES
from app.models import Base
from app.models.account_rescue import AccountRescueLink
from app.models.auth_security_notice import AuthSecurityNotice
from app.models.auth_session import (
    AuthSession,
    BrowserAuthContext,
    LegacyRefreshExchange,
    RefreshCredential,
    TotpUsedStep,
)
from app.models.device import UserDevice
from app.models.document import Document
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.models.immunization import Immunization
from app.models.intake import IntakeSubmission
from app.models.integration import Integration
from app.models.journal import JournalEntry
from app.models.lifestyle import SocialHistory, WeightGoal
from app.models.measurement import Measurement, MeasurementChunk
from app.models.nutrition import FoodEntry, MealPreset, NutritionGoal
from app.models.password_reset_authority import PasswordResetAuthority
from app.models.password_reset_hold import PasswordResetHold
from app.models.pregnancy import Pregnancy, PregnancyLog
from app.models.record import MedicalRecord
from app.models.sleep import SleepEntry
from app.models.sse_ticket import SseTicket
from app.models.supplement import Supplement
from app.models.user import User
from app.security.boundary import open_family_cipher
from app.security.field_aad import field_aad
from app.security.principal import Principal
from app.services.feature_flags import PolicyActor
from app.services.sse_tickets import hash_ticket
from tests.account_acceptance import valid_acceptance
from tests.account_security_artifacts import (
    assert_account_preserved,
    assert_no_account_state,
    seed_account_security,
)
from tests.recent_auth_cases import proof_headers
from tests.restore_helpers import replay_restored, restore_in_scope
from tests.test_viewer_emit import shard_payload as _shard_payload

SECRET_TITLE = "SCALEBACKUPsecretDiagnosis"
DOC_BYTES = b"%PDF-1.4 scale-backup-doc-bytes"
# Hostile labels: legacy stored metadata, never a path or markup.
L25_HOSTILE_FILENAME = "../../C:\\tmp\\résumé\r\nX-Test: yes\u202e<x>.pdf"
L25_TITLE = 'A & B <script>bad()</script> "quoted" </div> 患者 &lt;literal&gt; \u2028'
L25_FAMILY = 'Rivera <img src=x onerror=alert(1)> & "family" 患者'
L25_FIXTURE_NOW = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)

AUTH_TABLES = frozenset(
    {
        "auth_sessions",
        "refresh_credentials",
        "browser_auth_contexts",
        "legacy_refresh_exchanges",
        "totp_used_steps",
        "auth_security_notices",
        "password_reset_authorities",
        "account_rescue_links",
        "password_reset_holds",
        "sse_tickets",
    }
)
AUTH_EXCLUSION_REASON = (
    "Account authentication state; never restored or exported with family health data."
)
AUTHORITY_TABLES = (
    *sorted(AUTH_TABLES),
    "users",
    "admin_users",
    "user_devices",
    "memberships",
    "personal_access_tokens",
    "webauthn_credentials",
)
FORGED_REFRESH = "dmr1.test.user." + base64.urlsafe_b64encode(b"\x99" * 32).decode().rstrip("=")
FORGED_SESSION_SECRET = "S02P01-forged-session-secret"
AUTH_KEYS = (
    "refresh_token",
    "request_id",
    "auth_epoch",
    "legacy_refresh_allowed",
    "retry_envelope",
    "accepted_request_id_hashes",
    "request_id_hash",
    "factor_id",
    "secret_hash",
    "deployment_epoch",
    "browser_context_id",
    "browser_epoch",
    "device_epoch",
    "admin_install_hash",
    "current_generation",
    "last_operation_id_hash",
    "last_operation_kind",
    "last_operation_result_epoch",
    "source_expires_at",
    "reuse_alerted_at",
    "revocation_reason",
    "token_version",
    "timestep",
    "event_key",
    "email_fingerprint",
    "password_fingerprint",
    "totp_pending_secret",
    "totp_pending_created_at",
)


def _assert_no_auth_state(data: bytes, sentinels=()):
    __tracebackhide__ = True
    # Match complete keys: a medical enum such as source_current_generation_identity_matched
    # is unrelated to the authentication column current_generation.
    absent = all(value.encode() not in data for value in (*AUTH_TABLES, *sentinels)) and all(
        json.dumps(key).encode() not in data for key in AUTH_KEYS
    )
    assert absent, "Account authentication state leaked into family portability data"
    assert_no_account_state([data.decode("utf-8", errors="ignore")], ())


def _assert_no_auth_in_zip(archive, sentinels=()):
    __tracebackhide__ = True
    # Check every DECOMPRESSED member: includes JSON manifests, boot, JS shards and bundle.
    for name in archive.namelist():
        _assert_no_auth_state(name.encode(), sentinels)
        _assert_no_auth_state(archive.read(name), sentinels)


async def _seed_auth_state(client, token):
    """Fictional authority in every auth table, plus pending TOTP; reuse the family fixture."""
    __tracebackhide__ = True
    now = datetime.datetime.now(datetime.UTC)
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    raw = tuple(
        f"{value}:{uid}"
        for value in (
            "S02P01-fictional-refresh-wire",
            "S02P01-fictional-request-wire",
            "S02P01-fictional-OTP",
            "S02P01-fictional-factor-secret",
            "S02P01-fictional-context",
            "S02P01-fictional-legacy",
            "S02P01-fictional-successor",
            "S02P04-fictional-reset-link",
            "S02P04-fictional-notice",
            "S02P04-fictional-pending-secret",
            "takeover-fictional-held-password",
            "takeover-fictional-restore-address",
        )
    )
    digests = [hashlib.sha256(value.encode()).hexdigest() for value in raw]
    envelope = b"S02P01-fictional-retry-envelope:" + json.dumps(raw).encode()
    async with db.SessionLocal() as session:
        user = await session.get(User, uid)
        device = UserDevice(
            user_id=uid,
            client_device_id="s02p01-portability-device",
            last_seen_at=now,
            auth_epoch=7,
            legacy_refresh_allowed=False,
        )
        context = BrowserAuthContext(
            secret_hash=digests[4],
            epoch=9,
            state="active",
            last_operation_id_hash=digests[1],
            last_operation_kind="begin_signin",
            last_operation_result_epoch=9,
            created_at=now,
            expires_at=now + datetime.timedelta(days=90),
        )
        session.add_all([device, context])
        await session.flush()
        chain = AuthSession(
            realm="user",
            user_id=uid,
            device_id=device.id,
            device_epoch=7,
            token_version=user.token_version,
            issuer="https://auth.example.test",
            audience="dossiermd:test:user",
            deployment_epoch=uuid.uuid4(),
            transport="browser",
            browser_context_id=context.id,
            browser_epoch=9,
            created_at=now,
            absolute_expires_at=now + datetime.timedelta(days=30),
            last_refreshed_at=now,
            idle_expires_at=now + datetime.timedelta(days=7),
            current_generation=1,
        )
        session.add(chain)
        await session.flush()
        successor = RefreshCredential(
            session_id=chain.id, generation=1, secret_hash=digests[6], issued_at=now
        )
        session.add(successor)
        await session.flush()
        session.add_all(
            [
                RefreshCredential(
                    session_id=chain.id,
                    generation=0,
                    secret_hash=digests[0],
                    issued_at=now,
                    consumed_at=now,
                    request_id_hash=digests[1],
                    successor_id=successor.id,
                    grace_until=now + datetime.timedelta(seconds=30),
                    retry_envelope=envelope,
                    accepted_request_id_hashes=[digests[1]],
                ),
                LegacyRefreshExchange(
                    secret_hash=digests[5],
                    realm="user",
                    issuer=chain.issuer,
                    source_expires_at=chain.absolute_expires_at,
                    session_id=chain.id,
                    exchanged_at=now,
                    device_id=device.id,
                    device_epoch=7,
                    token_version=user.token_version,
                    transport="browser",
                    browser_context_id=context.id,
                    browser_epoch=9,
                    accepted_request_id_hashes=[digests[1]],
                    grace_until=now + datetime.timedelta(seconds=30),
                    retry_envelope=envelope,
                ),
                TotpUsedStep(user_id=uid, factor_id=digests[3], timestep=123456, consumed_at=now),
                AuthSecurityNotice(
                    user_id=uid, session_id=chain.id, event_key=raw[8], kind="twofa_enable"
                ),
                PasswordResetAuthority(
                    token_hash=digests[7],
                    user_id=uid,
                    token_version=user.token_version,
                    email_fingerprint=digests[8],
                    password_fingerprint=digests[9],
                    jti=digests[7][:32],
                    issuer=chain.issuer,
                    audience=chain.audience,
                    deployment_epoch=chain.deployment_epoch,
                    issued_at=now,
                    expires_at=now + datetime.timedelta(hours=1),
                ),
                AccountRescueLink(
                    user_id=uid,
                    purpose="email_change",
                    token_hash=digests[11],
                    restore_email=raw[11],
                    expires_at=now + datetime.timedelta(hours=72),
                ),
                PasswordResetHold(
                    user_id=uid,
                    password_hash=raw[10],
                    password_fingerprint=digests[10],
                    email_fingerprint=digests[10],
                    release_at=now + datetime.timedelta(hours=72),
                ),
            ]
        )
        # One consumed and one unused event-stream ticket (hash only).
        stream_tickets = tuple(
            base64.urlsafe_b64encode(hashlib.sha256(f"S02P05-{label}:{uid}".encode()).digest())
            .decode()
            .rstrip("=")
            for label in ("consumed", "unused")
        )
        for index, ticket in enumerate(stream_tickets):
            session.add(
                SseTicket(
                    secret_hash=hash_ticket(ticket),
                    session_id=chain.id,
                    user_id=uid,
                    device_id=device.id,
                    device_epoch=7,
                    token_version=user.token_version,
                    realm="user",
                    region="eu",
                    issuer=chain.issuer,
                    audience=chain.audience,
                    deployment_epoch=chain.deployment_epoch,
                    browser_context_id=context.id,
                    browser_epoch=9,
                    scope="events:read",
                    family_ids=[str(uuid.uuid4())],
                    issued_at=now,
                    expires_at=now + datetime.timedelta(seconds=60),
                    consumed_at=now if index == 0 else None,
                )
            )
        # S02P04: a pending (unconfirmed) TOTP secret is account state too.
        user.totp_pending_secret = raw[9]
        user.totp_pending_created_at = now
        await session.commit()
        for name in AUTH_TABLES:
            assert (
                await session.scalar(select(func.count()).select_from(Base.metadata.tables[name]))
                > 0
            )
        return (
            *raw,
            *digests,
            envelope.decode(),
            base64.b64encode(envelope).decode(),
            envelope.hex(),
            str(chain.id),
            str(context.id),
            str(device.id),
            str(chain.deployment_epoch),
            *stream_tickets,
            *(hash_ticket(ticket) for ticket in stream_tickets),
        )


async def _authority_snapshot(session):
    """Read every column afresh, including envelopes and existing account/device state."""
    return {
        name: [
            dict(row)
            for row in (
                await session.execute(
                    select(Base.metadata.tables[name]).order_by(
                        *Base.metadata.tables[name].primary_key.columns
                    )
                )
            ).mappings()
        ]
        for name in AUTHORITY_TABLES
    }


async def _assert_authority_unchanged(session, before):
    __tracebackhide__ = True
    after = await _authority_snapshot(session)
    for name in AUTHORITY_TABLES:
        unchanged = after[name] == before[name]
        assert unchanged, f"Archive import changed existing account authority: {name}"


def _forged_auth_tables(before):
    """Clone valid rows with fresh identities, digests, envelopes and wire secrets."""
    from app.backup.archive import _encode_value

    replacements = {}
    tables = {}
    for name in ("users", "user_devices", *sorted(AUTH_TABLES)):
        tables[name] = []
        for index, row in enumerate(before[name]):
            data = {}
            for key, value in row.items():
                if isinstance(value, uuid.UUID):
                    value = replacements.setdefault(value, uuid.uuid4())
                if key in {
                    "secret_hash",
                    "factor_id",
                    "request_id_hash",
                    "token_hash",
                    "event_key",
                }:
                    value = hashlib.sha256(f"forged:{name}:{index}:{key}".encode()).hexdigest()
                if key == "retry_envelope" and value is not None:
                    value = f"forged-retry:{FORGED_REFRESH}".encode()
                if key == "email":
                    value = f"forged-{index}@example.com"
                data[key] = _encode_value(value)
            tables[name].append(data)
    assert all(tables[name] for name in AUTH_TABLES)
    for name in ("auth_sessions", "refresh_credentials"):
        for row in tables[name]:
            row.update(refresh_token=FORGED_REFRESH, session_secret=FORGED_SESSION_SECRET)
    return tables


def _inject_auth_manifest(manifest, tables):
    manifest.setdefault("tables", {}).update(tables)
    manifest.update(refresh_token=FORGED_REFRESH, session_secret=FORGED_SESSION_SECRET)


def _tamper_zip(blob, tables, *, portable=False):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as source, zipfile.ZipFile(out, "w") as target:
        manifest = json.loads(source.read("manifest.json"))
        _inject_auth_manifest(manifest, tables)
        manifest.setdefault("counts", {}).update({name: len(rows) for name, rows in tables.items()})
        for member in source.infolist():
            target.writestr(
                member,
                json.dumps(manifest).encode()
                if member.filename == "manifest.json"
                else source.read(member),
            )
        if portable:
            for name, rows in tables.items():
                target.writestr(f"data/{name}.json", json.dumps(rows))
    return out.getvalue()


async def _assert_no_restored_authority(session, *, expected_authority=None):
    if expected_authority is None:
        for name in AUTHORITY_TABLES:
            assert (
                await session.scalar(select(func.count()).select_from(Base.metadata.tables[name]))
                == 0
            ), name
    else:
        await _assert_authority_unchanged(session, expected_authority)
    assert all(
        m.user_id is None and m.journal_author_user_id is None
        for m in (await session.scalars(select(FamilyMember))).all()
    )
    assert all(
        key.recovery_holder_user_id is None
        for key in (await session.scalars(select(FamilyKey))).all()
    )


async def _assert_readable_and_viewer_absence(
    session, family_id, sentinels, *, full_health=True, expected_members=1
):
    __tracebackhide__ = True
    from app.export.exporter import export_family
    from app.export.portable import build_portable_archive

    for fmt in ("json", "fhir"):
        data = await export_family(
            session, uuid.UUID(family_id), Principal.worker("verify"), fmt=fmt
        )
        _assert_no_auth_state(json.dumps(data).encode(), sentinels)
        if fmt == "json":
            assert len(data["records"]) == 1 and data["records"][0]["title"] == SECRET_TITLE
            assert len(data["documents"]) == 1 and len(data["members"]) == expected_members
    # The readable-export audit must commit before portable export preparation.
    await session.commit()
    await replay_restored(session)  # The portable export reads through guarded sessions.
    spool, _ = await build_portable_archive(
        session,
        uuid.UUID(family_id),
        Principal.worker("verify"),
        export_actor=PolicyActor(None, export_mode="operator"),
    )
    try:
        with zipfile.ZipFile(spool) as archive:
            _assert_no_auth_in_zip(archive, sentinels)
            boot = _shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
            expected = {
                "members": expected_members,
                "records": 1,
                "documents": 1,
                "measurements": int(full_health),
                "supplements": int(full_health),
            }
            for key, count in expected.items():
                canonical = json.loads(archive.read(f"data/{key}.json"))
                assert len(canonical) == count
                entry = next(item for item in boot["datasets"] if item["key"] == key)
                rows = [
                    row
                    for part, name in enumerate(entry["files"])
                    for row in _shard_payload(
                        archive.read(f"viewer/data/{name}").decode(), key, part
                    )["rows"]
                ]
                assert len(rows) == entry["rows"] == count
                assert {row["id"] for row in rows} == {row["id"] for row in canonical}
            assert json.loads(archive.read("data/records.json"))[0]["title"] == SECRET_TITLE
    finally:
        spool.close()


def test_auth_state_has_exact_portability_exclusions():
    from app.export.portable import _DATA_KEYS
    from app.services.erasure.sweep import ERASE_EXCLUDED_TABLES, erase_tables
    from app.services.retention import RETENTION_RULES

    for name in AUTH_TABLES:
        assert BACKUP_EXCLUDED_TABLES.get(name) == AUTH_EXCLUSION_REASON
        assert ARCHIVE_EXCLUDED_TABLES.get(name) == AUTH_EXCLUSION_REASON
        assert ERASE_EXCLUDED_TABLES.get(name), name
        assert RETENTION_RULES[name].reason
    assert AUTH_TABLES.isdisjoint(model.__tablename__ for model, _, _ in BACKUP_TABLES)
    assert AUTH_TABLES.isdisjoint(ARCHIVE_TABLES)
    assert AUTH_TABLES.isdisjoint(_DATA_KEYS)
    assert AUTH_TABLES.isdisjoint(t.name for t in erase_tables())


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    """Register a unit; returns (token, unit_id, self_member_id, recovery_code)."""
    reg = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert reg.status_code == 201, reg.text
    body = reg.json()
    token, recovery = body["access_token"], body["recovery_code"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id, recovery


async def _seed(client, token, unit_id, self_id) -> dict:
    """Write a record + measurement + supplement + document through the API."""
    h = _auth(token)
    rec = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "note", "title": SECRET_TITLE},
        headers=h,
    )
    assert rec.status_code == 201, rec.text
    ms = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": self_id, "metric_type": "weight", "value": 72.5, "unit": "kg"},
        headers=h,
    )
    assert ms.status_code == 201, ms.text
    sup = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": self_id, "name": "Magnesium", "dose": 200, "dose_unit": "mg"},
        headers=h,
    )
    assert sup.status_code == 201, sup.text
    doc = await client.post(
        f"/families/{unit_id}/documents",
        files={"file": ("report.pdf", DOC_BYTES, "application/pdf")},
        data={"member_id": self_id, "document_type": "other"},
        headers=h,
    )
    assert doc.status_code == 201, doc.text
    return {
        "record_id": rec.json()["id"],
        "measurement_id": ms.json()["id"],
        "supplement_id": sup.json()["id"],
        "document_id": doc.json()[0]["id"],
    }


def test_invitation_challenges_are_operational_not_archived():
    from app.models.email_challenge import EmailChallenge

    table = EmailChallenge.__tablename__
    assert table == "email_challenges"
    assert table in BACKUP_EXCLUDED_TABLES
    assert table not in {model.__tablename__ for model, _, _ in BACKUP_TABLES}
    assert table not in ARCHIVE_TABLES
    assert "family_id" not in EmailChallenge.__table__.columns


def test_account_format_styles_are_login_metadata_outside_family_backups():
    from app.models.user import User

    assert {"date_style", "time_style"} <= set(User.__table__.columns.keys())
    assert "family_id" not in User.__table__.columns
    assert "users" in BACKUP_EXCLUDED_TABLES
    assert "users" not in {model.__tablename__ for model, _, _ in BACKUP_TABLES}


@pytest.mark.asyncio
async def test_account_styles_stay_outside_family_backups_and_readable_exports(client):
    token, unit_id, _, _ = await _ctx(client, "account-format-export@example.com")
    response = await client.patch(
        "/me", json={"date_style": "long", "time_style": "h12"}, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    for fmt in ("json", "fhir"):
        exported = await client.get(
            f"/families/{unit_id}/export",
            params={"fmt": fmt},
            headers=await proof_headers(client, _auth(token), unit_id),
        )
        assert exported.status_code == 200, exported.text
        assert '"date_style"' not in exported.text
        assert '"time_style"' not in exported.text
    async with db.SessionLocal() as session:
        backup = await create_backup(session, uuid.UUID(unit_id), Principal.worker("backup"))
        spool, _ = await create_backup_archive(
            session, uuid.UUID(unit_id), Principal.worker("backup")
        )
    assert "users" not in backup
    assert '"date_style"' not in json.dumps(backup)
    assert '"time_style"' not in json.dumps(backup)
    with spool, zipfile.ZipFile(spool) as archive:
        for name in archive.namelist():
            payload = archive.read(name)
            assert b'"date_style"' not in payload
            assert b'"time_style"' not in payload


def test_assistant_cache_and_dependencies_are_explicitly_excluded():
    covered_backup = {model.__tablename__ for model, _, _ in BACKUP_TABLES}
    for table in (
        "assistant_threads",
        "assistant_messages",
        "assistant_thread_subjects",
        "assistant_thread_sources",
    ):
        assert BACKUP_EXCLUDED_TABLES.get(table), table
        assert ARCHIVE_EXCLUDED_TABLES.get(table), table
        assert table not in covered_backup
        assert table not in ARCHIVE_TABLES


async def seed_assistant_export_case(client, mail):
    """Valid encrypted cache from two authors, plus null/incomplete legacy history."""
    from app.models.assistant import (
        AssistantMessage,
        AssistantThread,
        AssistantThreadSource,
        AssistantThreadSubject,
    )
    from tests.test_journal_visibility import _add_managed, _join, _write

    author, family, member, _ = await _ctx(client, "assistant-export-a@example.com")
    other_member = await _add_managed(client, author, family, "Author B")
    other = await _join(
        client, author, family, "assistant-export-b@example.com", "admin", other_member, mail=mail
    )
    authors = [
        uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
        for token in (author, other)
    ]
    for token, mid, text in (
        (author, member, "AUTHOR_A_PRIVATE_JOURNAL"),
        (other, other_member, "AUTHOR_B_PRIVATE_JOURNAL"),
    ):
        await _write(client, token, family, mid, text)
    original = await client.post(
        f"/families/{family}/records",
        headers=_auth(author),
        json={
            "member_id": member,
            "record_type": "condition",
            "title": "PERMITTED_ORIGINAL_RECORD",
            "exclude_from_processing": True,
        },
    )
    assert original.status_code == 201, original.text
    ciphertexts = []
    sentinels = (
        "AUTHOR_A_CONVERSATION_SENTINEL",
        "OTHER_AUTHOR_CONVERSATION_SENTINEL",
        "NULL_AUTHOR_CONVERSATION_SENTINEL",
        "INCOMPLETE_CONVERSATION_SENTINEL",
        "PRIVATE_SOURCE_CONVERSATION_SENTINEL",
    )
    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session,
            uuid.UUID(family),
            Principal.worker("export-test"),
            reason="seed synthetic cache",
            for_write=True,
        ) as cipher:
            for index, (uid, complete) in enumerate(
                ((authors[0], True), (authors[1], True), (None, True), (authors[0], False))
            ):
                thread = AssistantThread(
                    id=uuid.uuid4(),
                    family_id=uuid.UUID(family),
                    created_by=uid,
                    member_id=None,
                    provenance_complete=complete,
                    title_ciphertext=b"",
                )
                thread.title_ciphertext = cipher.encrypt_str(
                    sentinels[index], context=thread.aad_context("title_ciphertext")
                )
                message = AssistantMessage(
                    id=uuid.uuid4(),
                    thread_id=thread.id,
                    role="assistant",
                    position=0,
                    sent_at=datetime.datetime(2026, 10, 17, 12, tzinfo=datetime.UTC),
                    content_ciphertext=b"",
                )
                message.content_ciphertext = cipher.encrypt_str(
                    sentinels[index] + sentinels[-1],
                    context=message.aad_context("content_ciphertext"),
                )
                message.citations_ciphertext = cipher.encrypt_str(
                    json.dumps([{"title": sentinels[-1]}]),
                    context=message.aad_context("citations_ciphertext"),
                )
                session.add(thread)
                await session.flush()
                session.add_all(
                    [
                        message,
                        AssistantThreadSubject(
                            family_id=thread.family_id,
                            thread_id=thread.id,
                            member_id=uuid.UUID(member),
                        ),
                        AssistantThreadSource(
                            family_id=thread.family_id,
                            thread_id=thread.id,
                            source_kind="medical_records",
                            source_id=uuid.UUID(original.json()["id"]),
                            member_id=uuid.UUID(member),
                        ),
                    ]
                )
                ciphertexts.extend(
                    (
                        thread.title_ciphertext,
                        message.content_ciphertext,
                        message.citations_ciphertext,
                    )
                )
        await session.commit()
    return author, other, family, sentinels, ciphertexts


def assert_no_assistant_artifacts(archive, sentinels, ciphertexts):
    import base64

    forbidden = [
        b"assistant_threads",
        b"assistant_messages",
        b"assistant_thread_subjects",
        b"assistant_thread_sources",
        *(value.encode() for value in sentinels),
        *ciphertexts,
        *(base64.b64encode(value) for value in ciphertexts),
    ]
    for name in archive.namelist():
        # Inspect decompressed data; raw ZIP bytes hide both JSON and ciphertext leaks.
        if name.startswith(("data/", "viewer/data/", "fhir/")) or name == "manifest.json":
            content = archive.read(name)
            for value in forbidden:
                assert value not in content, name


@pytest.mark.asyncio
@pytest.mark.parametrize("exporter", ["author-a", "author-b", "cli", "async-a", "async-b"])
async def test_assistant_cache_never_rides_portable_or_encrypted_backup(client, mail, exporter):
    from app.export.portable import build_portable_archive

    author, other, family, sentinels, ciphertexts = await seed_assistant_export_case(client, mail)
    if exporter == "cli":
        async with db.SessionLocal() as session:
            spool, _ = await build_portable_archive(
                session,
                uuid.UUID(family),
                Principal.worker("cli"),
                export_actor=PolicyActor(None, export_mode="operator"),
            )
            blob = spool.read()
            spool.close()
    else:
        token = other if exporter in ("author-b", "async-b") else author
        headers = await proof_headers(client, _auth(token), family)
        if exporter.startswith("async"):
            prepared = await client.post(
                f"/families/{family}/exports", headers=headers, json={"kind": "archive"}
            )
            assert prepared.status_code == 202, prepared.text
            job = prepared.json()
            assert job["status"] == "ready", job
            response = await client.get(
                f"/families/{family}/exports/{job['id']}/download", headers=headers
            )
        else:
            response = await client.get(f"/families/{family}/archive", headers=headers)
        assert response.status_code == 200, response.text
        blob = response.content
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        assert_no_assistant_artifacts(archive, sentinels, ciphertexts)
        assert "PERMITTED_ORIGINAL_RECORD" in archive.read("data/records.json").decode()
        assert "PERMITTED_ORIGINAL_RECORD" in archive.read("fhir/bundle.json").decode()
        journal = archive.read("data/journal_entries.json").decode()
        assert ("AUTHOR_A_PRIVATE_JOURNAL" in journal) == (
            exporter != "author-b" and exporter != "async-b"
        )
        assert ("AUTHOR_B_PRIVATE_JOURNAL" in journal) == (
            exporter in ("author-b", "async-b", "cli")
        )
        boot = _shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
        assert not any(row["key"].startswith("assistant") for row in boot["datasets"])
        shards = "".join(
            archive.read(name).decode()
            for name in archive.namelist()
            if name.startswith("viewer/data/")
        )
        assert "PERMITTED_ORIGINAL_RECORD" in shards
        for marker in ("AUTHOR_A_PRIVATE_JOURNAL", "AUTHOR_B_PRIVATE_JOURNAL"):
            assert (marker in shards) == (marker in journal)
    async with db.SessionLocal() as session:
        spool, _ = await create_backup_archive(
            session, uuid.UUID(family), Principal.worker("backup")
        )
        with zipfile.ZipFile(spool) as archive:
            assert_no_assistant_artifacts(archive, sentinels, ciphertexts)
            tables = json.loads(archive.read("manifest.json"))["tables"]
            assert len(tables["medical_records"]) == 1
            assert len(tables["journal_entries"]) == 2
        spool.close()


async def _seed_pending_invitation_proof(client, token, family_id):
    # Exercise the real starter so the row contains the production binding and commitment.
    from app.models.email_challenge import EmailChallenge

    invite = await client.post(
        f"/units/{family_id}/invitations",
        json={"email": "pending-proof@example.com", "role": "member"},
        headers=_auth(token),
    )
    assert invite.status_code == 201, invite.text
    from tests.account_acceptance import valid_acceptance
    from tests.capability_client import invite_post

    started = await invite_post(
        client,
        "/auth/register-and-accept",
        invite.json()["token"],
        {
            "password": "pending-proof-password",
            "display_name": "Pending",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert started.status_code == 202, started.text
    async with db.SessionLocal() as session:
        challenge = await session.get(EmailChallenge, uuid.UUID(started.json()["challenge_id"]))
        assert challenge is not None and challenge.consumed_at is None
        assert challenge.payload and challenge.payload["credential_commitment"]
        return [
            challenge.code_hmac,
            challenge.link_hash,
            challenge.payload["credential_commitment"],
        ]


def _assert_no_invitation_proof(zip_file, secrets):
    forbidden = [
        "claim_grants",
        "email_challenges",
        "credential_commitment",
        "code_hmac",
        "link_hash",
        *secrets,
    ]
    for member in zip_file.namelist():
        assert not any(value in member for value in forbidden)
        # Inspect decompressed entries as well as names: ZIP compression hides leaks in raw bytes.
        data = zip_file.read(member)
        for value in forbidden:
            assert value.encode() not in data, member


# ---------------------------------------------------------------------------
# (a)+(e) portable archive: streamed response + end-to-end round trip
# ---------------------------------------------------------------------------


async def _seed_live_claim_grant(client, mail, owner, family_id):
    from tests.claim_helpers import authorize_claim
    from tests.erasure_helpers import _add_co_member

    claimant = await _add_co_member(
        client, owner, family_id, "archive-claim@example.com", mail=mail
    )
    person = await client.post(
        f"/families/{family_id}/members",
        headers=_auth(owner),
        json={"display_name": "Claim subject", "birth_year": 1990},
    )
    assert person.status_code == 201, person.text
    grant = await authorize_claim(
        client, mail, claimant, family_id, person.json()["id"], issuer=owner
    )
    from app.services.share_link import hash_token

    return (grant["token"], hash_token(grant["token"]))


@pytest.mark.asyncio
@pytest.mark.parametrize("tampered", [False, True], ids=["clean", "tampered-auth"])
async def test_archive_endpoint_streams_zip_and_round_trips(client, tampered, mail):
    token, unit_id, self_id, _ = await _ctx(client, "scale-arch@example.com")
    await _seed(client, token, unit_id, self_id)
    await _seed_operational_audit(unit_id)
    proof_secrets = await _seed_pending_invitation_proof(client, token, unit_id)
    auth_sentinels = await _seed_auth_state(client, token)
    claim_secrets = await _seed_live_claim_grant(client, mail, token, unit_id)

    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "application/zip"
    # Streamed body with an accurate Content-Length and the zip magic.
    assert resp.content[:2] == b"PK"
    assert int(resp.headers["content-length"]) == len(resp.content)

    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        _assert_no_invitation_proof(z, proof_secrets)
        _assert_no_auth_in_zip(z, auth_sentinels)
        _assert_no_invitation_proof(z, claim_secrets)
        names = set(z.namelist())
        assert "manifest.json" in names and "index.html" in names
        # The raw document bytes are present verbatim.
        doc_path = next(n for n in names if n.startswith("documents/"))
        assert z.read(doc_path) == DOC_BYTES
        _assert_no_operational_audit(z)

    # Import into a fresh, separate unit (pre-assigned ids + batched flushes).
    token2, unit2, _, _ = await _ctx(client, "scale-arch-dst@example.com")
    await _seed_auth_state(client, token2)
    async with db.SessionLocal() as session:
        before = await _authority_snapshot(session)
    blob = (
        _tamper_zip(resp.content, _forged_auth_tables(before), portable=True)
        if tampered
        else resp.content
    )
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", blob, "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 200, imp.text
    from sqlalchemy import func

    from app.models.claim_grant import ClaimGrant

    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(ClaimGrant)
                .where(ClaimGrant.family_id == uuid.UUID(unit2))
            )
            == 0
        )
    counts = imp.json()["counts"]
    assert counts["records"] == 1
    assert counts["measurements"] == 1
    assert counts["supplements"] == 1
    assert counts["documents"] == 1
    async with db.SessionLocal() as session:
        await _assert_authority_unchanged(session, before)

    # Fidelity: everything decrypts correctly under the target unit's key (the
    # AADs were computed from the pre-assigned ids before insert).
    h2 = _auth(token2)
    recs = (await client.get(f"/families/{unit2}/records", headers=h2)).json()
    assert any(r["title"] == SECRET_TITLE for r in recs)
    meas = (await client.get(f"/families/{unit2}/measurements", headers=h2)).json()
    assert any(m["value"] == 72.5 for m in meas)
    sups = (await client.get(f"/families/{unit2}/supplements", headers=h2)).json()
    assert any(s["name"] == "Magnesium" for s in sups)


@pytest.mark.asyncio
async def test_archive_viewer_shards_split_and_stay_complete(client, monkeypatch):
    """The viewer's data is sharded, not inlined: a dataset past the byte budget splits
    into several part files, boot indexes every one of them, and the parts together are
    the full dataset. GPS route arrays are the one thing shards drop (nothing offline
    renders them from boot) — data/workouts.json keeps them complete.

    Exercised at a tiny budget via monkeypatch; a real 4 MB split would need ~40k rows.
    """
    from app.export import viewer

    token, unit_id, self_id, _ = await _ctx(client, "scale-shards@example.com")
    await _seed(client, token, unit_id, self_id)
    h = _auth(token)
    batch = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "measurements": [
                {
                    "member_id": self_id,
                    "metric_type": "blood_glucose",
                    "unit": "mmol/L",
                    "value": 4.0 + (i % 30) / 10,
                    "measured_at": f"2026-01-01T{i // 60:02d}:{i % 60:02d}:00Z",
                }
                for i in range(120)
            ]
        },
        headers=h,
    )
    assert batch.status_code == 201, batch.text
    run = await client.post(
        f"/families/{unit_id}/workout-sessions",
        json={
            "member_id": self_id,
            "performed_on": "2026-01-02",
            "activity_type": "running",
            "title": "Riverside",
            "route": [{"lat": 51.5 + i / 1000, "lng": -0.1 + i / 1000} for i in range(25)],
        },
        headers=h,
    )
    assert run.status_code == 201, run.text

    monkeypatch.setattr(viewer, "_SHARD_BYTE_BUDGET", 512)
    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
    )
    assert resp.status_code == 200, resp.text

    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        boot = _shard_payload(z.read("viewer/data/boot.js").decode(), "boot")
        index = {d["key"]: d for d in boot["datasets"]}
        entry = index["measurements"]
        assert len(entry["files"]) > 1, "a tiny budget must split the dataset"
        assert {s["file"] for s in entry["spans"]} == set(entry["files"])

        rows = []
        for part, name in enumerate(entry["files"]):
            payload = _shard_payload(z.read(f"viewer/data/{name}").decode(), "measurements", part)
            rows.extend(payload["rows"])
        full = json.loads(z.read("data/measurements.json"))
        assert len(rows) == entry["rows"] == len(full) == 121  # 120 batched + 1 from _seed
        assert {r["id"] for r in rows} == {r["id"] for r in full}

        # The route rides data/, never a shard.
        workouts = index["workouts"]
        shard = _shard_payload(
            z.read(f"viewer/data/{workouts['files'][0]}").decode(), "workouts", 0
        )
        assert all(w["route"] is None for w in shard["rows"])
        assert any(w["route"] for w in json.loads(z.read("data/workouts.json")))


# ---------------------------------------------------------------------------
# (b) backup v2 zip round trip + legacy v1 restore
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_fixture", ["pre-session-backup", "populated-auth", "tampered-auth"])
@pytest.mark.parametrize("quota", [None, 4], ids=["unlimited", "finite"])
@pytest.mark.parametrize("private", [False, True], ids=["public", "private"])
async def test_backup_v2_zip_round_trip(
    client, db_session, monkeypatch, auth_fixture, mail, quota, private, tmp_path
):
    token, unit_id, self_id, recovery = await _ctx(client, "scale-bk@example.com")
    from app.export.exporter import export_family
    from app.models.connection_code import ConnectionCode
    from app.models.schedule import CalendarEvent
    from app.models.supplement import SupplementIntake, SupplementSpan
    from app.services.connection_codes import connection_code_hash
    from tests.connection_code_support import mint_for

    raw = await mint_for(client, unit_id, _auth(token))
    hashed = connection_code_hash(raw)
    ids = await _seed(client, token, unit_id, self_id)
    # A hostile legacy stored name never reaches a backup member path.
    async with db.SessionLocal() as session:
        await session.execute(
            update(Document)
            .where(Document.id == uuid.UUID(ids["document_id"]))
            .values(filename=L25_HOSTILE_FILENAME)
        )
        await session.commit()
    name = "Zinnia private name" if private else "Magnesium"
    changed_regimen = await client.patch(
        f"/families/{unit_id}/supplements/{ids['supplement_id']}",
        headers=_auth(token),
        json={
            "name": name,
            "dose": 7.5,
            "dose_unit": "mg",
            "notes": "Zinnia private reason",
            "exclude_from_processing": private,
            "started_on": "2026-09-07",
            "reminder_times": ["08:00"],
        },
    )
    assert changed_regimen.status_code == 200, changed_regimen.text
    regimen_before = changed_regimen.json()
    # A stored label/time contradiction ('At night' at 08:00) is restored exactly,
    # never repaired on backup or restore.
    async with db.SessionLocal() as session:
        seeded = await session.get(Supplement, uuid.UUID(ids["supplement_id"]))
        seeded.schedule = {**seeded.schedule, "slots": [{"time": "08:00", "label": "night"}]}
        regimen_before["schedule"] = seeded.schedule
        await session.commit()
    logged = await client.post(
        f"/families/{unit_id}/supplements/{ids['supplement_id']}/log",
        headers=_auth(token),
        json={"taken_on": "2026-09-07", "taken_at": "2026-09-07T07:00:00Z"},
    )
    assert logged.status_code == 201, logged.text
    async with db.SessionLocal() as session:
        before = await session.get(Supplement, uuid.UUID(ids["supplement_id"]))
        ciphertext_before = before.payload_ciphertext
        spans_before = set(
            await session.scalars(
                select(SupplementSpan.id).where(SupplementSpan.supplement_id == before.id)
            )
        )
    await _seed_operational_audit(unit_id)
    proof_secrets = await _seed_pending_invitation_proof(client, token, unit_id)
    auth_sentinels = (
        await _seed_auth_state(client, token) if auth_fixture != "pre-session-backup" else ()
    )
    claim_secrets = await _seed_live_claim_grant(client, mail, token, unit_id)
    user_id, generation, security_sentinels = await seed_account_security(client, token)
    auth_sentinels = (*auth_sentinels, *security_sentinels)

    from app.config import get_settings
    from app.models.family import Family

    monkeypatch.setattr(get_settings(), "archive_import_enabled", False)
    changed = await client.patch(
        f"/families/{unit_id}/records/{ids['record_id']}",
        headers=_auth(token),
        json={"exclude_from_processing": private},
    )
    assert changed.status_code == 200, changed.text
    async with db.SessionLocal() as s:
        family = await s.get(Family, uuid.UUID(unit_id))
        family.member_seats = family.user_seats = quota
        family.storage_quota_bytes = None if quota is None else quota * 1024 * 1024
        await s.commit()
        spool, filename = await create_backup_archive(
            s, uuid.UUID(unit_id), Principal.worker("backup")
        )
        await s.commit()
        await _assert_readable_and_viewer_absence(s, unit_id, auth_sentinels, expected_members=2)
    assert filename.endswith(".zip")
    blob = spool.read()
    spool.close()
    assert blob[:2] == b"PK"
    # Ciphertext-only: no plaintext leaks into the container.
    assert SECRET_TITLE.encode() not in blob
    assert DOC_BYTES not in blob

    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        _assert_no_operational_audit(z)
        _assert_no_invitation_proof(z, proof_secrets)
        _assert_no_auth_in_zip(z, auth_sentinels)
        _assert_no_invitation_proof(z, claim_secrets)
        for entry in z.namelist():
            payload_bytes = z.read(entry)
            for sentinel in (name, "Zinnia private reason", "7.5 mg"):
                assert sentinel.encode() not in payload_bytes
            assert b'"dose"' not in payload_bytes
            assert b'"dose_unit"' not in payload_bytes
        manifest = json.loads(z.read("manifest.json"))
        assert manifest["format"] == "dossiermd.backup.v2"
        assert raw not in json.dumps(manifest)
        assert hashed not in json.dumps(manifest)
        assert "connection_codes" not in manifest["tables"]
        assert_no_account_state(
            [z.read(name).decode() for name in z.namelist() if name.endswith(".json")],
            security_sentinels,
        )
        tables = manifest["tables"]
        assert {r["id"] for r in tables["medical_records"]} == {ids["record_id"]}
        assert {r["id"] for r in tables["measurements"]} == {ids["measurement_id"]}
        assert {r["id"] for r in tables["supplements"]} == {ids["supplement_id"]}
        assert not {"name", "dose", "dose_unit", "notes"} & tables["supplements"][0].keys()
        assert (
            tables["supplements"][0]["payload_ciphertext"]
            == base64.b64encode(ciphertext_before).decode()
        )
        assert tables["supplements"][0]["exclude_from_processing"] is private
        assert tables["supplements"][0]["kind"] == "supplement"
        assert tables["supplements"][0]["schedule"] == regimen_before["schedule"]
        assert [
            (row["id"], row["supplement_id"], row["taken_on"])
            for row in tables["supplement_intakes"]
        ] == [(logged.json()["id"], ids["supplement_id"], "2026-09-07")]
        assert tables["documents"][0]["content_path"] == f"documents/{ids['document_id']}.bin"
        assert "audit_logs" not in tables and "instance_settings" not in tables
        assert z.namelist() == ["manifest.json", f"documents/{ids['document_id']}.bin"]
        async with db.SessionLocal() as session:
            source = await session.get(Document, uuid.UUID(ids["document_id"]))
            source_ciphertext = b"".join([raw async for raw in _blob_chunks(session, source)])
        assert z.read(f"documents/{ids['document_id']}.bin") == source_ciphertext

    if auth_fixture == "tampered-auth":
        async with db.SessionLocal() as session:
            blob = _tamper_zip(blob, _forged_auth_tables(await _authority_snapshot(session)))

    # Restore onto a FRESH instance (separate engine) via the recovery phrase.
    # An independent installation's master key; the recovery phrase is the ONLY bridge.
    from cryptography.exceptions import InvalidTag

    from app.security import boundary
    from app.security.kms import LocalKMS

    original_kms = boundary.get_kms()
    fresh_kms = LocalKMS(b"\x17" * 32)
    async with db.SessionLocal() as session:
        source_key = await session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(unit_id))
        )
        with pytest.raises(InvalidTag):
            fresh_kms.unwrap(source_key.wrapped_dek, aad=f"family:{unit_id}".encode())
    monkeypatch.setattr(boundary, "get_kms", lambda: fresh_kms)
    await _assert_no_restored_authority(db_session)
    if auth_fixture == "tampered-auth":
        from app.backup.limits import BackupValidationError
        from app.models.family import Family

        with pytest.raises(BackupValidationError, match="invalid_backup"):
            await restore_in_scope(
                restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
            )
        assert await db_session.scalar(select(func.count()).select_from(Family)) == 0
        await _assert_no_restored_authority(db_session)
        return
    destination_generation = uuid.uuid4()
    destination_user = User(
        id=user_id,
        email="destination@example.com",
        display_name="T",
        password_hash="destination-credentials",
        totp_enabled=True,
        totp_recovery_generation=destination_generation,
        totp_recovery_acknowledged_at=datetime.datetime(2026, 10, 17, 12),
    )
    db_session.add(destination_user)
    await db_session.commit()
    destination_authority = await _authority_snapshot(db_session)
    restored = await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
    )
    await db_session.refresh(destination_user)
    assert destination_user.totp_recovery_generation == destination_generation
    assert destination_user.totp_recovery_acknowledged_at == datetime.datetime(2026, 10, 17, 12)
    await assert_account_preserved(user_id, generation)
    await db_session.commit()
    await _assert_no_restored_authority(db_session, expected_authority=destination_authority)
    assert str(restored) == unit_id  # family id preserved
    restored_key = await db_session.scalar(select(FamilyKey).where(FamilyKey.family_id == restored))
    with pytest.raises(InvalidTag):
        original_kms.unwrap(restored_key.wrapped_dek, aad=f"family:{unit_id}".encode())
    assert (await db_session.execute(select(ConnectionCode))).scalars().all() == []
    for fmt in ("json", "fhir"):
        exported = json.dumps(
            await export_family(db_session, uuid.UUID(unit_id), Principal.worker("verify"), fmt=fmt)
        )
        assert raw not in exported and hashed not in exported
        assert SECRET_TITLE in exported
    # The readable export is a read lease (shared family lock to commit); end its transaction
    # before the verifying write lease, as the export route and CLI do.
    await db_session.commit()
    from app.models.claim_grant import ClaimGrant

    assert not (await db_session.scalars(select(ClaimGrant))).all()

    # Ids preserved and everything decrypts under the re-keyed DEK.
    async with open_family_cipher(
        db_session, uuid.UUID(unit_id), Principal.worker("verify"), reason="restore-verify"
    ) as cipher:
        rec = await db_session.get(MedicalRecord, uuid.UUID(ids["record_id"]))
        assert rec is not None
        assert (
            cipher.decrypt_str(rec.title_ciphertext, context=rec.aad_context("title_ciphertext"))
            == SECRET_TITLE
        )

        ms = await db_session.get(Measurement, uuid.UUID(ids["measurement_id"]))
        assert ms is not None
        value = json.loads(
            cipher.decrypt_str(ms.value_ciphertext, context=ms.aad_context("value_ciphertext"))
        )
        assert value["value"] == 72.5

        sup = await db_session.get(Supplement, uuid.UUID(ids["supplement_id"]))
        assert sup is not None
        payload = json.loads(
            cipher.decrypt_str(
                sup.payload_ciphertext, context=sup.aad_context("payload_ciphertext")
            )
        )
        assert payload["name"] == name
        assert payload["dose"] == 7.5 and payload["notes"] == "Zinnia private reason"
        assert sup.payload_ciphertext == ciphertext_before
        assert sup.exclude_from_processing is private
        assert sup.schedule == regimen_before["schedule"]
        intake = await db_session.get(SupplementIntake, uuid.UUID(logged.json()["id"]))
        assert intake.supplement_id == sup.id and intake.member_id == sup.member_id
        assert intake.taken_on == datetime.date(2026, 9, 7)
        spans = (
            await db_session.scalars(
                select(SupplementSpan).where(SupplementSpan.supplement_id == sup.id)
            )
        ).all()
        assert {span.id for span in spans} == spans_before
        events = (
            await db_session.scalars(
                select(CalendarEvent).where(CalendarEvent.supplement_id == sup.id)
            )
        ).all()
        assert events
        assert {
            cipher.decrypt_str(
                event.title_ciphertext, context=event.aad_context("title_ciphertext")
            )
            for event in events
        } == {"Supplement reminder" if private else f"Take {name}"}

        doc = (
            await db_session.execute(
                select(Document)
                .where(Document.id == uuid.UUID(ids["document_id"]))
                .options(undefer(Document.content_ciphertext))
            )
        ).scalar_one()
        assert (
            cipher.decrypt(doc.content_ciphertext, context=doc.aad_context("content_ciphertext"))
            == DOC_BYTES
        )
    await _assert_no_restored_authority(db_session, expected_authority=destination_authority)
    await _assert_readable_and_viewer_absence(
        db_session, unit_id, auth_sentinels, expected_members=2
    )
    await _assert_no_restored_authority(db_session, expected_authority=destination_authority)

    # A fresh copy of record must still open after recovery under a different master key.
    from app.export.portable import build_portable_archive

    family = await db_session.get(Family, restored)
    # Installation quotas are deliberately not restored from patient backups.
    assert family.member_seats is family.user_seats is family.storage_quota_bytes is None
    await db_session.commit()
    spool, _ = await build_portable_archive(
        db_session,
        restored,
        Principal.worker("verify"),
        now=datetime.datetime(2026, 10, 20, 12, tzinfo=datetime.UTC),
        export_actor=PolicyActor(None, export_mode="operator"),
    )
    try:
        with zipfile.ZipFile(spool) as archive:
            _assert_no_auth_in_zip(archive, auth_sentinels)
            _assert_no_invitation_proof(archive, proof_secrets)
            _assert_no_invitation_proof(archive, claim_secrets)
            assert {"index.html", "manifest.json", "viewer/data/boot.js"} <= set(archive.namelist())
            rows = json.loads(archive.read("data/records.json"))
            record = next(row for row in rows if row["id"] == ids["record_id"])
            assert record["title"] == SECRET_TITLE
            assert record["excluded_from_processing"] is private
            docs = json.loads(archive.read("data/documents.json"))
            document = next(row for row in docs if row["id"] == ids["document_id"])
            assert archive.read(document["file_path"]) == DOC_BYTES
            assert "This archive opens offline." in archive.read("README.md").decode()
            assert "Settings → Your data → Import archive" not in archive.read("README.md").decode()
        spool.seek(0)
        (tmp_path / "restored-archive.zip").write_bytes(spool.read())
    finally:
        spool.close()
    await _assert_no_restored_authority(db_session, expected_authority=destination_authority)


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_fixture", ["pre-session-backup", "populated-auth", "tampered-auth"])
async def test_backup_v1_json_still_restores(client, db_session, monkeypatch, auth_fixture):
    token, unit_id, self_id, recovery = await _ctx(client, "scale-bk-v1@example.com")
    from app.export.exporter import export_family
    from app.models.connection_code import ConnectionCode
    from app.services.connection_codes import connection_code_hash
    from tests.connection_code_support import mint_for

    raw = await mint_for(client, unit_id, _auth(token))
    hashed = connection_code_hash(raw)
    ids = await _seed(client, token, unit_id, self_id)
    auth_sentinels = (
        await _seed_auth_state(client, token) if auth_fixture != "pre-session-backup" else ()
    )

    user_id, generation, security_sentinels = await seed_account_security(client, token)
    auth_sentinels = (*auth_sentinels, *security_sentinels)

    async with db.SessionLocal() as s:
        v1 = await create_backup(s, uuid.UUID(unit_id), Principal.worker("backup"))
        await s.commit()
    assert v1["format"] == "dossiermd.backup.v1"
    assert raw not in json.dumps(v1) and hashed not in json.dumps(v1)
    _assert_no_auth_state(json.dumps(v1).encode(), auth_sentinels)
    if auth_fixture == "tampered-auth":
        async with db.SessionLocal() as session:
            tables = _forged_auth_tables(await _authority_snapshot(session))
        _inject_auth_manifest(v1, tables)
        # v1 keeps its recognized health collections at the top level.
        v1.update(tables)

    from app.security import boundary
    from app.security.kms import LocalKMS

    monkeypatch.setattr(boundary, "get_kms", lambda: LocalKMS(b"\x17" * 32))

    # The sniffer takes raw bytes and detects JSON (no PK magic).
    await _assert_no_restored_authority(db_session)
    if auth_fixture == "tampered-auth":
        from app.backup.limits import BackupValidationError
        from app.models.family import Family

        with pytest.raises(BackupValidationError, match="invalid_backup"):
            await restore_in_scope(
                restore_backup_archive,
                db_session,
                json.dumps(v1).encode(),
                recovery,
                Principal.worker("restore"),
            )
        assert await db_session.scalar(select(func.count()).select_from(Family)) == 0
        await _assert_no_restored_authority(db_session)
        return
    restored = await restore_in_scope(
        restore_backup_archive,
        db_session,
        json.dumps(v1).encode(),
        recovery,
        Principal.worker("restore"),
    )
    await db_session.commit()
    await assert_account_preserved(user_id, generation)
    await _assert_no_restored_authority(db_session)
    assert str(restored) == unit_id
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.measurement_canonical_repair import canonical_repair_candidates

    async with AsyncSession(db_session.bind, expire_on_commit=False) as discovery:
        assert await canonical_repair_candidates(discovery) == []
    assert (await db_session.execute(select(ConnectionCode))).scalars().all() == []
    exported = json.dumps(
        await export_family(db_session, uuid.UUID(unit_id), Principal.worker("verify"))
    )
    assert raw not in exported and hashed not in exported
    assert SECRET_TITLE in exported
    await db_session.commit()  # end the export's read lease before the verifying write lease

    async with open_family_cipher(
        db_session, uuid.UUID(unit_id), Principal.worker("verify"), reason="restore-verify"
    ) as cipher:
        rec = await db_session.get(MedicalRecord, uuid.UUID(ids["record_id"]))
        assert rec is not None
        assert (
            cipher.decrypt_str(rec.title_ciphertext, context=rec.aad_context("title_ciphertext"))
            == SECRET_TITLE
        )
    await _assert_no_restored_authority(db_session)
    await _assert_readable_and_viewer_absence(
        db_session, unit_id, auth_sentinels, full_health=False
    )
    await _assert_no_restored_authority(db_session)


# ---------------------------------------------------------------------------
# (c) coverage guard: no family-scoped domain silently outside DR
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("model", [Measurement, MeasurementChunk])
def test_measurement_backup_dump_covers_all_model_columns(model):
    from app.backup.archive import _dump_row

    _, excluded, _ = next(entry for entry in BACKUP_TABLES if entry[0] is model)
    dumped = _dump_row(model(), excluded)
    assert "original_unit" in dumped
    assert set(dumped) == set(model.__table__.c.keys()) - excluded
    if model is Measurement:
        assert {
            "canonical_value_ciphertext",
            "canonical_unit",
            "canonical_status",
            "canonical_version",
        } <= set(dumped)
    else:
        assert "canonical_version" in dumped


def test_every_family_scoped_model_is_backed_up_or_explicitly_excluded():
    covered = {model.__tablename__ for model, _, _ in BACKUP_TABLES}
    excluded = set(BACKUP_EXCLUDED_TABLES)
    assert not covered & excluded, "a table can't be both covered and excluded"

    family_scoped = {
        m.class_.__tablename__
        for m in Base.registry.mappers
        if "family_id" in {c.key for c in m.columns}
    }
    missing = family_scoped - covered - excluded
    assert not missing, (
        f"family-scoped table(s) {sorted(missing)} are neither in BACKUP_TABLES nor in "
        "BACKUP_EXCLUDED_TABLES (app/backup/archive.py). Add them to the v2 backup, or "
        "add an explicit exclusion with the reason — data must not silently fall out of "
        "disaster recovery."
    )


def test_every_family_scoped_model_is_archived_or_explicitly_excluded():
    """The portable-archive twin of the backup coverage guard. The archive drifted to
    29 of 48 domains before 2026-07 (sleep, food diary, journal, immunisations, …
    silently missing) — and move-out rides the archive, so a dropped domain there is
    DATA LOSS once a purging retention mode is in play, not just an incomplete zip."""
    covered = set(ARCHIVE_TABLES)  # table -> the data/*.json file its rows land in
    excluded = set(ARCHIVE_EXCLUDED_TABLES)
    assert not covered & excluded, "a table can't be both archived and excluded"

    family_scoped = {
        m.class_.__tablename__
        for m in Base.registry.mappers
        if "family_id" in {c.key for c in m.columns}
    }
    missing = family_scoped - covered - excluded
    assert not missing, (
        f"family-scoped table(s) {sorted(missing)} are neither in ARCHIVE_TABLES nor in "
        "ARCHIVE_EXCLUDED_TABLES (app/export/portable.py). Export+import them in the "
        "portable archive, or add an explicit exclusion with the reason — the archive is "
        "the user's own full copy AND the move-out transport."
    )


# ---------------------------------------------------------------------------
# (f) archive round trip across ALL domains added by the 2026-07 coverage fix
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_archive_round_trips_all_domains(client):
    """One row per previously-missing domain → export → import into a fresh unit →
    decrypt-verify under the target key. Locks the coverage fix end-to-end (fields,
    id remapping, re-encryption), not just the registry drift test."""
    token, unit_id, self_id, _ = await _ctx(client, "scale-arch-all@example.com")
    ids = await _seed(client, token, unit_id, self_id)
    h = _auth(token)

    async def _post(path: str, body: dict) -> dict:
        r = await client.post(f"/families/{unit_id}/{path}", json=body, headers=h)
        assert r.status_code == 201, f"{path}: {r.text}"
        return r.json()

    async def _put(path: str, body: dict) -> dict:
        r = await client.put(f"/families/{unit_id}/{path}", json=body, headers=h)
        assert r.status_code == 200, f"{path}: {r.text}"
        return r.json()

    await _post(
        "sleep-entries",
        {
            "member_id": self_id,
            "night_of": "2026-07-01",
            "duration_min": 451,
            "quality": 4,
            "journal": "slept fine",
        },
    )
    await _post(
        "food-entries",
        {
            "member_id": self_id,
            "logged_on": "2026-07-01",
            "meal": "breakfast",
            "name": "Oats",
            "quantity": 1,
            "serving_unit": "bowl",
            "nutrients": {"calories": 389, "protein_g": 17},
        },
    )
    await _put(
        "nutrition-goal?member_id=" + self_id,
        {"calorie_target": 1800, "protein_g": 90, "carbs_g": 200, "fat_g": 60},
    )
    await _post(
        "meal-presets",
        {"name": "Usual breakfast", "meal": "breakfast", "nutrients": {"calories": 400}},
    )
    await _put(
        "journal-entries",
        {
            "member_id": self_id,
            "entry_date": "2026-07-01",
            "text": "felt fine",
            "mood": 4,
            "tags": ["walk"],
            "record_ids": [ids["record_id"]],
        },
    )
    await _put(
        f"members/{self_id}/social-history",
        {"smoking_status": "former", "smoking_quit_date": "2020-01-01"},
    )
    await _put(f"members/{self_id}/weight-goal", {"target_value": 70, "unit": "kg"})
    await _put(
        "workout-goal?member_id=" + self_id,
        {"weekly_sessions_target": 4, "weekly_active_minutes_target": 200},
    )
    await _post(
        "immunizations",
        {
            "member_id": self_id,
            "vaccine_code": "mmr",
            "dose_number": 2,
            "given_on": "2020-05-01",
            "lot": "L123",
        },
    )
    preg = await _post(
        "pregnancies",
        {"member_id": self_id, "due_date": "2026-12-01", "notes": "midwife notes"},
    )
    await _post(
        "pregnancy-logs",
        {
            "pregnancy_id": preg["id"],
            "kind": "kick_session",
            "started_at": "2026-07-01T10:00:00",
            "count": 12,
        },
    )
    await _post(f"members/{self_id}/intake-submissions", {"answers": {}})

    NEW_KEYS = (
        "sleep_entries",
        "food_entries",
        "nutrition_goals",
        "meal_presets",
        "journal_entries",
        "social_histories",
        "weight_goals",
        "workout_goals",
        "immunizations",
        "pregnancies",
        "pregnancy_logs",
        "intake_submissions",
    )

    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, h, unit_id)
    )
    assert resp.status_code == 200, resp.text
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        manifest = json.loads(z.read("manifest.json"))
        for key in NEW_KEYS:
            assert manifest["counts"][key] == 1, key
            assert f"data/{key}.json" in z.namelist(), key
        journal = json.loads(z.read("data/journal_entries.json"))
        assert journal[0]["record_ids"] == [ids["record_id"]]

    token2, unit2, _, _ = await _ctx(client, "scale-arch-all-dst@example.com")
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", resp.content, "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 200, imp.text
    counts = imp.json()["counts"]
    for key in NEW_KEYS:
        assert counts[key] == 1, key

    fid2 = uuid.UUID(unit2)
    async with db.SessionLocal() as s:

        async def _one(model):
            return (await s.execute(select(model).where(model.family_id == fid2))).scalar_one()

        async with open_family_cipher(
            s, fid2, Principal.worker("verify"), reason="archive-coverage-verify"
        ) as cipher:

            def _payload(row) -> dict:
                return json.loads(
                    cipher.decrypt_str(
                        row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                    )
                )

            se = await _one(SleepEntry)
            assert se.night_of.isoformat() == "2026-07-01"
            sp = _payload(se)
            assert sp["duration_min"] == 451 and sp["quality"] == 4

            fe = await _one(FoodEntry)
            fp = _payload(fe)
            assert fp["name"] == "Oats"
            assert fp["nutrients"]["calories"] == 389

            je = await _one(JournalEntry)
            jp = _payload(je)
            assert jp["text"] == "felt fine" and jp["mood"] == 4
            # The linked condition id was remapped to the freshly-imported record.
            imported_record = await _one(MedicalRecord)
            assert jp["record_ids"] == [str(imported_record.id)]

            sh = await _one(SocialHistory)
            hp = _payload(sh)
            assert hp["smoking_status"] == "former"
            assert hp["smoking_quit_date"] == "2020-01-01"

            imm = await _one(Immunization)
            assert imm.vaccine_code == "mmr" and imm.dose_number == 2
            assert _payload(imm)["lot"] == "L123"

            pg = await _one(Pregnancy)
            assert pg.due_date is not None and pg.due_date.isoformat() == "2026-12-01"
            assert (
                cipher.decrypt_str(pg.notes_ciphertext, context=pg.aad_context("notes_ciphertext"))
                == "midwife notes"
            )
            pl = await _one(PregnancyLog)
            assert pl.pregnancy_id == pg.id  # remap held
            assert _payload(pl)["count"] == 12

            sub = await _one(IntakeSubmission)
            answers = json.loads(
                cipher.decrypt_str(
                    sub.answers_ciphertext, context=sub.aad_context("answers_ciphertext")
                )
            )
            # The API normalises {} through IntakeAnswers into the defaulted shape;
            # the archive must carry that shape through unchanged.
            assert answers.get("conditions") == [] and answers.get("demographics") is None

        ng = await _one(NutritionGoal)
        assert ng.calorie_target == 1800
        wg = await _one(WeightGoal)
        assert wg.target_value == 70 and wg.unit == "kg"
        from app.models.exercise import WorkoutGoal

        wog = await _one(WorkoutGoal)
        assert wog.weekly_active_minutes_target == 200
        mp = await _one(MealPreset)
        assert mp.name == "Usual breakfast"
        await s.commit()


@pytest.mark.asyncio
async def test_old_connector_backup_strips_authority_and_requires_reconnect(
    client, db_session, monkeypatch, frozen_app_clock
):
    import datetime
    from unittest.mock import AsyncMock

    from app.models.family import Membership, Role
    from app.models.feature_flag import FeatureFlag
    from app.models.integration import Integration
    from app.services import oauth_health
    from app.services.integrations import sync_integration

    _, family, member, recovery = await _ctx(client, "legacy-connector-backup@example.com")
    principal = Principal.worker("backup-connector-test")
    bundle = {
        "access_token": "AT",
        "refresh_token": "RT",
        "x_user_id": 42,
        "expires_at": (frozen_app_clock + datetime.timedelta(days=1)).isoformat(),
    }
    async with db.SessionLocal() as session:
        row = Integration(
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            provider="polar",
            credentials_ciphertext=b"",
        )
        session.add(row)
        await session.flush()
        await oauth_health.store_bundle(session, row, bundle, principal)
        await session.commit()
        integration_id, ciphertext = row.id, row.credentials_ciphertext
        spool, _ = await create_backup_archive(session, uuid.UUID(family), principal)
        archived = spool.read()
        spool.close()
    # Construct an older v2 manifest that carries all 17 legacy operational values.
    with zipfile.ZipFile(io.BytesIO(archived)) as zipped:
        contents = {name: zipped.read(name) for name in zipped.namelist()}
    manifest = json.loads(contents["manifest.json"])
    old_row = manifest["tables"]["integrations"][0]
    old_row.update(
        {
            "connected_by_user_id": str(uuid.uuid4()),
            "sidecar_user_id": str(uuid.uuid4()),
            "health_source_id": str(uuid.uuid4()),
            "registration_state": "registered",
            "registered_at": "2026-09-01T00:00:00Z",
            "sync_state": "retrying",
            "sync_generation": 7,
            "sync_attempt_id": str(uuid.uuid4()),
            "sync_started_at": "2026-09-01T00:00:00Z",
            "sync_lease_expires_at": "2026-09-01T00:04:00Z",
            "sync_window_start": "2026-08-30T00:00:00Z",
            "sync_window_end": "2026-09-01T00:00:00Z",
            "last_extracted_at": "2026-09-01T00:00:00Z",
            "provider_coverage": "unknown",
            "next_attempt_at": "2026-09-01T01:00:00Z",
            "consecutive_failures": 3,
            "sync_error_code": "provider_rate_limited",
        }
    )
    contents["manifest.json"] = json.dumps(manifest).encode()
    legacy = io.BytesIO()
    with zipfile.ZipFile(legacy, "w") as zipped:
        for name, data in contents.items():
            zipped.writestr(name, data)
    restored_family = await restore_in_scope(
        restore_backup_archive, db_session, legacy.getvalue(), recovery, principal
    )
    await db_session.commit()
    assert await replay_restored(db_session) == 1  # The restore/replay fence before any sync.
    assert str(restored_family) == family
    restored = await db_session.get(Integration, integration_id)
    assert restored is not None and restored.credentials_ciphertext != ciphertext
    assert restored.status == "disabled"
    assert restored.aad_context("credentials_ciphertext") == (
        f"integration:{integration_id}|credentials_ciphertext".encode()
    )
    assert await oauth_health._load_bundle(db_session, restored, principal) == {}
    await db_session.commit()  # End the recovery-read boundary before sync pre-locks.
    assert "sync_state" not in Integration.__table__.columns
    fetch = AsyncMock(return_value=oauth_health.FetchResult(samples=[], failures=[]))
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    monkeypatch.setattr(
        oauth_health, "register_polar_user", AsyncMock(return_value="already_registered")
    )
    monkeypatch.setattr(oauth_health, "is_enabled", lambda provider: provider == "polar")
    # Polar is rollout-held by default. Even with policy allowed, restore must
    # remain disabled/actorless until the explicit reconnect below supplies a grant.
    flag = await db_session.scalar(
        select(FeatureFlag).where(FeatureFlag.key == "integration_polar")
    )
    if flag is None:
        flag = FeatureFlag(key="integration_polar", default_enabled=False)
        db_session.add(flag)
    flag.rules = {"allow": {"families": [str(restored_family)]}}
    await db_session.commit()
    assert await sync_integration(db_session, restored, principal) == 0
    await db_session.commit()
    assert restored.status == "disabled" and restored.last_synced_at is None
    assert restored.connected_by_user_id is None
    fetch.assert_not_awaited()

    # Deliberate reconnect supplies a new grant and reactivates the existing ID.
    reconnecting = User(
        id=uuid.uuid4(),
        email="destination-connector@example.com",
        display_name="Destination owner",
        password_hash="destination-credentials",
    )
    db_session.add(reconnecting)
    await db_session.flush()
    db_session.add(
        Membership(
            family_id=restored_family,
            user_id=reconnecting.id,
            role=Role.owner,
        )
    )
    await db_session.commit()
    restored.status = "active"
    restored.connected_by_user_id = reconnecting.id
    await oauth_health.store_bundle(
        db_session, restored, {**bundle, "access_token": "NEW"}, principal
    )
    await db_session.commit()
    assert await sync_integration(db_session, restored, principal) == 0
    await db_session.commit()
    assert restored.status == "active" and restored.last_synced_at is not None
    assert fetch.await_count == 1


async def _seed_connector_activity(client, family, member):
    from app.services.connector_activity import upsert_pulled_night, upsert_pulled_workout
    from tests.test_connector_activity import night, workout

    async with db.SessionLocal() as session:
        args = dict(
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            provider="oura",
            principal=Principal.worker("archive-test"),
        )
        await upsert_pulled_night(session, night=night(), **args)
        await upsert_pulled_workout(session, workout=workout(), **args)
        session.add(
            Integration(
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                provider="oura",
                credentials_ciphertext=b"",
                unavailable="workout",
                coverage_withheld="sleep",
                connected_at=datetime.datetime(2024, 1, 2, tzinfo=datetime.UTC),
            )
        )
        await session.commit()


async def test_connector_activity_portable_round_trip(client):
    token, family, member, _ = await _ctx(client, "activity-portable@example.com")
    await _seed_connector_activity(client, family, member)
    response = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        nights = json.loads(archive.read("data/sleep_entries.json"))
        workouts = json.loads(archive.read("data/workouts.json"))
        assert nights[0]["source_app"] == "Oura"
        assert workouts[0]["source_app"] == "Oura" and workouts[0]["external_id"] == "oura:1"
        assert workouts[0]["total_distance_m"] == 5000
        assert workouts[0]["moving_seconds"] is None and workouts[0]["elapsed_seconds"] == 3600
        assert workouts[0]["calories"] == 350.5
        # The fingerprint is replay bookkeeping, not part of the copy of record.
        assert "vendor_sha256" not in nights[0] and "vendor_sha256" not in workouts[0]
        assert "data/integrations.json" not in archive.namelist()
    token2, target, _, _ = await _ctx(client, "activity-portable-target@example.com")
    imported = await client.post(
        f"/families/{target}/archive/import",
        headers=_auth(token2),
        files={"file": ("activity.zip", response.content, "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    nights2 = (
        await client.get(
            f"/families/{target}/sleep-entries",
            headers=_auth(token2),
            params={"start": "2024-01-01", "end": "2024-02-01"},
        )
    ).json()
    workouts2 = (
        await client.get(f"/families/{target}/workout-sessions", headers=_auth(token2))
    ).json()
    assert nights2[0]["source_app"] == "Oura" and nights2[0]["duration_min"] == 180
    assert nights2[0]["stages"][0]["stage"] == "light"
    assert workouts2[0]["source_app"] == "Oura" and workouts2[0]["external_id"] == "oura:1"
    assert workouts2[0]["total_distance_m"] == 5000 and workouts2[0]["elapsed_seconds"] == 3600
    assert workouts2[0]["calories"] == 350.5 and workouts2[0]["moving_seconds"] is None
    assert workouts2[0]["id"] != workouts[0]["id"]  # portable import remaps AAD-bound ids
    # No fingerprint rode the archive: the first replay into the importing family rewrites
    # the row once (same identity, same values), and every replay after that is a no-op.
    from app.services.connector_activity import upsert_pulled_workout
    from tests.test_connector_activity import workout

    async with db.SessionLocal() as session:
        target_member = uuid.UUID(workouts2[0]["member_id"])
        for expected in ("updated", "unchanged"):
            assert (
                await upsert_pulled_workout(
                    session,
                    family_id=uuid.UUID(target),
                    member_id=target_member,
                    provider="oura",
                    workout=workout(),
                    principal=Principal.worker("archive-test"),
                )
                == expected
            )
        await session.commit()


async def test_connector_activity_old_portable_archive_without_provenance_still_imports(client):
    token, family, member, _ = await _ctx(client, "activity-old-archive@example.com")
    await _seed_connector_activity(client, family, member)
    response = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    buf = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(response.content)) as original,
        zipfile.ZipFile(buf, "w") as old,
    ):
        for name in original.namelist():
            content = original.read(name)
            if name in {"data/sleep_entries.json", "data/workouts.json"}:
                rows = json.loads(content)
                for row in rows:
                    row.pop("source_app", None)
                    row.pop("external_id", None)
                content = json.dumps(rows).encode()
            old.writestr(name, content)
    token2, target, _, _ = await _ctx(client, "activity-old-target@example.com")
    result = await client.post(
        f"/families/{target}/archive/import",
        headers=_auth(token2),
        files={"file": ("old.zip", buf.getvalue(), "application/zip")},
    )
    assert result.status_code == 200, result.text
    rows = (await client.get(f"/families/{target}/workout-sessions", headers=_auth(token2))).json()
    assert rows[0]["source_app"] is None and rows[0]["external_id"] is None


async def test_connector_activity_encrypted_backup_preserves_columns_and_aad(client, db_session):
    from app.models.exercise import WorkoutSession

    token, family, member, recovery = await _ctx(client, "activity-backup@example.com")
    await _seed_connector_activity(client, family, member)
    async with db.SessionLocal() as session:
        spool, _ = await create_backup_archive(
            session, uuid.UUID(family), Principal.worker("backup")
        )
        await session.commit()
    blob = spool.read()
    spool.close()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        night_row = manifest["tables"]["sleep_entries"][0]
        workout_row = manifest["tables"]["workout_sessions"][0]
        integration_row = manifest["tables"]["integrations"][0]
        assert night_row["source_app"] == "Oura"
        assert (workout_row["source_app"], workout_row["external_id"]) == ("Oura", "oura:1")
        assert integration_row["unavailable"] == "workout"
        assert str(integration_row["connected_at"]).startswith("2024-01-02")
        assert "Evening run" not in json.dumps(manifest)
    await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    stored = await db_session.get(WorkoutSession, uuid.UUID(workout_row["id"]))
    saved_night = await db_session.get(SleepEntry, uuid.UUID(night_row["id"]))
    restored = await db_session.get(Integration, uuid.UUID(integration_row["id"]))
    assert restored.unavailable == "workout" and restored.coverage_withheld == "sleep"
    assert restored.connected_at.date() == datetime.date(2024, 1, 2)
    assert stored.source_app == saved_night.source_app == "Oura"
    assert stored.external_id == "oura:1"
    async with open_family_cipher(
        db_session, uuid.UUID(family), Principal.worker("verify"), reason="verify connector backup"
    ) as cipher:
        payload = json.loads(
            cipher.decrypt_str(
                stored.payload_ciphertext, context=stored.aad_context("payload_ciphertext")
            )
        )
        assert payload["title"] == "Evening run" and payload["calories"] == 350.5
        assert isinstance(payload["vendor_sha256"], str) and len(payload["vendor_sha256"]) == 64
        payload = json.loads(
            cipher.decrypt_str(
                saved_night.payload_ciphertext,
                context=saved_night.aad_context("payload_ciphertext"),
            )
        )
        assert (payload["duration_min"], payload["duration_basis"]) == (180, "device")
        assert "in_bed_min" not in payload
        assert isinstance(payload["vendor_sha256"], str) and len(payload["vendor_sha256"]) == 64


pytestmark = pytest.mark.usefixtures("host_restore_runner")


async def _seed_operational_audit(unit_id):
    from app.models.audit import AuditLog
    from app.models.instance_setting import InstanceSetting
    from tests.test_audit_repair import seed_legacy

    async with db.SessionLocal() as session:
        row_id = await seed_legacy(session, uuid.UUID("a1000000-0000-0000-0000-000000000001"))
        row = await session.get(AuditLog, row_id)
        row.family_id = uuid.UUID(unit_id)
        session.add(
            InstanceSetting(
                key="audit_text_repair_v1",
                value={"version": 1, "cursor": str(row_id), "processed": 0, "complete": False},
            )
        )
        await session.commit()


def _assert_no_operational_audit(archive):
    for path in archive.namelist():
        payload = archive.read(path)
        assert b"PATIENT_PHI_SENTINEL" not in payload
        assert b"audit_text_repair_v1" not in payload
    assert not any(path.startswith("data/audit") for path in archive.namelist())


def test_audit_evidence_remains_operational_not_portable():
    from app.services.erasure.sweep import ERASE_EXCLUDED_TABLES
    from app.services.retention import RETENTION_RULES

    assert "audit_logs" in BACKUP_EXCLUDED_TABLES
    assert "audit_logs" in ARCHIVE_EXCLUDED_TABLES
    assert all(
        model.__tablename__ not in ("audit_logs", "instance_settings")
        for model, _, _ in BACKUP_TABLES
    )
    assert "audit_logs" not in ARCHIVE_TABLES and "instance_settings" not in ARCHIVE_TABLES
    assert "audit_logs" in ERASE_EXCLUDED_TABLES
    assert RETENTION_RULES["audit_logs"].action == "existing"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["legacy", "stale", "current"])
async def test_canonical_restore_classifies_serialized_backup(
    client, db_session, monkeypatch, kind
):
    import base64

    from app.models.clinical_data_repair import ClinicalDataRepairState
    from app.models.measurement import MeasurementRollupState

    token, family, member, recovery = await _ctx(client, f"canonical-{kind}@example.com")
    ids = await _seed(client, token, family, member)
    from tests.test_clinical_correctness import FIXTURE, seed_clinical_readings

    await seed_clinical_readings(client, token, family, member)
    import zstandard

    from app.models.measurement import MetricType, ObservationSource
    from app.security import kms as kms_mod
    from app.security.kms import LocalKMS
    from app.services.measurement import _chunk_samples, write_measurement_value
    from app.services.measurement_codec import ChunkSample

    at = datetime.datetime(2026, 9, 10, tzinfo=datetime.UTC)
    for metric, unit, value, value2 in [
        ("blood_pressure", "kPa", 16, 10),
        ("other", " cups ", 2, None),
    ]:
        response = await client.post(
            f"/families/{family}/measurements",
            headers=_auth(token),
            json={
                "member_id": member,
                "metric_type": metric,
                "custom_metric": "Scoops" if metric == "other" else None,
                "unit": unit,
                "value": value,
                "value2": value2,
                "notes": "original note",
                "measured_at": at.isoformat(),
            },
        )
        assert response.status_code == 201, response.text
    async with db.SessionLocal() as source:
        async with open_family_cipher(
            source, uuid.UUID(family), Principal.worker("test"), reason="backup chunk fixture"
        ) as cipher:
            unsupported = Measurement(
                id=uuid.uuid4(),
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                metric_type=MetricType.blood_glucose,
                unit="cups",
                measured_at=at,
                value_ciphertext=b"",
            )
            from app.services.measurement import MeasurementValue

            write_measurement_value(
                cipher,
                unsupported,
                reading=MeasurementValue(90.091, None, "original note"),
                mode="archive",
            )
            source.add(unsupported)
            for fmt in (1, 2):
                chunk = MeasurementChunk(
                    id=uuid.uuid4(),
                    family_id=uuid.UUID(family),
                    member_id=uuid.UUID(member),
                    metric_type=MetricType.blood_glucose,
                    unit="mg/dL",
                    original_unit="MG/DL",
                    source=ObservationSource.device,
                    day=at.date(),
                    start_at=at,
                    end_at=at,
                    count=1,
                    payload_ciphertext=b"",
                )
                if fmt == 2:
                    write_measurement_value(cipher, chunk, samples=[ChunkSample(at, 90.091, None)])
                else:
                    payload = {
                        "fmt": 1,
                        "t0": int(at.timestamp() * 1_000_000),
                        "dt": [],
                        "v": [90.091],
                        "v2": None,
                    }
                    chunk.payload_ciphertext = cipher.encrypt(
                        zstandard.ZstdCompressor().compress(json.dumps(payload).encode()),
                        context=chunk.aad_context("payload_ciphertext"),
                    )
                source.add(chunk)
            await source.flush()
        await source.commit()
    from app.services.measurement_canonical_repair import backfill_measurement_canonical

    async with db.SessionLocal() as source:
        result = await backfill_measurement_canonical(
            source, uuid.UUID(family), Principal.worker("test")
        )
        assert result["phase"] == "complete"
    async with db.SessionLocal() as source:
        spool, _ = await create_backup_archive(
            source, uuid.UUID(family), Principal.worker("backup")
        )
        blob = spool.read()
        spool.close()
        await source.commit()
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        entries = {name: z.read(name) for name in z.namelist()}
    manifest = json.loads(entries["manifest.json"])
    serialized = next(
        row for row in manifest["tables"]["measurements"] if row["id"] == ids["measurement_id"]
    )
    original_raw = base64.b64decode(serialized["value_ciphertext"])
    original_canonical = base64.b64decode(serialized["canonical_value_ciphertext"])
    originals = {row["id"]: dict(row) for row in manifest["tables"]["measurements"]}
    # Model the older serializer's v1 representation after the source repair completed.
    async with db.SessionLocal() as source:
        async with open_family_cipher(
            source, uuid.UUID(family), Principal.worker("test"), reason="legacy backup fixture"
        ) as cipher:
            serialized_chunk = manifest["tables"]["measurement_chunks"][0]
            chunk = await source.get(MeasurementChunk, uuid.UUID(serialized_chunk["id"]))
            old_payload = {
                "fmt": 1,
                "t0": int(at.timestamp() * 1_000_000),
                "dt": [],
                "v": [90.091],
                "v2": None,
            }
            serialized_chunk["payload_ciphertext"] = base64.b64encode(
                cipher.encrypt(
                    zstandard.ZstdCompressor().compress(json.dumps(old_payload).encode()),
                    context=chunk.aad_context("payload_ciphertext"),
                )
            ).decode()
            serialized_chunk["canonical_version"] = None
        await source.commit()
    original_chunks = {row["id"]: dict(row) for row in manifest["tables"]["measurement_chunks"]}
    for row in manifest["tables"]["measurements"] + manifest["tables"]["measurement_chunks"]:
        if kind == "legacy":
            for key in tuple(row):
                if key.startswith("canonical_") or key == "original_unit":
                    del row[key]
        elif kind == "stale":
            row["canonical_version"] = 99
    manifest["tables"]["clinical_data_repair_state"] = [
        {
            "family_id": family,
            "repair_key": "measurement_canonical_v1",
            "phase": "complete",
            "registry_version": 1,
            "processed_count": 999,
        }
    ]
    entries["manifest.json"] = json.dumps(manifest).encode()
    rewritten = io.BytesIO()
    with zipfile.ZipFile(rewritten, "w") as z:
        for name, payload in entries.items():
            z.writestr(name, payload)
    # Recovery rewrap succeeds with a completely different local master key.
    monkeypatch.setattr(kms_mod, "_kms", LocalKMS(b"R" * 32))
    # Operational checkpoints are excluded authority, rejected before any mutation.
    from app.backup.limits import BackupValidationError
    from app.models.family import Family

    with pytest.raises(BackupValidationError, match="invalid_backup"):
        await restore_in_scope(
            restore_backup_archive,
            db_session,
            rewritten.getvalue(),
            recovery,
            Principal.worker("restore"),
        )
    assert await db_session.scalar(select(func.count()).select_from(Family)) == 0
    del manifest["tables"]["clinical_data_repair_state"]
    entries["manifest.json"] = json.dumps(manifest).encode()
    rewritten = io.BytesIO()
    with zipfile.ZipFile(rewritten, "w") as z:
        for name, payload in entries.items():
            z.writestr(name, payload)
    restored_id = await restore_in_scope(
        restore_backup_archive,
        db_session,
        rewritten.getvalue(),
        recovery,
        Principal.worker("restore"),
    )
    await db_session.commit()
    restored = await db_session.get(Measurement, uuid.UUID(ids["measurement_id"]))
    assert restored.value_ciphertext == original_raw
    if kind == "current":
        assert restored.canonical_status == "ready" and restored.canonical_version == 1
        assert restored.canonical_value_ciphertext == original_canonical
    else:
        assert restored.canonical_status == "pending" and restored.canonical_version is None
        assert restored.canonical_value_ciphertext is None
    state = await db_session.scalar(
        select(MeasurementRollupState).where(MeasurementRollupState.family_id == restored_id)
    )
    assert state.version == 0 and state.rebuilding is False
    [catalog_state] = list(
        await db_session.scalars(
            select(ClinicalDataRepairState).where(ClinicalDataRepairState.family_id == restored_id)
        )
    )
    # Operational measurement progress is not restored. Catalogue inventory starts
    # a new destination-local pass even when this backup contains no coded allergies.
    assert catalog_state.repair_key == "condition_catalog_tree_nut_v1"
    assert catalog_state.phase == "pending" and catalog_state.cursor is None
    assert catalog_state.processed_count == catalog_state.changed_count == 0
    assert catalog_state.ambiguous_count == catalog_state.private_skipped_count == 0

    # Pending reads derive through the existing boundary without certifying repair.
    from app.services.measurement import read_series, rollup_coverage
    from tests.test_clinical_correctness import CLINICAL_BOUNDS

    async with open_family_cipher(
        db_session, restored_id, Principal.worker("test"), reason="pending restore read"
    ) as cipher:
        series = await read_series(
            db_session,
            family_id=restored_id,
            cipher=cipher,
            metric_type=MetricType.blood_glucose,
            start=datetime.datetime.fromisoformat(CLINICAL_BOUNDS["start"]),
            end=datetime.datetime.fromisoformat(CLINICAL_BOUNDS["end"]),
        )
        assert [v.canonical_value for _, v in series.items] == [3.9, 5, 7, 10, 12]
    assert not (await rollup_coverage(db_session, restored_id))["complete"]

    chunk_originals = []
    async with open_family_cipher(
        db_session, restored_id, Principal.worker("test"), reason="verify restored pairs"
    ) as cipher:
        for row in await db_session.scalars(
            select(Measurement).where(Measurement.family_id == restored_id)
        ):
            original = originals[str(row.id)]
            assert row.original_unit == (None if kind == "legacy" else original["original_unit"])
            if row.metric_type == MetricType.other:
                assert row.unit == "cups"
                assert row.original_unit == (None if kind == "legacy" else "cups")
            assert row.value_ciphertext == base64.b64decode(original["value_ciphertext"])
            assert row.notes_ciphertext == (
                base64.b64decode(original["notes_ciphertext"])
                if original["notes_ciphertext"]
                else None
            )
            if row.notes_ciphertext:
                assert (
                    cipher.decrypt_str(
                        row.notes_ciphertext, context=row.aad_context("notes_ciphertext")
                    )
                    == "original note"
                )
            assert row.canonical_status == (
                original["canonical_status"] if kind == "current" else "pending"
            )
        for chunk in await db_session.scalars(
            select(MeasurementChunk)
            .where(MeasurementChunk.family_id == restored_id)
            .options(undefer(MeasurementChunk.payload_ciphertext))
        ):
            original = original_chunks[str(chunk.id)]
            assert chunk.original_unit == (None if kind == "legacy" else original["original_unit"])
            assert chunk.original_unit == (None if kind == "legacy" else "MG/DL")
            assert chunk.payload_ciphertext == base64.b64decode(original["payload_ciphertext"])
            current = kind == "current" and original["canonical_version"] == 1
            assert chunk.canonical_version == (1 if current else 0)
            assert _chunk_samples(cipher, chunk)[0].canonical_value == (5 if current else None)
            chunk_originals.extend(
                (sample.measured_at, sample.value, sample.value2, sample.original_unit)
                for sample in _chunk_samples(cipher, chunk)
            )
    from app.security.rotation import rotate_family_dek
    from app.services.measurement import list_daily_rollups, rollup_coverage

    await db_session.commit()
    result = await backfill_measurement_canonical(
        db_session, restored_id, Principal.worker("test"), batch_size=1
    )
    assert (
        result["phase"] == "complete"
        and not result["pending_rows"]
        and not result["pending_chunks"]
    )
    assert result["custom"] == (0 if kind == "current" else 1)
    assert result["unconvertible"] == (0 if kind == "current" else 1)
    db_session.expire_all()
    for row in await db_session.scalars(
        select(Measurement).where(Measurement.family_id == restored_id)
    ):
        original = originals[str(row.id)]
        assert row.value_ciphertext == base64.b64decode(original["value_ciphertext"])
        assert row.notes_ciphertext == (
            base64.b64decode(original["notes_ciphertext"]) if original["notes_ciphertext"] else None
        )
    async with open_family_cipher(
        db_session, restored_id, Principal.worker("test"), reason="verify repaired chunks"
    ) as cipher:
        repaired_originals = []
        for chunk in await db_session.scalars(
            select(MeasurementChunk)
            .where(MeasurementChunk.family_id == restored_id)
            .options(undefer(MeasurementChunk.payload_ciphertext))
        ):
            assert chunk.canonical_version == 1
            samples = _chunk_samples(cipher, chunk)
            assert all(sample.canonical_value == 5 for sample in samples)
            repaired_originals.extend(
                (sample.measured_at, sample.value, sample.value2, sample.original_unit)
                for sample in samples
            )
        assert sorted(chunk_originals, key=repr) == sorted(repaired_originals, key=repr)
    cov = await rollup_coverage(db_session, restored_id)
    assert cov["version"] == 3 and cov["complete"] and not cov["rebuilding"]
    for grain in ("hour", "day"):
        buckets = await list_daily_rollups(
            db_session, restored_id, None, None, Principal.worker("test"), grain=grain
        )
        assert buckets and all(payload["v"] == 3 for _, payload in buckets)
    await db_session.commit()
    await rotate_family_dek(db_session, restored_id, Principal.worker("test"))
    await db_session.commit()
    db_session.expire_all()
    async with open_family_cipher(
        db_session, restored_id, Principal.worker("test"), reason="verify rotated restore"
    ) as cipher:
        for row in await db_session.scalars(
            select(Measurement).where(Measurement.family_id == restored_id)
        ):
            assert (
                json.loads(
                    cipher.decrypt_str(
                        row.value_ciphertext, context=row.aad_context("value_ciphertext")
                    )
                )["value"]
                is not None
            )
            if row.canonical_value_ciphertext:
                pair = json.loads(
                    cipher.decrypt_str(
                        row.canonical_value_ciphertext,
                        context=row.canonical_aad_context("canonical_value_ciphertext"),
                    )
                )
                assert pair["value"] > 0
                if row.metric_type == MetricType.blood_pressure:
                    assert pair == {
                        "value": pytest.approx(120.00992),
                        "value2": pytest.approx(75.0062),
                    }
        for chunk in await db_session.scalars(
            select(MeasurementChunk)
            .where(MeasurementChunk.family_id == restored_id)
            .options(undefer(MeasurementChunk.payload_ciphertext))
        ):
            assert _chunk_samples(cipher, chunk)[0].value == 90.091

    # The restored and rotated family emits the very same complete canonical oracle.
    from app.export.portable import build_portable_archive
    from app.services.feature_flags import PolicyActor
    from tests.test_viewer_emit import shard_payload

    await db_session.commit()  # the export prepares before any write lock
    assert (
        await replay_restored(db_session) == 1
    )  # The restore/replay fence before the guarded export.
    spool, _ = await build_portable_archive(
        db_session,
        restored_id,
        Principal.worker("test"),
        now=datetime.datetime.fromisoformat(FIXTURE["as_of"]),
        export_actor=PolicyActor(None, export_mode="operator"),
    )
    try:
        with zipfile.ZipFile(spool) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["schema_version"] == 6
            assert manifest["measurement_units"]["registry_version"] == 1
            rows = json.loads(archive.read("data/measurements.json"))
            clinical = sorted(
                (
                    r
                    for r in rows
                    if r["metric_type"] == "blood_glucose"
                    and r["measured_at"].startswith("2026-10")
                ),
                key=lambda r: r["measured_at"],
            )
            assert [r["value"] for r in clinical] == [3.9, 90.091, 7, 180.182, 12]
            assert [r["canonical_value"] for r in clinical] == [3.9, 5, 7, 10, 12]
            boot = shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
            emitted = [
                row
                for d in boot["datasets"]
                if d["key"] == "measurements"
                for part, name in enumerate(d["files"])
                for row in shard_payload(
                    archive.read("viewer/data/" + name).decode(), "measurements", part
                )["rows"]
            ]
            assert {(r["id"], r["value"], r["canonical_value"]) for r in emitted} == {
                (r["id"], r["value"], r["canonical_value"]) for r in rows
            }
    finally:
        spool.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [Measurement, MeasurementChunk], ids=["row", "chunk"])
@pytest.mark.parametrize("omit_unit", [True, False], ids=["omitted", "null"])
async def test_backup_restores_measurement_without_unit(client, db_session, model, omit_unit):
    from app.models.measurement import MetricType, ObservationSource
    from app.services.measurement import MeasurementValue, _chunk_samples, write_measurement_value
    from app.services.measurement_codec import ChunkSample

    _, family, member, recovery = await _ctx(client, "restore-null-unit@example.com")
    family_id, member_id, row_id = uuid.UUID(family), uuid.UUID(member), uuid.uuid4()
    at = datetime.datetime(2026, 9, 10, tzinfo=datetime.UTC)
    is_chunk = model is MeasurementChunk
    target = model(
        id=row_id,
        family_id=family_id,
        member_id=member_id,
        metric_type=MetricType.weight,
        unit=None,
        source=ObservationSource.device,
        **(
            dict(day=at.date(), start_at=at, end_at=at, count=1, payload_ciphertext=b"")
            if is_chunk
            else dict(measured_at=at, value_ciphertext=b"")
        ),
    )
    async with db.SessionLocal() as source:
        async with open_family_cipher(
            source, family_id, Principal.worker("test"), reason="backup null-unit fixture"
        ) as cipher:
            if is_chunk:
                write_measurement_value(
                    cipher, target, samples=[ChunkSample(at, 70.0, None)], mode="archive"
                )
            else:
                write_measurement_value(
                    cipher, target, reading=MeasurementValue(70.0, None, None), mode="archive"
                )
            source.add(target)
        await source.commit()
        spool, _ = await create_backup_archive(source, family_id, Principal.worker("backup"))
        blob = spool.read()
        spool.close()
        await source.commit()

    rewritten = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(rewritten, "w") as dst:
        manifest = json.loads(src.read("manifest.json"))
        serialized = manifest["tables"][model.__tablename__][0]
        assert serialized["unit"] is None
        if omit_unit:
            del serialized["unit"]
        for name in src.namelist():
            dst.writestr(
                name, json.dumps(manifest).encode() if name == "manifest.json" else src.read(name)
            )
    assert (
        await restore_in_scope(
            restore_backup_archive,
            db_session,
            rewritten.getvalue(),
            recovery,
            Principal.worker("restore"),
        )
        == family_id
    )
    await db_session.commit()
    restored = await db_session.scalar(
        select(model).where(model.id == row_id).options(undefer("*"))
    )
    assert restored.unit is None and restored.original_unit is None
    assert restored.canonical_version == 1
    async with open_family_cipher(
        db_session, family_id, Principal.worker("test"), reason="verify null-unit restore"
    ) as cipher:
        if is_chunk:
            assert restored.payload_ciphertext == target.payload_ciphertext
            assert _chunk_samples(cipher, restored) == [
                ChunkSample(
                    at,
                    70.0,
                    None,
                    canonical_value=70.0,
                    canonical_unit="kg",
                    canonical_status="ready",
                    canonical_version=1,
                )
            ]
        else:
            assert restored.value_ciphertext == target.value_ciphertext
            assert restored.canonical_value_ciphertext == target.canonical_value_ciphertext
            assert json.loads(
                cipher.decrypt_str(
                    restored.value_ciphertext, context=restored.aad_context("value_ciphertext")
                )
            ) == {"value": 70.0, "value2": None}
            assert json.loads(
                cipher.decrypt_str(
                    restored.canonical_value_ciphertext,
                    context=restored.canonical_aad_context("canonical_value_ciphertext"),
                )
            ) == {"value": 70.0, "value2": None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provenance,want",
    [
        ("clinical prose", None),
        ("x" * 257, None),
        (" kilograms ", "kilograms"),
        ({"nested": "untrusted prose"}, None),
        ("kg\x00", None),
    ],
)
async def test_backup_restore_drops_tampered_plaintext_provenance(
    client, db_session, provenance, want
):
    token, family, member, recovery = await _ctx(
        client, f"restore-provenance-{uuid.uuid4().hex}@example.com"
    )
    ids = await _seed(client, token, family, member)
    async with db.SessionLocal() as source:
        spool, _ = await create_backup_archive(
            source, uuid.UUID(family), Principal.worker("backup")
        )
        blob = spool.read()
        spool.close()
        await source.commit()
    rewritten = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(rewritten, "w") as dst:
        manifest = json.loads(src.read("manifest.json"))
        measurement = next(
            r for r in manifest["tables"]["measurements"] if r["id"] == ids["measurement_id"]
        )
        original_ciphertext = measurement["value_ciphertext"]
        measurement["original_unit"] = provenance
        for name in src.namelist():
            dst.writestr(
                name, json.dumps(manifest).encode() if name == "manifest.json" else src.read(name)
            )
    await restore_in_scope(
        restore_backup_archive,
        db_session,
        rewritten.getvalue(),
        recovery,
        Principal.worker("restore"),
    )
    await db_session.commit()
    restored = await db_session.get(Measurement, uuid.UUID(ids["measurement_id"]))
    assert restored.original_unit == want
    assert base64.b64encode(restored.value_ciphertext).decode() == original_ciphertext


def test_receipts_remain_operational_not_patient_shards():
    assert "inbound_addresses" in BACKUP_EXCLUDED_TABLES
    assert "inbound_addresses" in ARCHIVE_EXCLUDED_TABLES
    assert "inbound_addresses" not in ARCHIVE_TABLES
    assert "inbound_addresses" not in {model.__tablename__ for model, _, _ in BACKUP_TABLES}


@pytest.mark.parametrize("format_version", ["v1", "v2"])
@pytest.mark.parametrize("current", [False, True], ids=["pre-consent", "current-receipt"])
async def test_inbound_receipts_never_restore_authority(
    client, db_session, monkeypatch, format_version, current
):
    from app.config import get_settings
    from app.security import boundary
    from app.security.kms import LocalKMS
    from tests.inbound_consent_helpers import (
        DOC_BYTES as EMAIL_BYTES,
    )
    from tests.inbound_consent_helpers import (
        assert_no_authority_bytes,
        assert_restore_has_no_inbound_authority,
        seed_inbound_state,
    )

    token, family_id, member_id, recovery = await _ctx(client, "inbound-restore@example.com")
    monkeypatch.setattr(get_settings(), "inbound_address_domain", "in.example.test")
    user, old_address, document_id = await seed_inbound_state(
        token, family_id, member_id, current=current
    )
    async with db.SessionLocal() as source:
        if format_version == "v1":
            payload = json.dumps(
                await create_backup(source, uuid.UUID(family_id), Principal.worker("backup"))
            ).encode()
            assert_no_authority_bytes(payload)
        else:
            spool, _ = await create_backup_archive(
                source, uuid.UUID(family_id), Principal.worker("backup")
            )
            payload = spool.read()
            spool.close()
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                for name in archive.namelist():
                    assert_no_authority_bytes(archive.read(name))
        await source.commit()
    # Restore uses only the recovery phrase, on a different installation's KMS.
    monkeypatch.setattr(boundary, "get_kms", lambda: LocalKMS(b"\x17" * 32))
    await restore_in_scope(
        restore_backup_archive, db_session, payload, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    await assert_restore_has_no_inbound_authority(db_session, user, old_address)
    doc = await db_session.scalar(
        select(Document)
        .where(Document.id == document_id)
        .options(undefer(Document.content_ciphertext))
    )
    assert doc.document_type.value == "email"
    async with open_family_cipher(
        db_session, uuid.UUID(family_id), Principal.worker("verify"), reason="restored filed Email"
    ) as cipher:
        assert (
            cipher.decrypt(doc.content_ciphertext, context=doc.aad_context("content_ciphertext"))
            == EMAIL_BYTES
        )


async def _catalog_coding_backup(client, private):
    """Seed actual stored coding, including a pre-package row and a null concept."""
    token, family, member, recovery = await _ctx(client, "catalog-backup@example.com")
    for title, code in [
        ("Tree nut allergy", "Z91.018"),
        ("Milk allergy", "Z91.011"),
        ("Old tree nut history", "Z91.011"),
        ("My nut history", "Z91.011"),
        ("Uncoded history", None),
    ]:
        response = await client.post(
            f"/families/{family}/records",
            json={
                "member_id": member,
                "record_type": "allergy",
                "title": title,
                "body": "Fictional backup context",
                "occurred_on": "2020-04-03",
                "code_system": "icd10" if code else None,
                "code": code,
                # A display without a code is not coding (422 invalid_record_coding).
                "code_display": (
                    ("Tree nut allergy" if title == "Old tree nut history" else title)
                    if code
                    else None
                ),
                "exclude_from_processing": private,
            },
            headers=_auth(token),
        )
        assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        owner = await session.get(FamilyMember, uuid.UUID(member))
        principal = Principal.user(str(owner.user_id))
        rows = list(await session.scalars(select(MedicalRecord)))
        expected = {}
        async with open_family_cipher(
            session, uuid.UUID(family), principal, reason="test backup coding"
        ) as cipher:
            for row in rows:
                title = cipher.decrypt_str(
                    row.title_ciphertext, context=row.aad_context("title_ciphertext")
                )
                if title == "Old tree nut history":
                    row.title_ciphertext = cipher.encrypt_str(
                        "Tree nut allergy", context=row.aad_context("title_ciphertext")
                    )
                    title = "Tree nut allergy"
                expected[str(row.id)] = {
                    "title": title,
                    "concept": row.concept_ciphertext,
                    "title_bytes": row.title_ciphertext,
                    "code_system": row.code_system,
                    "version": row.content_version,
                    "aad": row.aad_context("title_ciphertext"),
                    "private": row.exclude_from_processing,
                    "payload": json.loads(
                        cipher.decrypt_str(
                            row.concept_ciphertext, context=row.aad_context("concept_ciphertext")
                        )
                    )
                    if row.concept_ciphertext
                    else None,
                }
        await session.commit()
    return family, recovery, principal, expected


@pytest.mark.asyncio
@pytest.mark.parametrize("format_version", ["v1", "v2"])
@pytest.mark.parametrize("private", [False, True])
async def test_backup_preserves_record_coding_across_fresh_instance_restore(
    client, db_session, monkeypatch, format_version, private
):
    from app.backup import archive as archive_mod
    from app.security import kms as kms_mod
    from app.security.kms import LocalKMS

    family, recovery, principal, originals = await _catalog_coding_backup(client, private)
    # Backup is ciphertext-only, including private records; it must never open a cipher.
    with monkeypatch.context() as patch:

        def unexpected_cipher(*args, **kwargs):
            pytest.fail("backup must not decrypt family data")

        patch.setattr(archive_mod, "open_family_cipher", unexpected_cipher)
        async with db.SessionLocal() as session:
            if format_version == "v1":
                manifest = await create_backup(session, uuid.UUID(family), principal)
                blob = json.dumps(manifest).encode()
                dumped_rows = manifest["records"]
            else:
                spool, _ = await create_backup_archive(session, uuid.UUID(family), principal)
                try:
                    blob = spool.read()
                finally:
                    spool.close()
                with zipfile.ZipFile(io.BytesIO(blob)) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                dumped_rows = manifest["tables"]["medical_records"]
            await session.commit()
    assert len(dumped_rows) == len(originals)
    for dumped in dumped_rows:
        original = originals[dumped["id"]]
        assert dumped["code_system"] == original["code_system"]
        concept_bytes = (
            base64.b64decode(dumped["concept_ciphertext"]) if dumped["concept_ciphertext"] else None
        )
        assert concept_bytes == original["concept"]
        assert "code" not in dumped and "display" not in dumped and "title" not in dumped
        assert dumped["exclude_from_processing"] is private
        assert dumped["content_version"] == original["version"]
    manifest_bytes = json.dumps(manifest).encode()
    for plaintext in (
        b"Tree nut allergy",
        b"Milk allergy",
        b"Fictional backup context",
        b"Z91.018",
        b"Z91.011",
    ):
        assert plaintext not in manifest_bytes

    monkeypatch.setattr(kms_mod, "_kms", LocalKMS(b"R" * 32))
    restored = await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    assert str(restored) == family
    from app.models.audit import AuditAction, AuditLog
    from app.services.condition_catalog_repair import TREE_NUT_RULE_VERSION, catalog_repair_counts

    counts = await catalog_repair_counts(db_session, restored)
    assert counts.phase == "pending" and not counts.counts_complete and counts.scanned == 0
    assert "clinical_data_repair_state" not in manifest.get("tables", {})
    assert "instance_settings" not in manifest.get("tables", {})
    expected_codes = {}
    async with open_family_cipher(
        db_session, restored, principal, reason="own restored coding"
    ) as cipher:
        for identity, original in originals.items():
            row = await db_session.get(MedicalRecord, uuid.UUID(identity))
            assert row is not None and row.aad_context("title_ciphertext") == original["aad"]
            changed = (
                not private
                and original["title"] == "Tree nut allergy"
                and original["payload"]["code"] == "Z91.011"
            )
            assert (row.concept_ciphertext != original["concept"]) is changed
            assert row.title_ciphertext == original["title_bytes"]
            assert row.content_version == original["version"] + int(changed)
            assert row.exclude_from_processing is private
            assert row.code_system == original["code_system"]
            assert (
                cipher.decrypt_str(
                    row.title_ciphertext, context=row.aad_context("title_ciphertext")
                )
                == original["title"]
            )
            assert (
                cipher.decrypt_str(row.body_ciphertext, context=row.aad_context("body_ciphertext"))
                == "Fictional backup context"
            )
            payload = (
                json.loads(
                    cipher.decrypt_str(
                        row.concept_ciphertext, context=row.aad_context("concept_ciphertext")
                    )
                )
                if row.concept_ciphertext
                else None
            )
            expected = (
                {**original["payload"], "code": "Z91.018"} if changed else original["payload"]
            )
            assert payload == expected
            expected_codes[identity] = expected["code"] if expected else None
    audits = list(
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.action == AuditAction.record_update,
                AuditLog.reason == TREE_NUT_RULE_VERSION,
            )
        )
    )
    assert len(audits) == (0 if private else 1)
    restored_audit = await db_session.scalar(
        select(AuditLog).where(AuditLog.action == AuditAction.backup_restore)
    )
    assert restored_audit.reason == f"Restored backup; catalogue corrections: {0 if private else 1}"
    await db_session.commit()
    assert (
        await replay_restored(db_session) == 1
    )  # The restore/replay fence before the guarded export.

    # Real portable collector and emitter preserve actual stored coding, including private originals.
    from app.export.exporter import export_family
    from app.export.portable import build_portable_archive
    from app.services.feature_flags import PolicyActor

    spool, _ = await build_portable_archive(
        db_session,
        restored,
        Principal.worker("archive"),
        export_actor=PolicyActor(None, export_mode="operator"),
    )
    try:
        with zipfile.ZipFile(spool) as archive:
            rows = json.loads(archive.read("data/records.json"))
            assert {row["id"]: row["code"] for row in rows} == expected_codes
            boot = _shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
            entry = next(item for item in boot["datasets"] if item["key"] == "records")
            emitted = []
            for part, name in enumerate(entry["files"]):
                emitted.extend(
                    _shard_payload(archive.read(f"viewer/data/{name}").decode(), "records", part)[
                        "rows"
                    ]
                )
            assert {row["id"]: row["code"] for row in emitted} == expected_codes
            assert all("catalog_repair_status" not in row for row in [*rows, *emitted])
            assert "clinical_data_repair_state" not in archive.namelist()
    finally:
        spool.close()
    for fmt in ("json", "fhir"):
        output = await export_family(db_session, restored, principal, fmt=fmt)
        encoded = json.dumps(output)
        assert "Tree nut allergy" in encoded
        assert "catalog_repair_status" not in encoded
        if fmt == "json":
            # The readable export now carries each record's stored coding.
            assert {row["id"]: row["code"] for row in output["records"]} == expected_codes


@pytest.mark.asyncio
async def test_pre_coding_v1_backup_restores_without_optional_fields(
    client, db_session, monkeypatch
):
    from app.security import kms as kms_mod
    from app.security.kms import LocalKMS

    family, recovery, principal, originals = await _catalog_coding_backup(client, True)
    async with db.SessionLocal() as session:
        archive = await create_backup(session, uuid.UUID(family), principal)
        await session.commit()
    for row in archive["records"]:
        row.pop("code_system", None)
        row.pop("concept_ciphertext", None)
    monkeypatch.setattr(kms_mod, "_kms", LocalKMS(b"R" * 32))
    restored = await restore_in_scope(
        restore_backup_archive,
        db_session,
        json.dumps(archive).encode(),
        recovery,
        Principal.worker("restore"),
    )
    await db_session.commit()
    async with open_family_cipher(
        db_session, restored, principal, reason="own old v1 records"
    ) as cipher:
        for identity, original in originals.items():
            row = await db_session.get(MedicalRecord, uuid.UUID(identity))
            assert row is not None and row.aad_context("title_ciphertext") == original["aad"]
            assert row.code_system is None and row.concept_ciphertext is None
            assert (
                cipher.decrypt_str(
                    row.title_ciphertext, context=row.aad_context("title_ciphertext")
                )
                == original["title"]
            )
            assert (
                cipher.decrypt_str(row.body_ciphertext, context=row.aad_context("body_ciphertext"))
                == "Fictional backup context"
            )
    await db_session.commit()


def prepackage_backup_fixture():
    """Seal a fixed 0179 manifest, without dumping today's ORM schema."""
    import base64
    import os
    from pathlib import Path

    from app.security.envelope import FamilyCipher
    from app.security.recovery import wrap_dek

    manifest = json.loads(
        (Path(__file__).parent / "fixtures/legacy_prepackage_backup.json").read_text()
    )
    fid = uuid.UUID(manifest["family"]["id"])
    phrase = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"
    dek = os.urandom(32)
    salt, wrapped = wrap_dek(dek, phrase, fid)

    def b64(value):
        return base64.b64encode(value).decode()

    manifest["key"] = {"recovery_salt": b64(salt), "recovery_wrapped_dek": b64(wrapped)}
    cipher = FamilyCipher(family_id=str(fid), _dek=bytearray(dek))
    try:
        measurement = manifest["tables"]["measurements"][0]
        measurement["value_ciphertext"] = b64(
            cipher.encrypt_str(
                json.dumps({"value": 61, "value2": None}),
                context=field_aad("measurement", measurement["id"], "value_ciphertext"),
            )
        )
        integration = manifest["tables"]["integrations"][0]
        ciphertext = cipher.encrypt_str(
            json.dumps({"access_token": "synthetic-test-only"}),
            context=field_aad("integration", integration["id"], "credentials_ciphertext"),
        )
        integration["credentials_ciphertext"] = b64(ciphertext)
    finally:
        cipher.close()
    return manifest, phrase, ciphertext


@pytest.mark.asyncio
@pytest.mark.parametrize("hostile", [False, True, "malformed-actor"])
async def test_prepackage_backup_roundtrip_preserves_history_but_no_authority(
    db_session, monkeypatch, frozen_app_clock, hostile
):
    from unittest.mock import AsyncMock

    from app.models.assistant import (
        AssistantMessage,
        AssistantThread,
        AssistantThreadSource,
        AssistantThreadSubject,
    )
    from app.security import kms
    from app.security.kms import LocalKMS
    from app.services import oauth_health
    from app.services.integrations import sync_integration

    manifest, phrase, ciphertext = prepackage_backup_fixture()
    if hostile:
        manifest["tables"]["integrations"][0].update(
            connected_by_user_id="not-an-actor"
            if hostile == "malformed-actor"
            else str(uuid.uuid4()),
            status="active",
        )
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest))
    # Recovery works under a new installation master key, independent of the
    # original server. The fixed fixture carries only the recovery-wrapped DEK.
    monkeypatch.setattr(kms, "_kms", LocalKMS(b"\x01" * 32))
    principal = Principal.worker("prepackage-test")
    fid = await restore_in_scope(
        restore_backup_archive, db_session, zipped.getvalue(), phrase, principal
    )
    await db_session.commit()
    original = manifest["tables"]["integrations"][0]
    row = await db_session.get(Integration, uuid.UUID(original["id"]))
    assert row.id == uuid.UUID(original["id"])
    assert row.credentials_ciphertext != ciphertext
    assert row.connected_by_user_id is None and row.status == "disabled"
    from app.models.family import FamilyMember

    person = await db_session.get(
        FamilyMember, uuid.UUID(manifest["tables"]["family_members"][0]["id"])
    )
    assert person.user_id is None and person.journal_author_user_id is None
    for model in (AssistantThread, AssistantMessage, AssistantThreadSubject, AssistantThreadSource):
        assert not (await db_session.execute(select(model.id))).all()
    assert row.aad_context("credentials_ciphertext") == (
        f"integration:{row.id}|credentials_ciphertext".encode()
    )
    async with open_family_cipher(
        db_session, fid, principal, reason="verify synthetic recovery"
    ) as cipher:
        assert (
            json.loads(
                cipher.decrypt_str(
                    row.credentials_ciphertext, context=row.aad_context("credentials_ciphertext")
                )
            )
            == {}
        )
        reading = await db_session.get(
            Measurement, uuid.UUID(manifest["tables"]["measurements"][0]["id"])
        )
        assert (
            json.loads(
                cipher.decrypt_str(
                    reading.value_ciphertext, context=reading.aad_context("value_ciphertext")
                )
            )["value"]
            == 61
        )
        assert reading.measured_at.replace(
            tzinfo=reading.measured_at.tzinfo or datetime.UTC
        ).astimezone(datetime.UTC) == datetime.datetime.fromisoformat("2026-10-17T18:30:00+00:00")
    await db_session.commit()
    opens, vendor = (
        AsyncMock(side_effect=AssertionError("must not open restored credentials")),
        AsyncMock(),
    )
    monkeypatch.setattr(oauth_health, "_load_bundle", opens)
    monkeypatch.setattr(oauth_health, "fetch_readings", vendor)
    assert await sync_integration(db_session, row, principal) == 0
    opens.assert_not_awaited()
    vendor.assert_not_awaited()
    spool, _ = await create_backup_archive(db_session, fid, principal)
    with zipfile.ZipFile(spool) as z:
        saved = json.loads(z.read("manifest.json"))
    spool.close()
    assert "connected_by_user_id" not in saved["tables"]["integrations"][0]
    assert "instance_settings" not in saved["tables"]
    for name in (
        "assistant_threads",
        "assistant_messages",
        "assistant_thread_subjects",
        "assistant_thread_sources",
    ):
        assert name not in saved["tables"]


async def _legacy_repair_backup(client, format_version, *, count=1, corrupt_private=False):
    from tests.test_condition_catalog_repair import seed_legacy_records

    _, family, member, recovery = await _ctx(client, "restore-catalog-pages@example.com")
    fid = uuid.UUID(family)
    public = await seed_legacy_records(fid, uuid.UUID(member), count=count)
    [private] = await seed_legacy_records(fid, uuid.UUID(member), private=True, first_id=10000)
    async with db.SessionLocal() as session:
        if corrupt_private:
            row = await session.get(MedicalRecord, private)
            row.title_ciphertext = row.concept_ciphertext = b"private-invalid-ciphertext"
            await session.commit()
        if format_version == "v1":
            manifest = await create_backup(session, fid, Principal.worker("backup"))
            blob = json.dumps(manifest).encode()
        else:
            spool, _ = await create_backup_archive(session, fid, Principal.worker("backup"))
            try:
                blob = spool.read()
            finally:
                spool.close()
        await session.commit()
    return fid, recovery, blob, public, private


@pytest.mark.parametrize("format_version", ["v1", "v2"])
async def test_restored_catalog_pages_exclude_private_ciphertext_and_close_before_commit(
    client, db_session, monkeypatch, format_version
):
    from contextlib import asynccontextmanager

    from app.models.audit import AuditAction, AuditLog
    from app.models.instance_setting import InstanceSetting
    from app.security import boundary
    from app.security.kms import LocalKMS
    from app.services import condition_catalog_repair as repair

    fid, recovery, blob, public, private = await _legacy_repair_backup(
        client, format_version, count=201, corrupt_private=True
    )
    # A local last-sweep marker is historical, not a gate on a newly restored family.
    db_session.add(
        InstanceSetting(key=repair.TREE_NUT_RULE_VERSION, value={"state": "complete", "version": 1})
    )
    await db_session.commit()
    monkeypatch.setattr(boundary, "get_kms", lambda: LocalKMS(b"R" * 32))
    ciphers, page_sizes = [], []
    # Restore opens ONE transaction-local cipher and every repair page
    # reuses it (``family_cipher_scope(cipher=...)``) — two KMS calls whatever the size.
    original = repair.family_cipher_scope
    original_page = repair.normalise_restored_catalog_batch

    @asynccontextmanager
    async def opened(*args, **kwargs):
        assert kwargs.get("cipher") is not None  # the restore's cipher, never a new unwrap
        async with original(*args, **kwargs) as cipher:
            ciphers.append(cipher)
            decrypt = cipher.decrypt_str

            def checked(value, **options):
                assert value != b"private-invalid-ciphertext"
                return decrypt(value, **options)

            monkeypatch.setattr(cipher, "decrypt_str", checked)
            yield cipher

    async def page(*args, **kwargs):
        cursor, changed = await original_page(*args, **kwargs)
        page_sizes.append(changed)
        return cursor, changed

    monkeypatch.setattr(repair, "family_cipher_scope", opened)
    monkeypatch.setattr(repair, "normalise_restored_catalog_batch", page)
    # sqlite legacy transaction mode needs a physical BEGIN before SAVEPOINT.
    from sqlalchemy import text

    await db_session.execute(text("BEGIN"))
    assert (
        await restore_in_scope(
            restore_backup_archive, db_session, blob, recovery, repair.REPAIR_PRINCIPAL
        )
        == fid
    )
    assert page_sizes == [200, 1]
    # One cipher for both pages, closed before the restore's commit returned.
    assert len(ciphers) == 2 and ciphers[0] is ciphers[1] and ciphers[0]._closed
    assert (await repair.catalog_repair_counts(db_session, fid)).phase == "pending"
    assert (
        await db_session.get(MedicalRecord, private)
    ).concept_ciphertext == b"private-invalid-ciphertext"
    assert (
        list(
            await db_session.scalars(
                select(MedicalRecord.content_version).where(MedicalRecord.id.in_(public))
            )
        )
        == [8] * 201
    )
    audit = await db_session.scalar(
        select(AuditLog).where(AuditLog.action == AuditAction.backup_restore)
    )
    assert audit.reason == "Restored backup; catalogue corrections: 201"
    # Caller rollback drops every page, its attribution and inventory together.
    await db_session.rollback()
    from app.models.family import Family

    assert await db_session.get(Family, fid) is None
    assert await db_session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid)) is None
    assert await db_session.scalar(select(AuditLog).where(AuditLog.family_id == fid)) is None


@pytest.mark.parametrize("format_version", ["v1", "v2"])
async def test_restore_refuses_existing_family_without_resetting_catalog_state(
    client, format_version
):
    from app.backup.limits import BackupValidationError
    from tests.test_condition_catalog_repair import backfill, status, stored_snapshot

    fid, recovery, blob, public, private = await _legacy_repair_backup(client, format_version)
    await backfill(fid)
    counts = await status(fid)
    before = [await stored_snapshot(rid) for rid in [*public, private]]
    async with db.SessionLocal() as session:
        with pytest.raises(BackupValidationError, match="restore_unavailable"):
            await restore_in_scope(
                restore_backup_archive, session, blob, recovery, Principal.worker("restore")
            )
        await session.rollback()
    assert await status(fid) == counts
    assert [await stored_snapshot(rid) for rid in [*public, private]] == before


@pytest.mark.parametrize("format_version", ["v1", "v2"])
async def test_restore_rejects_forged_repair_completion(
    client, db_session, monkeypatch, format_version
):
    from app.backup.limits import BackupValidationError
    from app.models.family import Family
    from app.security import recovery as recovery_module

    fid, recovery, blob, _, _ = await _legacy_repair_backup(client, format_version)
    if format_version == "v1":
        manifest = json.loads(blob)
        manifest["clinical_data_repair_state"] = [{"phase": "complete"}]
        manifest["instance_settings"] = [{"state": "complete"}]
        forged = json.dumps(manifest).encode()
    else:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        manifest["tables"]["clinical_data_repair_state"] = [{"phase": "complete"}]
        manifest["tables"]["instance_settings"] = [{"state": "complete"}]
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
        forged = out.getvalue()

    def unexpected(*args, **kwargs):
        pytest.fail("forged operational state must be rejected before recovery preparation")

    monkeypatch.setattr(recovery_module, "prepare_recovery_unwrap", unexpected)
    with pytest.raises(BackupValidationError, match="invalid_backup"):
        await restore_in_scope(
            restore_backup_archive, db_session, forged, recovery, Principal.worker("restore")
        )
    assert await db_session.get(Family, fid) is None
    assert await db_session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid)) is None


@pytest.mark.parametrize("format_version", ["v1", "v2"])
async def test_failed_catalog_restore_rolls_back_records_audits_and_pending_state(
    client, db_session, monkeypatch, format_version
):
    from sqlalchemy import text

    from app.models.audit import AuditLog
    from app.models.clinical_data_repair import ClinicalDataRepairState
    from app.models.family import Family
    from app.models.instance_setting import InstanceSetting
    from app.services import condition_catalog_repair as repair

    fid, recovery, blob, _, _ = await _legacy_repair_backup(client, format_version)
    original = repair.mark_catalog_repair_pending

    async def fail_after_pending(session, family_id):
        await original(session, family_id)
        await session.flush()
        raise RuntimeError("injected catalog failure")

    monkeypatch.setattr(repair, "mark_catalog_repair_pending", fail_after_pending)
    await db_session.execute(text("BEGIN"))
    # The caller's unrelated work survives a failed restore savepoint.
    db_session.add(InstanceSetting(key="catalog-test-caller", value={"kept": True}))
    await db_session.flush()
    with pytest.raises(RuntimeError, match="injected catalog failure"):
        await restore_in_scope(
            restore_backup_archive, db_session, blob, recovery, Principal.worker("restore")
        )
    await db_session.commit()
    assert await db_session.get(Family, fid) is None
    assert await db_session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid)) is None
    assert (
        await db_session.scalar(select(MedicalRecord).where(MedicalRecord.family_id == fid)) is None
    )
    assert (
        await db_session.scalar(
            select(ClinicalDataRepairState).where(ClinicalDataRepairState.family_id == fid)
        )
        is None
    )
    assert await db_session.scalar(select(AuditLog).where(AuditLog.family_id == fid)) is None
    assert (await db_session.get(InstanceSetting, "catalog-test-caller")).value == {"kept": True}


def test_public_intake_receipts_are_explicitly_excluded_operational_authority():
    from app.backup.archive import BACKUP_EXCLUDED_TABLES
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES

    reason = "Operational capability-submit receipts; links and replay authority never survive backup/portable restore."
    assert BACKUP_EXCLUDED_TABLES["intake_submit_receipts"] == reason
    assert ARCHIVE_EXCLUDED_TABLES["intake_submit_receipts"] == reason


# --- The operator realm never rides a patient artifact -----------------------------

OPERATOR_TABLES = frozenset(
    {
        "admin_users",
        "admin_webauthn_credentials",
        "admin_enrollment_capabilities",
        "admin_webauthn_challenges",
        "admin_session_assurance",
        "admin_step_up_receipts",
        "admin_security_notices",
    }
)
OPERATOR_EXCLUSION_REASON = (
    "Operator console identities, factors and sessions; never restored or exported with "
    "family health data."
)


def test_operator_realm_has_exact_portability_exclusions():
    from app.export.portable import _DATA_KEYS
    from app.services.retention import RETENTION_RULES

    for name in OPERATOR_TABLES:
        assert BACKUP_EXCLUDED_TABLES.get(name) == OPERATOR_EXCLUSION_REASON, name
        assert ARCHIVE_EXCLUDED_TABLES.get(name) == OPERATOR_EXCLUSION_REASON, name
        assert RETENTION_RULES[name].reason, name
    assert "instance_settings" in BACKUP_EXCLUDED_TABLES
    assert "instance_settings" in ARCHIVE_EXCLUDED_TABLES
    assert OPERATOR_TABLES.isdisjoint(model.__tablename__ for model, _, _ in BACKUP_TABLES)
    assert OPERATOR_TABLES.isdisjoint(ARCHIVE_TABLES)
    assert OPERATOR_TABLES.isdisjoint(_DATA_KEYS)


async def _operator_snapshot(session):
    return {
        name: [
            dict(row)
            for row in (
                await session.execute(
                    select(Base.metadata.tables[name]).order_by(
                        *Base.metadata.tables[name].primary_key.columns
                    )
                )
            ).mappings()
        ]
        for name in sorted(OPERATOR_TABLES)
    }


async def _seed_operator_realm():
    """Real services and signed UV proof: one enrolled operator, one live capability."""
    from app.services.admin_factors import hash_enrollment_capability
    from app.services.admin_sessions import record_operator_notice_locked
    from tests.operator_cases import (
        HOSTED,
        NOW,
        VirtualOperatorAuthenticator,
        admin_context,
        enroll,
        provision_with_capability,
    )

    key = VirtualOperatorAuthenticator()
    async with db.SessionLocal() as session:
        enrolled = await provision_with_capability(session, email="operator-boundary@example.test")
        binding = await admin_context(session)
        await enroll(session, enrolled, key, binding, HOSTED)
        pending = await provision_with_capability(session, email="operator-pending@example.test")
        await record_operator_notice_locked(
            session,
            admin_id=enrolled.admin_id,
            session_id=None,
            kind="signin",
            event_key=f"signin:{uuid.uuid4()}",
            now=NOW,
        )
        await session.commit()
        before = await _operator_snapshot(session)
        await session.commit()
    assert before["admin_webauthn_credentials"] and before["admin_enrollment_capabilities"]
    sentinels = (
        enrolled.capability,
        pending.capability,
        hash_enrollment_capability(pending.capability),
        key.credential_id,
        base64.b64encode(key.cose_key).decode(),
        "operator-boundary@example.test",
        "operator-pending@example.test",
    )
    return sentinels, before


def _assert_no_operator_state(data: bytes, sentinels, *, json_member: bool = True):
    __tracebackhide__ = True
    leaked = [value for value in sentinels if value.encode() in data]
    if json_member:
        leaked += [name for name in OPERATOR_TABLES if f'"{name}"'.encode() in data]
    assert not leaked, "Operator realm state leaked into a patient artifact"


@pytest.mark.asyncio
async def test_operator_realm_is_absent_from_patient_artifacts(client):
    from app.export.exporter import export_family

    token, family_id, self_id, _ = await _ctx(client, "operator-family@example.com")
    await _seed(client, token, family_id, self_id)
    sentinels, before = await _seed_operator_realm()
    async with db.SessionLocal() as session:
        spool, _ = await create_backup_archive(
            session, uuid.UUID(family_id), Principal.worker("backup")
        )
        await session.commit()
        v1 = await create_backup(session, uuid.UUID(family_id), Principal.worker("backup"))
        await session.commit()
        readable = [
            await export_family(session, uuid.UUID(family_id), Principal.worker("verify"), fmt=fmt)
            for fmt in ("json", "fhir")
        ]
        await session.commit()
    try:
        with zipfile.ZipFile(spool) as archive:
            assert OPERATOR_TABLES.isdisjoint(json.loads(archive.read("manifest.json"))["tables"])
            for name in archive.namelist():
                _assert_no_operator_state(
                    archive.read(name), sentinels, json_member=name.endswith(".json")
                )
    finally:
        spool.close()
    _assert_no_operator_state(json.dumps(v1).encode(), sentinels)
    for data in readable:
        _assert_no_operator_state(json.dumps(data).encode(), sentinels)
    reply = await client.get(
        f"/families/{family_id}/archive",
        headers=await proof_headers(client, _auth(token), family_id),
    )
    assert reply.status_code == 200, reply.text
    with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
        for name in archive.namelist():
            _assert_no_operator_state(
                archive.read(name), sentinels, json_member=name.endswith(".json")
            )
    async with db.SessionLocal() as session:
        assert await _operator_snapshot(session) == before


def _forged_operator_tables(before):
    """Clone the real operator rows with fresh identities, ready to inject into a payload."""
    from app.backup.archive import _encode_value

    replacements: dict[uuid.UUID, uuid.UUID] = {}
    tables = {}
    for name, rows in before.items():
        if rows:
            tables[name] = [
                {
                    key: _encode_value(
                        replacements.setdefault(value, uuid.uuid4())
                        if isinstance(value, uuid.UUID)
                        else value
                    )
                    for key, value in row.items()
                }
                for row in rows
            ]
    assert {"admin_users", "admin_webauthn_credentials"} <= tables.keys()
    return tables


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["v1", "v2"])
async def test_injected_operator_rows_are_rejected_before_restore_writes(client, db_session, fmt):
    from app.backup.limits import BackupValidationError
    from app.models.family import Family

    token, family_id, self_id, recovery = await _ctx(client, f"operator-{fmt}@example.com")
    await _seed(client, token, family_id, self_id)
    _, before = await _seed_operator_realm()
    forged = _forged_operator_tables(before)
    async with db.SessionLocal() as session:
        if fmt == "v1":
            payload = await create_backup(session, uuid.UUID(family_id), Principal.worker("backup"))
            await session.commit()
            payload.update(forged)  # v1 keeps its collections at the top level
            blob = json.dumps(payload).encode()
        else:
            spool, _ = await create_backup_archive(
                session, uuid.UUID(family_id), Principal.worker("backup")
            )
            await session.commit()
            source = spool.read()
            spool.close()
            out = io.BytesIO()
            with (
                zipfile.ZipFile(io.BytesIO(source)) as archive,
                zipfile.ZipFile(out, "w") as target,
            ):
                manifest = json.loads(archive.read("manifest.json"))
                manifest["tables"].update(forged)
                manifest.setdefault("counts", {}).update(
                    {name: len(rows) for name, rows in forged.items()}
                )
                for member in archive.infolist():
                    target.writestr(
                        member,
                        json.dumps(manifest).encode()
                        if member.filename == "manifest.json"
                        else archive.read(member),
                    )
            blob = out.getvalue()
    # Restore onto a FRESH instance: nothing at all may be written, operator rows least.
    with pytest.raises(BackupValidationError, match="invalid_backup"):
        await restore_backup_archive(db_session, blob, recovery, Principal.worker("restore"))
    await db_session.rollback()
    assert await db_session.scalar(select(func.count()).select_from(Family)) == 0
    for name in OPERATOR_TABLES:
        assert (
            await db_session.scalar(select(func.count()).select_from(Base.metadata.tables[name]))
            == 0
        ), name
    async with db.SessionLocal() as session:
        assert await _operator_snapshot(session) == before


@pytest.mark.asyncio
async def test_portable_import_ignores_injected_operator_rows(client):
    token, family_id, self_id, _ = await _ctx(client, "operator-portable@example.com")
    await _seed(client, token, family_id, self_id)
    _, before = await _seed_operator_realm()
    reply = await client.get(
        f"/families/{family_id}/archive",
        headers=await proof_headers(client, _auth(token), family_id),
    )
    assert reply.status_code == 200, reply.text
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(reply.content)) as source, zipfile.ZipFile(out, "w") as target:
        for member in source.infolist():
            target.writestr(member, source.read(member))
        for name, rows in _forged_operator_tables(before).items():
            target.writestr(f"data/{name}.json", json.dumps(rows))
    token2, family2, _, _ = await _ctx(client, "operator-portable-dst@example.com")
    imported = await client.post(
        f"/families/{family2}/archive/import",
        files={"file": ("archive.zip", out.getvalue(), "application/zip")},
        headers=_auth(token2),
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["records"] == 1
    async with db.SessionLocal() as session:
        assert await _operator_snapshot(session) == before


def _pre_package_sleep_rows(member):
    from pathlib import Path

    rows = json.loads((Path(__file__).parent / "fixtures/sleep_legacy_rows.json").read_text())
    return [{**r, "member_id": member} for r in rows]


async def test_sleep_pre_package_portable_round_trip_is_lossless_and_recomputes_span(client):
    token, family, member, _ = await _ctx(client, "sleep-old-portable@example.com")
    response = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert response.status_code == 200, response.text
    rows = _pre_package_sleep_rows(member)
    rows.extend(
        [
            {
                **rows[0],
                "night_of": "2024-01-04",
                "duration_min": 420,
                "duration_basis": "reported",
            },
            {**rows[0], "night_of": "2024-01-05", "duration_min": 420, "duration_basis": "device"},
        ]
    )
    rows[0]["in_bed_min"] = 1  # derived archive values are never trusted on ingress
    buf = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(response.content)) as original,
        zipfile.ZipFile(buf, "w") as old,
    ):
        for name in original.namelist():
            content = (
                json.dumps(rows).encode()
                if name == "data/sleep_entries.json"
                else original.read(name)
            )
            old.writestr(name, content)
    token2, target, _, _ = await _ctx(client, "sleep-old-portable-target@example.com")
    imported = await client.post(
        f"/families/{target}/archive/import",
        headers=_auth(token2),
        files={"file": ("pre-package.zip", buf.getvalue(), "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    from app.models.audit import AuditAction, AuditLog

    async with db.SessionLocal() as s:
        actions = list(
            await s.scalars(select(AuditLog.action).where(AuditLog.family_id == uuid.UUID(target)))
        )
    # One import audit, never a sleep_create row per archived night.
    assert AuditAction.data_import in actions and AuditAction.sleep_create not in actions
    nights = (
        await client.get(
            f"/families/{target}/sleep-entries",
            headers=_auth(token2),
            params={"start": "2024-01-01", "end": "2024-01-05"},
        )
    ).json()
    by_day = {n["night_of"]: n for n in nights}
    for day in ("2024-01-02", "2024-01-03"):
        assert (
            by_day[day]["duration_min"],
            by_day[day]["duration_basis"],
            by_day[day]["in_bed_min"],
        ) == (None, "unknown", 480)
    assert by_day["2024-01-02"]["legacy_duration_min"] == 480
    assert by_day["2024-01-03"]["legacy_duration_min"] == 600
    assert by_day["2024-01-04"]["duration_basis"] == "reported"
    assert by_day["2024-01-05"]["duration_basis"] == "device"
    exported = await client.get(
        f"/families/{target}/archive", headers=await proof_headers(client, _auth(token2), target)
    )
    assert exported.status_code == 200, exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        saved = {n["night_of"]: n for n in json.loads(archive.read("data/sleep_entries.json"))}
        for old in rows[:2]:
            row = saved[old["night_of"]]
            assert row["legacy_duration_min"] == old["duration_min"]
            for key in (
                "journal",
                "sleep_start",
                "sleep_end",
                "latency_min",
                "source",
                "source_app",
            ):
                assert row.get(key) == old.get(key)
            assert row["in_bed_min"] == 480 and "vendor_sha256" not in row
        assert (saved["2024-01-04"]["duration_basis"], saved["2024-01-04"]["duration_min"]) == (
            "reported",
            420,
        )
        assert (saved["2024-01-05"]["duration_basis"], saved["2024-01-05"]["duration_min"]) == (
            "device",
            420,
        )
        assert not any("clinical_data_repair" in name for name in archive.namelist())
        # The viewer's serialized data agrees with the readable dataset.
        shard_names = [n for n in archive.namelist() if n.startswith("viewer/data/sleep_entries-")]
        assert shard_names
        shard_rows = [
            r
            for part, name in enumerate(sorted(shard_names))
            for r in _shard_payload(archive.read(name).decode(), "sleep_entries", part)["rows"]
        ]
        for shard in shard_rows:
            row = saved[shard["night_of"]]
            for key in (
                "duration_min",
                "duration_basis",
                "in_bed_min",
                "legacy_duration_min",
                "journal",
            ):
                assert shard[key] == row[key]


async def test_sleep_pre_package_backup_restores_then_repairs_and_rotates(
    client, db_session, monkeypatch
):
    from app.models.clinical_data_repair import ClinicalDataRepairState
    from app.models.measurement import ObservationSource
    from app.security import kms as kms_mod
    from app.security.kms import LocalKMS
    from app.security.rotation import rotate_family_dek
    from app.services.sleep import decrypt_sleep, sleep_payload_for_read
    from app.services.sleep_semantics_repair import REPAIR_PRINCIPAL, backfill_sleep_semantics

    _, family, member, recovery = await _ctx(client, "sleep-old-backup@example.com")
    fid = uuid.UUID(family)
    raw_rows = _pre_package_sleep_rows(member)
    async with db.SessionLocal() as s:
        async with open_family_cipher(
            s, fid, REPAIR_PRINCIPAL, reason="old sleep backup fixture"
        ) as c:
            for raw in raw_rows:
                entry = SleepEntry(
                    id=uuid.uuid4(),
                    family_id=fid,
                    member_id=uuid.UUID(member),
                    night_of=datetime.date.fromisoformat(raw["night_of"]),
                    source=ObservationSource(raw["source"]),
                    source_app=raw.get("source_app"),
                    payload_ciphertext=b"",
                )
                entry.payload_ciphertext = c.encrypt_str(
                    json.dumps(raw), context=entry.aad_context("payload_ciphertext")
                )
                s.add(entry)
        s.add(
            ClinicalDataRepairState(
                family_id=fid, repair_key="sleep_semantics_v1", phase="complete", registry_version=1
            )
        )
        await s.commit()
        spool, _ = await create_backup_archive(s, fid, REPAIR_PRINCIPAL)
        blob = spool.read()
        spool.close()
        await s.commit()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        assert (
            "clinical_data_repair_state" not in json.loads(archive.read("manifest.json"))["tables"]
        )
    monkeypatch.setattr(kms_mod, "_kms", LocalKMS(b"S" * 32))
    restored = await restore_in_scope(
        restore_backup_archive, db_session, blob, recovery, REPAIR_PRINCIPAL
    )
    await db_session.commit()
    # No sleep checkpoint is restored (other repairs may rediscover the family on restore).
    assert (
        await db_session.scalar(
            select(ClinicalDataRepairState).where(
                ClinicalDataRepairState.family_id == restored,
                ClinicalDataRepairState.repair_key == "sleep_semantics_v1",
            )
        )
        is None
    )
    async with open_family_cipher(
        db_session, restored, REPAIR_PRINCIPAL, reason="verify restored sleep"
    ) as c:
        for entry in await db_session.scalars(
            select(SleepEntry).where(SleepEntry.family_id == restored)
        ):
            raw = decrypt_sleep(c, entry)
            assert "duration_basis" not in raw
            projected = sleep_payload_for_read(raw)
            assert projected["duration_min"] is None and projected["legacy_duration_min"] in (
                480,
                600,
            )
    await db_session.commit()
    assert (await backfill_sleep_semantics(db_session, restored, REPAIR_PRINCIPAL))[
        "processed"
    ] == 2
    await rotate_family_dek(db_session, restored, REPAIR_PRINCIPAL)
    await db_session.commit()
    async with open_family_cipher(
        db_session, restored, REPAIR_PRINCIPAL, reason="verify rotated sleep"
    ) as c:
        entries = list(
            await db_session.scalars(
                select(SleepEntry)
                .where(SleepEntry.family_id == restored)
                .order_by(SleepEntry.night_of)
            )
        )
        for entry, original in zip(entries, raw_rows, strict=True):
            p = decrypt_sleep(c, entry)
            assert (p["duration_min"], p["duration_basis"], p["legacy_duration_min"]) == (
                None,
                "unknown",
                original["duration_min"],
            )
            assert p["journal"] == original["journal"]

    # Re-export the recovered/rotated family with the actual portable builder.
    from app.export.portable import build_portable_archive
    from app.services.sleep_semantics_repair import sleep_repair_families

    assert restored in await sleep_repair_families(db_session)
    from app.services.feature_flags import PolicyActor

    await db_session.commit()
    assert (
        await replay_restored(db_session) == 1
    )  # The restore/replay fence before the guarded export.
    spool, _ = await build_portable_archive(
        db_session,
        restored,
        REPAIR_PRINCIPAL,
        export_actor=PolicyActor(None, export_mode="operator"),
    )
    with zipfile.ZipFile(spool) as archive:
        saved = sorted(
            json.loads(archive.read("data/sleep_entries.json")), key=lambda row: row["night_of"]
        )
        for row, original in zip(saved, raw_rows, strict=True):
            assert (
                row["duration_basis"],
                row["duration_min"],
                row["legacy_duration_min"],
                row["in_bed_min"],
            ) == ("unknown", None, original["duration_min"], 480)
            assert row["journal"] == original["journal"]
            assert "vendor_sha256" not in row
    spool.close()


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("container", ["v1", "v2"])
async def test_backups_restore_under_new_master(client, db_session, monkeypatch, container):
    """Hostile labels survive backup → new-master recovery → portable export.

    With the test-only ``DM_TEST_OUTPUT_ARCHIVE_DIR`` set, the restored portable archive is
    written there as ``restored-<container>.zip`` for the owner's file:// browser gate.
    """
    import os
    from pathlib import Path

    from app.export.portable import build_portable_archive
    from app.models.family import Family
    from app.security import boundary
    from app.security.kms import LocalKMS
    from tests.file_safety_helpers import read_stored_file

    source_kms = LocalKMS(bytes(range(32)))
    target_kms = LocalKMS(bytes(range(32, 64)))
    monkeypatch.setattr(boundary, "get_kms", lambda: source_kms)
    token, unit_id, self_id, recovery = await _ctx(client, f"enc-{container}@example.com")
    family_id = uuid.UUID(unit_id)
    ids = await _seed(client, token, unit_id, self_id)
    hostile = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "note", "title": L25_TITLE},
        headers=_auth(token),
    )
    assert hostile.status_code == 201, hostile.text
    document_id = uuid.UUID(ids["document_id"])
    async with db.SessionLocal() as s:
        await s.execute(
            update(Document).where(Document.id == document_id).values(filename=L25_HOSTILE_FILENAME)
        )
        await s.execute(update(Family).where(Family.id == family_id).values(name=L25_FAMILY))
        await s.commit()
        if container == "v1":
            raw = json.dumps(await create_backup(s, family_id, Principal.worker("backup"))).encode()
        else:
            spool, _ = await create_backup_archive(s, family_id, Principal.worker("backup"))
            try:
                raw = spool.read()
            finally:
                spool.close()
            source = await s.get(Document, document_id)
            source_ciphertext = b"".join([chunk async for chunk in _blob_chunks(s, source)])
        await s.commit()
    if container == "v2":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            assert z.namelist() == ["manifest.json", f"documents/{document_id}.bin"]
            assert z.read(f"documents/{document_id}.bin") == source_ciphertext

    # Recovery under an unrelated master key: the recovery phrase is the only bridge.
    monkeypatch.setattr(boundary, "get_kms", lambda: target_kms)
    restored = await restore_in_scope(
        restore_backup_archive, db_session, raw, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    assert restored == family_id
    verify = Principal.worker("verify")
    async with open_family_cipher(db_session, restored, verify, reason="enc-verify") as cipher:
        record = await db_session.get(MedicalRecord, uuid.UUID(hostile.json()["id"]))
        assert cipher.decrypt_str(
            record.title_ciphertext, context=record.aad_context("title_ciphertext")
        ) == (L25_TITLE)
    row = await db_session.get(Document, document_id)
    assert row.filename == L25_HOSTILE_FILENAME
    assert await read_stored_file(db_session, row, verify) == DOC_BYTES
    assert (await db_session.get(Family, restored)).name == L25_FAMILY
    await db_session.commit()
    assert (
        await replay_restored(db_session) == 1
    )  # The restore/replay fence before the guarded export.

    spool, _ = await build_portable_archive(
        db_session,
        restored,
        verify,
        now=L25_FIXTURE_NOW,
        export_actor=PolicyActor(None, export_mode="operator"),
    )
    try:
        blob = spool.read()
    finally:
        spool.close()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        names = archive.namelist()
        keys = [name.casefold() for name in names]
        assert len(set(keys)) == len(keys)
        assert all(not name.startswith("/") and ".." not in name.split("/") for name in names)
        assert json.loads(archive.read("data/family.json"))["name"] == L25_FAMILY
        titles = {r["id"]: r["title"] for r in json.loads(archive.read("data/records.json"))}
        assert titles == {ids["record_id"]: SECRET_TITLE, hostile.json()["id"]: L25_TITLE}
        [document] = json.loads(archive.read("data/documents.json"))
        assert document["filename"] == L25_HOSTILE_FILENAME
        # The hostile label's suffix is refused; the generated UUID path stays exact.
        assert document["file_path"] == f"documents/{self_id}/{document_id}.bin"
        assert archive.read(document["file_path"]) == DOC_BYTES
        assert json.loads(archive.read("fhir/bundle.json"))["resourceType"] == "Bundle"
        boot = _shard_payload(archive.read("viewer/data/boot.js").decode(), "boot")
        for entry in boot["datasets"]:
            for name in entry["files"]:
                assert f"viewer/data/{name}" in names
    out = os.environ.get("DM_TEST_OUTPUT_ARCHIVE_DIR")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / f"restored-{container}.zip").write_bytes(blob)
        # Expected hashes for the owner browser gate (fixture-only metadata, no PHI).
        expected = {
            "zip": hashlib.sha256(blob).hexdigest(),
            "document": hashlib.sha256(DOC_BYTES).hexdigest(),
        }
        (Path(out) / f"restored-{container}.sha256.json").write_text(json.dumps(expected))


# --- Metadata-only originals through the v2 zip ---------------------------------


async def _v2_backup(family_id: str) -> tuple[dict, list[str], bytes]:
    async with db.SessionLocal() as session:
        spool, _ = await create_backup_archive(
            session, uuid.UUID(family_id), Principal.worker("backup")
        )
        await session.commit()
    blob = spool.read()
    spool.close()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        names = archive.namelist()
    return manifest, names, blob


@pytest.mark.asyncio
@pytest.mark.parametrize("source_status", ["pending", "blocked"])
async def test_metadata_only_import_v2_backup_fresh_restore(
    client, db_session, monkeypatch, host_restore_runner, source_status
):
    from fastapi import HTTPException

    from app.backup.archive import restore_backup_archive
    from app.config import get_settings
    from app.models.document import Document, RecordDocumentLink, ScanStatus
    from app.security.kms import LocalKMS
    from app.services import documents as document_service
    from app.services import file_snapshot
    from tests.test_scan_archive import unavailable_import_case

    target, ids = await unavailable_import_case(client, source_status)
    unavailable_id, available_id = ids["unavailable"], ids["available"]
    reads: list[uuid.UUID] = []
    real_blob = document_service.load_document_blob

    async def spy(session, document):
        assert document.id != unavailable_id, "an unavailable original was read"
        reads.append(document.id)
        return await real_blob(session, document)

    monkeypatch.setattr(document_service, "load_document_blob", spy)
    manifest, names, blob = await _v2_backup(target[1])
    rows = {row["id"]: row for row in manifest["tables"]["documents"]}
    unavailable = rows[str(unavailable_id)]
    assert unavailable["file_available"] is False
    assert unavailable["scan_status"] == source_status
    assert unavailable["filename"] == "unavailable.pdf"
    assert unavailable["display_name"] == "Imported study"
    assert unavailable["size_bytes"] == 0
    assert "content_path" not in unavailable
    assert f"documents/{unavailable_id}.bin" not in names
    assert rows[str(available_id)]["file_available"] is True
    assert rows[str(available_id)]["content_path"] == f"documents/{available_id}.bin"
    slice_row = rows[str(ids["slice"])]
    assert (slice_row["file_available"], slice_row["scan_status"]) == (False, "pending")
    links = manifest["tables"]["record_document_links"]
    assert {r["document_id"] for r in links if r["document_id"]} == {
        str(unavailable_id),
        str(available_id),
    }
    assert {r["collection_id"] for r in links if r["collection_id"]} == {slice_row["collection_id"]}
    assert manifest["counts"]["documents"] == 3

    monkeypatch.setattr("app.security.boundary.get_kms", lambda: LocalKMS(b"\x07" * 32))
    restored_family = await restore_in_scope(
        restore_backup_archive, db_session, io.BytesIO(blob), target[3], Principal.worker("restore")
    )
    await db_session.commit()
    assert restored_family == uuid.UUID(target[1])
    restored = await db_session.get(Document, unavailable_id)
    stored = await db_session.scalar(
        select(Document.content_ciphertext).where(Document.id == unavailable_id)
    )
    assert (restored.file_available, restored.scan_status) == (False, ScanStatus(source_status))
    assert (restored.display_name, restored.size_bytes, stored) == (
        "Imported study",
        0,
        b"",
    )
    restored_links = (
        await db_session.execute(
            select(RecordDocumentLink.document_id, RecordDocumentLink.collection_id).where(
                RecordDocumentLink.family_id == restored_family
            )
        )
    ).all()
    assert {str(d) for d, _ in restored_links if d} == {str(unavailable_id), str(available_id)}
    assert {str(c) for _, c in restored_links if c} == {slice_row["collection_id"]}
    with pytest.raises(HTTPException) as refused:
        await file_snapshot.capture_servable_file(
            db_session, family_id=restored_family, file_id=unavailable_id, kind="document"
        )
    assert (refused.value.status_code, refused.value.detail) == (
        410,
        "file_unavailable",
    )
    monkeypatch.setattr(get_settings(), "deployment_kind", "self_hosted")
    monkeypatch.setattr(get_settings(), "clamav_host", "")
    control = await file_snapshot.capture_servable_file(
        db_session, family_id=restored_family, file_id=available_id, kind="document"
    )
    served = await file_snapshot.decrypt_file_snapshot(
        db_session, control, Principal.worker("restore")
    )
    assert served.data == b"%PDF-1.4 control"
    assert unavailable_id not in reads


@pytest.mark.asyncio
async def test_available_pending_original_still_rides_v2_backup(
    client, db_session, host_restore_runner
):
    """Backup never filters an AVAILABLE original by its scan verdict: a pending file keeps
    its encrypted bytes through the zip and restore, still pending."""
    from app.backup.archive import restore_backup_archive
    from app.models.document import Document, ScanStatus
    from tests.test_scan_gate import _set

    token, unit, self_id, recovery = await _ctx(client, "p07-v2-pending@example.com")
    uploaded = await client.post(
        f"/families/{unit}/documents",
        files={"file": ("waiting.txt", b"Synthetic waiting original", "text/plain")},
        data={"member_id": self_id, "document_type": "other"},
        headers=_auth(token),
    )
    doc_id = uuid.UUID(uploaded.json()[0]["id"])
    await _set(Document, doc_id, scan_status=ScanStatus.pending)
    async with db.SessionLocal() as session:
        before = await session.scalar(
            select(Document.content_ciphertext).where(Document.id == doc_id)
        )
    manifest, names, blob = await _v2_backup(unit)
    [row] = manifest["tables"]["documents"]
    assert (row["file_available"], row["scan_status"]) == (True, "pending")
    assert f"documents/{doc_id}.bin" in names
    await restore_in_scope(
        restore_backup_archive, db_session, io.BytesIO(blob), recovery, Principal.worker("r")
    )
    await db_session.commit()
    restored = await db_session.get(Document, doc_id)
    stored = await db_session.scalar(
        select(Document.content_ciphertext).where(Document.id == doc_id)
    )
    assert (restored.file_available, restored.scan_status, stored) == (
        True,
        ScanStatus.pending,
        before,
    )
