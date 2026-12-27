"""End-to-end disaster-recovery: encrypted backup -> restore via the recovery phrase.

This is the crown-jewel guarantee for an encryption-first product (CLAUDE.md: the recovery
phrase is "the linchpin"). Until now only the wrap/unwrap primitive was tested — nothing
exercised the backup itself, so a restore that silently dropped or failed to
decrypt data would ship green. Here we build a real encrypted archive from data written
through the API, restore it onto a *fresh* instance (a separate engine) using the phrase, and
prove the record decrypts to its original plaintext under the re-keyed DEK.
"""

from __future__ import annotations

import json
import uuid

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import func, select

from app import db
from app.backup.archive import create_backup_archive, restore_backup_archive
from app.models.audit import AuditAction, AuditLog
from app.models.family import Family
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.security.tno_metadata import hydrate_document_names
from app.services.feature_flags import PolicyActor
from tests.account_acceptance import valid_acceptance
from tests.restore_helpers import (
    backup_bytes,
    pack_backup,
    replay_restored,
    restore_in_scope,
    unpack_backup,
)
from tests.session_cases import issue_access

SECRET_TITLE = "BACKUPTESTsecretDiagnosis"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _seed(client, email: str):
    """Register a unit and write one encrypted record through the API. Returns
    (family_id, record_id, recovery_code)."""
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
    rec = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "note", "title": SECRET_TITLE},
        headers=_auth(token),
    )
    assert rec.status_code == 201, rec.text
    return uuid.UUID(unit_id), uuid.UUID(rec.json()["id"]), recovery


async def _backup(family_id: uuid.UUID) -> bytes:
    async with db.SessionLocal() as s:
        archive = await backup_bytes(s, family_id, Principal.worker("backup"))
        await s.commit()
    return archive


@pytest.mark.asyncio
async def test_building_a_backup_opens_no_family_key(client, monkeypatch):
    """The key service would refuse, and no ``key_unwrap`` row is written."""
    family_id, _, _ = await _seed(client, "backup-keyless@example.com")

    async def unwraps() -> int:
        async with db.SessionLocal() as s:
            return await s.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.family_id == family_id, AuditLog.action == AuditAction.key_unwrap)
            )

    def refuse():
        raise AssertionError("building a backup asked for a family key")

    before = await unwraps()
    monkeypatch.setattr("app.security.boundary.get_kms", refuse)
    async with db.SessionLocal() as s:
        spool, _ = await create_backup_archive(s, family_id, Principal.worker("backup"))
        spool.close()
        await s.commit()
    assert await unwraps() == before > 0


