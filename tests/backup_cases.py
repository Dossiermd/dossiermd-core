"""Synthetic recovery manifests and independent destination observations for the recovery corpus."""

import base64
import copy
import datetime
import io
import json
import uuid
import zipfile
from dataclasses import dataclass
from unittest.mock import AsyncMock

import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import undefer

from app import db
from app.backup.archive import (
    BACKUP_TABLES,
    create_backup,
    create_backup_archive,
    restore_backup_archive,
)
from app.models.document import Document, DocumentType, RecordDocumentLink
from app.models.family import Family
from app.models.family_key import FamilyKey
from app.models.integration import Integration
from app.models.record import MedicalRecord
from app.security.boundary import open_family_cipher
from app.security.kms import LocalKMS
from app.security.principal import Principal
from tests.crypto_write_cases import seed_crypto_family, write_record

PRINCIPAL = Principal.worker("backup-validation-test")
RESTORE_ATTACKS = (
    "foreign_family",
    "foreign_member",
    "foreign_child",
    "login_authority",
    "excluded_table",
    "duplicate_id",
    "destination_id",
    "bad_value",
    "bad_document_path",
    "unknown_field",
)


def mutate_backup(manifest, attack):
    result = copy.deepcopy(manifest)
    v2 = "tables" in result
    records = result["tables"]["medical_records"] if v2 else result["records"]
    members = result["tables"]["family_members"] if v2 else result["members"]
    documents = result["tables"]["documents"] if v2 else result["documents"]
    links = result["tables"]["record_document_links"] if v2 else result["record_document_links"]
    foreign = str(uuid.UUID(int=999))
    if attack == "foreign_family":
        records[0]["family_id"] = foreign
    elif attack == "foreign_member":
        records[0]["member_id"] = foreign
    elif attack == "foreign_child":
        links[0]["record_id"] = foreign
    elif attack == "login_authority":
        members[0]["user_id"] = None
    elif attack == "excluded_table":
        if v2:
            result["tables"]["memberships"] = []
        else:
            result["memberships"] = []
    elif attack == "duplicate_id":
        members.append(copy.deepcopy(members[0]))
    elif attack == "destination_id":
        records[0]["id"] = foreign
        links[0]["record_id"] = foreign
    elif attack == "bad_value":
        records[0]["title_ciphertext"] = "!invalid-base64!"
    elif attack == "bad_document_path":
        if v2:
            documents[0]["content_path"] = "../foreign.bin"
        else:
            documents[0]["content_path"] = "../foreign.bin"
    elif attack == "unknown_field":
        records[0]["unreviewed_field"] = "synthetic"
    else:
        raise AssertionError(attack)
    return result


@dataclass
class BackupCase:
    manifest: dict
    blobs: dict
    phrase: str
    destination: object
    blob_root: object
    integration_id: uuid.UUID
    legacy_credentials_ciphertext: bytes
    vendor: AsyncMock

    @property
    def family_id(self):
        return uuid.UUID(self.manifest["family"]["id"])

    def encode(self, manifest):
        if manifest["format"].endswith("v1"):
            return json.dumps(manifest).encode()
        result = io.BytesIO()
        with zipfile.ZipFile(result, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            for name, data in self.blobs.items():
                archive.writestr(name, data)
        return result.getvalue()

    async def restore(self, manifest):
        # A direct restore holds the explicit recovery scope; the destination is a
        # plain session, so the committed pending marker does not fence its observations.
        from tests.restore_helpers import offline_recovery

        async with offline_recovery(self.destination):
            return await restore_backup_archive(
                self.destination, self.encode(manifest), self.phrase, PRINCIPAL
            )

    async def snapshot_destination(self):
        # An independent Session sees committed writes, rather than an identity map.
        async with async_sessionmaker(self.destination.bind)() as observer:
            result = {}
            for model in [Family, FamilyKey, *(item[0] for item in BACKUP_TABLES)]:
                result[model.__tablename__] = frozenset(await observer.scalars(select(model.id)))
            result["key_envelopes"] = frozenset(
                tuple(row) for row in await observer.execute(select(FamilyKey.__table__))
            )
        return result, frozenset(p.relative_to(self.blob_root) for p in self.blob_root.rglob("*"))

    async def rollback_and_assert_unchanged(self, before):
        await self.destination.rollback()
        assert await self.snapshot_destination() == before

    async def restore_legacy_connector(self):
        manifest = copy.deepcopy(self.manifest)
        row = manifest["tables"]["integrations"][0]
        row["credentials_ciphertext"] = base64.b64encode(
            self.legacy_credentials_ciphertext
        ).decode()
        row.update(status="active", connected_by_user_id=str(uuid.uuid4()), sync_state="retrying")
        await self.restore(manifest)
        await self.destination.commit()

    async def restored_integration(self):
        return await self.destination.get(Integration, self.integration_id)

    async def decrypt_bundle(self, row):
        from app.services.oauth_health import _load_bundle

        return await _load_bundle(self.destination, row, PRINCIPAL)

    async def try_all_sync_entrypoints(self, row):
        from httpx import ASGITransport, AsyncClient

        from app.db import get_session
        from app.main import app
        from app.models.family import Membership, Role
        from app.models.user import User
        from app.security.tokens import create_token
        from app.services import integrations, libreview, oauth_health
        from app.worker.main import integrations_sync, sync_one_integration

        total = 0
        for entry in (
            integrations.sync_integration,
            oauth_health.sync_oauth_integration,
            libreview.sync_integration,
        ):
            total += await entry(self.destination, row, PRINCIPAL)
        await self.destination.commit()
        total += await sync_one_integration({}, str(row.id))
        total += await integrations_sync({})  # Redis-down inline sweep.
        queue = AsyncMock()
        total += await integrations_sync({"redis": queue})
        queue.enqueue_job.assert_not_awaited()
        # A new local login deliberately receives owner authority after restore.
        # No login or membership came from the backup itself.
        user = User(
            id=uuid.uuid4(),
            email="restored-owner@example.com",
            display_name="Synthetic owner",
            password_hash="unused in bearer test",
        )
        self.destination.add(user)
        await self.destination.flush()
        self.destination.add(Membership(user_id=user.id, family_id=row.family_id, role=Role.owner))
        await self.destination.commit()
        factory = async_sessionmaker(self.destination.bind, expire_on_commit=False)

        async def destination_session():
            async with factory() as session:
                yield session
                await session.commit()

        previous = app.dependency_overrides[get_session]
        app.dependency_overrides[get_session] = destination_session
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    f"/families/{row.family_id}/integrations/{row.id}/sync",
                    headers={
                        "Authorization": f"Bearer {create_token(str(user.id), 'access', token_version=0)}"
                    },
                )
            assert response.status_code == 404, response.text  # Current-target policy is closed.
            await self.destination.refresh(row)
            assert row.status == "disabled"
        finally:
            app.dependency_overrides[get_session] = previous
        return total

    async def medical_history_matches(self):
        async with open_family_cipher(
            self.destination, self.family_id, PRINCIPAL, reason="verify recovery", for_write=False
        ) as cipher:
            rows = list(
                await self.destination.scalars(
                    select(MedicalRecord).where(MedicalRecord.family_id == self.family_id)
                )
            )
            assert len(rows) == 1
            assert (
                cipher.decrypt_str(
                    rows[0].title_ciphertext, context=rows[0].aad_context("title_ciphertext")
                )
                == "Synthetic condition"
            )
            doc = await self.destination.scalar(
                select(Document).options(undefer(Document.content_ciphertext))
            )
            assert (
                cipher.decrypt(
                    doc.content_ciphertext, context=doc.aad_context("content_ciphertext")
                )
                == b"synthetic document"
            )
        return True


