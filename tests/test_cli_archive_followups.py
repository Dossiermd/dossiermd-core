"""An operator archive import leaves its document and photo scans to the worker."""

import argparse
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select

from app.models.document import Document, ScanStatus
from app.models.family import FamilyMember
from tests.archive_helpers import archive_manifest
from tests.cli_queue import use_cli_queue
from tests.crypto_write_cases import seed_crypto_family
from tests.device_transport import open_families_on_the_server
from tests.test_portable import DOC, PNG

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("kind", ["document", "member_photo"])
async def test_cli_archive_import_scans_committed_files(client, tmp_path, monkeypatch, kind):
    from app import cli, db
    from app.config import get_settings
    from app.export import portable
    from app.services import malware

    async with db.SessionLocal() as session:
        seed = await seed_crypto_family(session)
        await session.commit()
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    open_families_on_the_server(monkeypatch.setattr)
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    source_family, source_member, source_document = (str(uuid.uuid4()) for _ in range(3))
    content = DOC if kind == "document" else PNG
    member = {"id": source_member, "display_name": "Imported person"}
    documents = []
    path = "documents/report.pdf" if kind == "document" else "photos/avatar.png"
    if kind == "document":
        documents.append(
            {
                "id": source_document,
                "member_id": source_member,
                "filename": "report.pdf",
                "file_path": path,
                "content_type": "application/pdf",
                "document_type": "other",
                "exclude_from_processing": True,
            }
        )
    else:
        member.update(photo_path=path, photo_content_type="image/png")
    archive = tmp_path / "import.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr(
            "manifest.json",
            json.dumps(archive_manifest(source_family)),
        )
        output.writestr("data/members.json", json.dumps([member]))
        output.writestr("data/documents.json", json.dumps(documents))
        output.writestr(path, content)

    scanned = []

    class CommittedScanner:
        async def scan(self, data, filename="file"):
            # Warm scan of the archive itself, before applying it.
            pass

        async def verdict(self, data, filename="file"):
            assert data == content
            async with db.SessionLocal() as observing:
                if kind == "document":
                    row = await observing.scalar(
                        select(Document).where(Document.family_id == seed.family_id)
                    )
                    assert row is not None and row.scan_status is ScanStatus.pending
                else:
                    row = await observing.scalar(
                        select(FamilyMember).where(
                            FamilyMember.family_id == seed.family_id,
                            FamilyMember.has_photo.is_(True),
                        )
                    )
                    assert row is not None and row.photo_scan_status is ScanStatus.pending
                assert not observing.info.get("family_crypto_locks")
                scanned.append(row.id)
            return "clean"

    monkeypatch.setattr(portable, "get_scanner", CommittedScanner)
    monkeypatch.setattr(malware, "get_scanner", CommittedScanner)
    queue = use_cli_queue(monkeypatch)
    from tests.test_oauth_sync import _register

    # An archive that creates people names a real, active login (its daily budget).
    await _register(client, f"cli-archive-{kind}@example.com")
    await cli._import_archive(
        argparse.Namespace(
            family=str(seed.family_id),
            recovery_code=None,
            actor_email=f"cli-archive-{kind}@example.com",
            **{"in": str(archive)},
        )
    )
    assert scanned == []  # the command itself can't open the sealed keys, so it never scans
    await queue.run_scans()
    assert len(scanned) == 1
    async with db.SessionLocal() as session:
        row = await session.get(Document if kind == "document" else FamilyMember, scanned[0])
        status = row.scan_status if kind == "document" else row.photo_scan_status
        assert status is ScanStatus.clean


async def test_cli_archive_import_needs_the_workers_queue(monkeypatch):
    """Without Redis the worker never gets the scan's sealed keys, and an imported photo would
    stay hidden for good."""
    from app import cli
    from app.services import redis_pool

    async def silent(settings, *, conn_retries=None):
        raise ConnectionRefusedError

    monkeypatch.setattr(redis_pool, "open_redis", silent)
    with pytest.raises(SystemExit, match="Redis does not answer"):
        await cli._import_archive(argparse.Namespace(family=str(uuid.uuid4()), recovery_code=None))