@pytest.mark.asyncio
async def test_backup_restore_round_trip_via_recovery_phrase(client, db_session, monkeypatch):
    family_id, record_id, recovery = await _seed(client, "backup@example.com")
    from app.models.user import User
    from app.security.kms import LocalKMS
    from tests.account_security_artifacts import assert_no_account_state, seed_account_security

    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        token = await issue_access(user.id)
    user_id, generation, security_sentinels = await seed_account_security(client, token)
    archive = await _backup(family_id)
    manifest, _ = unpack_backup(archive)

    # A backup carries no presentation or subscription authority; billing/import are irrelevant.
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "archive_import_enabled", False)
    assert "plan_summary" not in json.dumps(manifest)
    assert "billing_subscriptions" not in manifest["tables"]
    # The archive is ciphertext-only — the record title must NOT appear in plaintext.
    assert manifest["encrypted"] is True
    assert SECRET_TITLE not in json.dumps(manifest), "backup archive leaked plaintext"
    assert_no_account_state([json.dumps(manifest)], security_sentinels)
    # A different operational master key cannot read source credentials; recovery still
    # restores the health record, without reconstructing any login account.
    destination_kms = LocalKMS(b"\x07" * 32)
    monkeypatch.setattr("app.security.boundary.get_kms", lambda: destination_kms)

    # Restore onto a FRESH instance (db_session is a separate engine) using the phrase.
    restored_family_id = await restore_in_scope(
        restore_backup_archive, db_session, archive, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    assert restored_family_id == family_id  # ids preserved (AAD binds to record:<id>)
    assert await db_session.get(User, user_id) is None
    key = await db_session.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
    assert key.recovery_holder_user_id is None  # login policy never rides a patient backup
    assert "recovery_holder_user_id" not in json.dumps(manifest)

    # The restored record decrypts to the original plaintext under the re-derived+re-wrapped DEK.
    async with open_family_cipher(
        db_session, family_id, Principal.worker("verify"), reason="restore-verify"
    ) as cipher:
        row = await db_session.get(MedicalRecord, record_id)
        assert row is not None
        assert (
            cipher.decrypt_str(row.title_ciphertext, context=row.aad_context("title_ciphertext"))
            == SECRET_TITLE
        )

    import zipfile

    from app.export.exporter import export_family
    from app.export.portable import build_portable_archive
    from tests.test_viewer_emit import shard_payload

    artifact_payloads = []
    for fmt in ("json", "fhir"):
        readable = await export_family(db_session, family_id, Principal.worker("verify"), fmt=fmt)
        payload = json.dumps(readable)
        assert SECRET_TITLE in payload
        artifact_payloads.append(payload)
    await db_session.commit()
    assert (
        await replay_restored(db_session) == 1
    )  # The restore/replay fence before the guarded export.
    spool, _ = await build_portable_archive(
        db_session,
        family_id,
        Principal.worker("verify"),
        export_actor=PolicyActor(None, export_mode="operator"),
    )
    try:
        with zipfile.ZipFile(spool) as portable:
            assert 'src="viewer/app.js"' in portable.read("index.html").decode()
            records = shard_payload(portable.read("viewer/data/records-000.js").decode(), "records")
            assert records["rows"][0]["title"] == SECRET_TITLE
            artifact_payloads.extend(
                portable.read(name).decode()
                for name in portable.namelist()
                if name.endswith((".json", ".js")) and not name.endswith("app.js")
            )
    finally:
        spool.close()
    assert_no_account_state(artifact_payloads, security_sentinels)


@pytest.mark.asyncio
async def test_restore_with_wrong_recovery_phrase_fails(client, db_session, monkeypatch):
    family_id, _record_id, _recovery = await _seed(client, "backup-wrong@example.com")
    archive = await _backup(family_id)

    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "archive_import_enabled", False)
    # A DIFFERENT, validly-formatted recovery phrase (another unit's) — derives the wrong key,
    # so the DEK unwrap fails its GCM auth check rather than silently restoring garbage.
    _f2, _r2, other_recovery = await _seed(client, "someone-else@example.com")
    with pytest.raises(InvalidTag):
        await restore_in_scope(
            restore_backup_archive, db_session, archive, other_recovery, Principal.worker("restore")
        )

    # Failure is isolated even when a caller catches it without rolling back.
    assert db_session.is_active
    assert await db_session.get(Family, family_id) is None
    assert (
        await db_session.scalar(select(FamilyKey.id).where(FamilyKey.family_id == family_id))
        is None
    )


async def test_backup_excludes_mail_receipts(client):
    from tests.inbound_consent_helpers import assert_no_authority_bytes, seed_inbound_state
    from tests.test_scaling_backup import _ctx

    token, family_id, member_id, _ = await _ctx(client, "mail-backup@example.com")
    await seed_inbound_state(token, family_id, member_id)
    manifest, _ = unpack_backup(await _backup(uuid.UUID(family_id)))
    assert_no_authority_bytes(json.dumps(manifest))
    assert manifest["tables"]["documents"][0]["document_type"] == "email"