REVIEWED_AT = datetime.datetime(2026, 10, 16, 10, tzinfo=datetime.UTC)


@pytest_asyncio.fixture(params=["v1", "v2"])
async def backup_case(request, client, db_session, monkeypatch, tmp_path):
    from app.security import boundary
    from app.services import libreview, oauth_health
    from app.worker import main as worker

    async with db.SessionLocal() as source:
        seed = await seed_crypto_family(source)
        cells = await write_record(source, seed)
        doc = Document(
            id=uuid.uuid4(),
            family_id=seed.family_id,
            member_id=seed.member_id,
            filename="synthetic.txt",
            content_type="text/plain",
            size_bytes=18,
            document_type=DocumentType.other,
            content_ciphertext=b"",
            # Reviewed, so both formats must carry the review state through a restore.
            extracted_count=2,
            extraction_reviewed_at=REVIEWED_AT,
            extraction_review_method="explicit",
        )
        integration = Integration(
            id=uuid.uuid4(),
            family_id=seed.family_id,
            member_id=seed.member_id,
            provider="oura",
            credentials_ciphertext=b"",
            reading_count=17,
        )
        async with open_family_cipher(
            source, seed.family_id, PRINCIPAL, reason="seed backup"
        ) as cipher:
            doc.content_ciphertext = cipher.encrypt(
                b"synthetic document", context=doc.aad_context("content_ciphertext")
            )
            integration.credentials_ciphertext = cipher.encrypt_str(
                '{"access_token":"legacy-grant"}',
                context=integration.aad_context("credentials_ciphertext"),
            )
        source.add_all([doc, integration])
        await source.flush()
        source.add(
            RecordDocumentLink(
                family_id=seed.family_id, record_id=cells[0].row_id, document_id=doc.id
            )
        )
        await source.commit()
        if request.param == "v1":
            manifest, blobs = await create_backup(source, seed.family_id, PRINCIPAL), {}
        else:
            spool, _ = await create_backup_archive(source, seed.family_id, PRINCIPAL)
            with zipfile.ZipFile(spool) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                blobs = {n: archive.read(n) for n in archive.namelist() if n != "manifest.json"}
            spool.close()
        await source.commit()
        integration_id, old_ciphertext = integration.id, integration.credentials_ciphertext
    # The destination cannot unwrap the source's KMS envelope.
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    blob_root = tmp_path / "blobs"
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(blob_root))
    destination_kms = LocalKMS(b"B" * 32)
    monkeypatch.setattr(boundary, "get_kms", lambda: destination_kms)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    vendor = AsyncMock(side_effect=AssertionError("restored grant contacted vendor"))
    monkeypatch.setattr(oauth_health, "fetch_readings", vendor)
    monkeypatch.setattr(libreview, "fetch_glucose", vendor)
    monkeypatch.setattr(oauth_health, "is_enabled", lambda _: True)
    monkeypatch.setattr(worker, "provider_enabled", lambda _: True)
    # Reserve a foreign destination PK used by the destination_id attack.
    other = await seed_crypto_family(db_session)
    from app.models.record import RecordType

    db_session.add(
        MedicalRecord(
            id=uuid.UUID(int=999),
            family_id=other.family_id,
            member_id=other.member_id,
            record_type=RecordType.note,
            title_ciphertext=b"foreign ciphertext",
        )
    )
    await db_session.commit()
    case = BackupCase(
        manifest, blobs, seed.phrase, db_session, blob_root, integration_id, old_ciphertext, vendor
    )
    yield case