@pytest.mark.parametrize("legacy", [False, True], ids=["emergency-contact", "legacy-provider"])
async def test_care_payload_survives_bounded_backup_restore(client, db_session, legacy):
    import base64
    import io
    import zipfile

    from app.backup.archive import create_backup_archive, restore_backup_archive
    from app.models.care_provider import CareProvider, CareProviderRecordLink
    from tests.test_scaling_backup import _ctx

    token, family, member, phrase = await _ctx(client, "care-backup@example.com")
    family_id = uuid.UUID(family)
    record = await client.post(
        f"/families/{family}/records",
        headers=_auth(token),
        json={"member_id": member, "record_type": "note", "title": "Fictional care note"},
    )
    assert record.status_code == 201, record.text
    payload = {"name": "Fictional contact", "phone": "123", "notes": "Private care note"}
    if not legacy:
        payload.update(roles=["care_provider", "emergency_contact"], contact_relationship="Sibling")
    provider = CareProvider(id=uuid.uuid4(), family_id=family_id, member_id=uuid.UUID(member))
    async with db.SessionLocal() as source:
        async with open_family_cipher(
            source, family_id, Principal.worker("seed-care"), reason="seed care backup"
        ) as cipher:
            provider.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload), context=provider.aad_context("payload_ciphertext")
            )
        source.add(provider)
        await source.flush()
        source.add(
            CareProviderRecordLink(
                family_id=family_id,
                provider_id=provider.id,
                record_id=uuid.UUID(record.json()["id"]),
            )
        )
        await source.commit()
        spool, _ = await create_backup_archive(source, family_id, Principal.worker("backup"))
        await source.commit()
    try:
        raw = spool.read()
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        dumped = manifest["tables"]["care_providers"][0]
        assert base64.b64decode(dumped["payload_ciphertext"]) == provider.payload_ciphertext
        assert payload["name"] not in json.dumps(manifest)
        await restore_in_scope(
            restore_backup_archive, db_session, raw, phrase, Principal.worker("restore")
        )
        await db_session.commit()
    finally:
        spool.close()
    restored = await db_session.get(CareProvider, provider.id)
    assert restored.member_id == uuid.UUID(member)
    assert restored.payload_ciphertext == provider.payload_ciphertext
    assert await db_session.scalar(
        select(CareProviderRecordLink.record_id).where(
            CareProviderRecordLink.provider_id == provider.id
        )
    ) == uuid.UUID(record.json()["id"])
    async with open_family_cipher(
        db_session, family_id, Principal.worker("verify"), reason="verify restored care"
    ) as cipher:
        assert (
            json.loads(
                cipher.decrypt_str(
                    restored.payload_ciphertext, context=restored.aad_context("payload_ciphertext")
                )
            )
            == payload
        )


pytestmark = pytest.mark.usefixtures("host_restore_runner")


# --- Metadata-only originals ---------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("source_status", ["pending", "blocked"])
async def test_metadata_only_import_backup_fresh_restore(
    client, db_session, monkeypatch, host_restore_runner, source_status
):
    """Portable import of an original the archive did not carry → real backup → fresh
    restore: availability, scan state, name, size and the direct link all survive, the
    restored byte gate refuses before any blob read, and the readable control still works."""
    from fastapi import HTTPException

    from app.models.document import Document, RecordDocumentLink, ScanStatus
    from app.services import documents as document_service
    from app.services import file_snapshot
    from tests.test_scan_archive import unavailable_import_case

    target, ids = await unavailable_import_case(client, source_status)
    family_id = uuid.UUID(target[1])
    archive = await _backup(family_id)
    manifest, blobs = unpack_backup(archive)
    rows = {row["id"]: row for row in manifest["tables"]["documents"]}
    missing = rows[str(ids["unavailable"])]
    assert (missing["file_available"], missing["scan_status"]) == (False, source_status)
    assert (missing["display_name"], missing["size_bytes"]) == (None, 0)  # sealed
    assert "content_path" not in missing and f"documents/{missing['id']}.bin" not in blobs
    assert rows[str(ids["available"])]["file_available"] is True
    assert {link["document_id"] for link in manifest["tables"]["record_document_links"]} >= {
        str(ids["unavailable"]),
        str(ids["available"]),
    }

    reads: list[uuid.UUID] = []
    real_blob = document_service.load_document_blob

    async def spy(session, document):
        reads.append(document.id)
        return await real_blob(session, document)

    monkeypatch.setattr(document_service, "load_document_blob", spy)
    await restore_in_scope(
        restore_backup_archive, db_session, archive, target[3], Principal.worker("restore")
    )
    await db_session.commit()
    restored = await db_session.get(Document, ids["unavailable"])
    await hydrate_document_names(db_session, family_id, [restored])
    assert restored.file_available is False
    assert restored.scan_status is ScanStatus(source_status)
    assert (restored.display_name, restored.size_bytes) == ("Imported study", 0)
    linked = await db_session.scalars(
        select(RecordDocumentLink.document_id).where(RecordDocumentLink.family_id == family_id)
    )
    assert ids["unavailable"] in set(linked)
    with pytest.raises(HTTPException) as refused:
        await file_snapshot.capture_servable_file(
            db_session, family_id=family_id, file_id=ids["unavailable"], kind="document"
        )
    assert (refused.value.status_code, refused.value.detail) == (
        410,
        "file_unavailable",
    )
    assert reads == []


@pytest.mark.asyncio
async def test_inconsistent_unavailable_not_scanned_row_stays_refused_after_restore(
    client, db_session, host_restore_runner
):
    """A false/not_scanned row (never produced by import, but possible by hand) must not be
    rescued by its scan state: 410 before any bytes, after a restore too."""
    from fastapi import HTTPException

    from app.models.document import Document, ScanStatus
    from app.services import file_snapshot
    from tests.test_scan_archive import unavailable_import_case
    from tests.test_scan_gate import _set

    target, ids = await unavailable_import_case(client, "pending")
    await _set(Document, ids["unavailable"], scan_status=ScanStatus.not_scanned)
    archive = await _backup(uuid.UUID(target[1]))
    await restore_in_scope(
        restore_backup_archive, db_session, archive, target[3], Principal.worker("restore")
    )
    await db_session.commit()
    restored = await db_session.get(Document, ids["unavailable"])
    assert (restored.file_available, restored.scan_status) == (False, ScanStatus.not_scanned)
    with pytest.raises(HTTPException) as refused:
        await file_snapshot.capture_servable_file(
            db_session, family_id=uuid.UUID(target[1]), file_id=ids["unavailable"], kind="document"
        )
    assert (refused.value.status_code, refused.value.detail) == (410, "file_unavailable")


@pytest.mark.asyncio
async def test_document_fields_default_only_when_absent(
    client, db_session, monkeypatch, host_restore_runner
):
    """A backup written before both fields existed: they restore as true / not_scanned and
    the original bytes still decrypt. Present values are never rewritten."""
    from app.config import get_settings
    from app.models.document import Document, ScanStatus
    from app.services import file_snapshot
    from tests.test_scaling_backup import _ctx as backup_ctx

    token, unit, self_id, recovery = await backup_ctx(client, "p07-absent-fields@example.com")
    uploaded = await client.post(
        f"/families/{unit}/documents",
        files={"file": ("old.txt", b"Synthetic older original", "text/plain")},
        data={"member_id": self_id, "document_type": "other"},
        headers=_auth(token),
    )
    assert uploaded.status_code == 201, uploaded.text
    doc_id = uuid.UUID(uploaded.json()[0]["id"])
    manifest, blobs = unpack_backup(await _backup(uuid.UUID(unit)))
    [row] = manifest["tables"]["documents"]
    assert (row["file_available"], row["scan_status"]) == (True, "not_scanned")
    del row["file_available"], row["scan_status"]
    await restore_in_scope(
        restore_backup_archive,
        db_session,
        pack_backup(manifest, blobs),
        recovery,
        Principal.worker("restore"),
    )
    await db_session.commit()
    restored = await db_session.get(Document, doc_id)
    assert (restored.file_available, restored.scan_status) == (True, ScanStatus.not_scanned)
    # Scanner off (self-hosted, no clamd): a present not_scanned original is servable.
    monkeypatch.setattr(get_settings(), "deployment_kind", "self_hosted")
    monkeypatch.setattr(get_settings(), "clamav_host", "")
    snapshot = await file_snapshot.capture_servable_file(
        db_session, family_id=uuid.UUID(unit), file_id=doc_id, kind="document"
    )
    served = await file_snapshot.decrypt_file_snapshot(
        db_session, snapshot, Principal.worker("restore")
    )
    assert served.data == b"Synthetic older original"
