"""An operator archive import scans its files after its commit, with the keys it holds."""

import argparse
import asyncio
import contextlib
import json
import uuid
import zipfile
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models.document import Document, ScanStatus
from app.models.family import FamilyMember
from app.services.malware import ScannerUnavailable
from app.tasks import HeldKeysDispatcher
from tests.archive_helpers import archive_manifest
from tests.test_portable import DOC, PNG
from tests.test_tno_outward_reports import _member
from tests.test_v3_recovery_phrase_precheck import _set_phrase

pytestmark = pytest.mark.security_foundation


@pytest.fixture
def import_file(client, tmp_path, monkeypatch):
    """Import one file with the family's recovery phrase, in a process that, like the CLI with
    the key service, can open no worker ticket."""
    from app import cli, db
    from app.config import get_settings
    from app.export import portable
    from app.security import worker_ticket

    def only_the_worker(*args, **kwargs):
        raise worker_ticket.WorkerTicketError("only the worker opens a ticket")

    monkeypatch.setattr(worker_ticket, "open_file_dek_ticket", only_the_worker)
    monkeypatch.setattr(worker_ticket, "open_vault_ticket", only_the_worker)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(HeldKeysDispatcher, "ROUNDS", (0, 0, 0))
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")

    async def run(kind, verdict, *, complete=True):
        keyed, _ = await _member(client, f"cli-archive-{uuid.uuid4().hex[:8]}")
        phrase = await _set_phrase(keyed.reg)
        source_family, source_member = str(uuid.uuid4()), str(uuid.uuid4())
        content = DOC if kind == "document" else PNG
        member = {"id": source_member, "display_name": "Imported person"}
        documents = []
        path = "documents/report.pdf" if kind == "document" else "photos/avatar.png"
        if kind == "document":
            documents.append(
                {
                    "id": str(uuid.uuid4()),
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
            output.writestr("manifest.json", json.dumps(archive_manifest(source_family)))
            output.writestr("data/members.json", json.dumps([member]))
            output.writestr("data/documents.json", json.dumps(documents))
            output.writestr(path, content)

        async def stored(session):
            row = (
                select(Document).where(Document.family_id == keyed.fid)
                if kind == "document"
                else select(FamilyMember).where(
                    FamilyMember.family_id == keyed.fid, FamilyMember.has_photo.is_(True)
                )
            )
            return (await session.scalars(row)).one()

        def status(row):
            return row.scan_status if kind == "document" else row.photo_scan_status

        class CommittedScanner:
            async def scan(self, data, filename="file"):
                # Warm scan of the archive itself, before applying it.
                pass

            async def verdict(self, data, filename="file"):
                assert data == content
                async with db.SessionLocal() as observing:
                    assert status(await stored(observing)) is ScanStatus.pending
                    assert not observing.info.get("family_crypto_locks")
                return verdict()

        monkeypatch.setattr(portable, "get_scanner", CommittedScanner)
        # An archive that creates people names a real, active login (its daily budget).
        async with db.SessionLocal() as session:
            from app.models.user import User

            email = await session.scalar(select(User.email).where(User.id == keyed.reg["user_id"]))
        with contextlib.nullcontext() if complete else pytest.raises(SystemExit, match="1"):
            await cli._import_archive(
                argparse.Namespace(
                    family=str(keyed.fid),
                    recovery_code=phrase,
                    actor_email=email,
                    **{"in": str(archive)},
                )
            )
        async with db.SessionLocal() as session:
            row = await stored(session)
        return status(row)

    return run


@pytest.mark.parametrize("kind", ["document", "member_photo"])
async def test_cli_archive_import_scans_committed_files(import_file, capsys, kind):
    assert await import_file(kind, lambda: "clean") is ScanStatus.clean
    assert "were not scanned" not in capsys.readouterr().err


@pytest.mark.parametrize("kind", ["document", "member_photo"])
async def test_cli_archive_import_says_when_files_were_not_scanned(import_file, capsys, kind):
    def silent():
        raise ScannerUnavailable()

    assert await import_file(kind, silent, complete=False) is ScanStatus.pending
    assert "warning: 1 imported file(s) were not scanned" in capsys.readouterr().err


async def test_cli_archive_import_tries_again_when_the_scanner_was_briefly_down(
    import_file, capsys
):
    answers = [ScannerUnavailable(), "clean"]  # one per try

    def restarting():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            # The operator already sees what was imported.
            assert '"members": 1' in capsys.readouterr().out
            raise answer
        return answer

    assert await import_file("member_photo", restarting) is ScanStatus.clean
    assert "were not scanned" not in capsys.readouterr().err


async def test_cli_archive_import_scans_a_file_again_that_changed_meanwhile(
    import_file, monkeypatch
):
    from app.services import file_scan

    real, outcomes = file_scan.scan_stored_file, []

    async def changed_first(*args, **kwargs):
        outcomes.append("gone" if not outcomes else await real(*args, **kwargs))
        return outcomes[-1]

    monkeypatch.setattr(file_scan, "scan_stored_file", changed_first)
    assert await import_file("member_photo", lambda: "clean") is ScanStatus.clean
    assert outcomes == ["gone", "clean"]


@pytest.fixture
async def twenty_files(monkeypatch):
    monkeypatch.setattr(HeldKeysDispatcher, "ROUNDS", (0, 0, 0))
    dispatcher = HeldKeysDispatcher()
    files = [uuid.uuid4() for _ in range(20)]
    session = SimpleNamespace(info={"pending_file_deks": {files[0]: ("family", b"key")}})
    for file_id in files:
        await dispatcher.scan_file(session, "document", file_id, scanner=None)
    assert session.info["pending_file_deks"] == {}
    return dispatcher, files


def _left(dispatcher):
    return [file_id for _, file_id in dispatcher.unscanned]


async def test_a_scanner_that_is_down_is_not_asked_about_every_file(twenty_files, monkeypatch):
    dispatcher, files = twenty_files
    asked = []

    async def unreachable(session, kind, file_id, **kwargs):
        asked.append(file_id)
        return "unreachable"

    monkeypatch.setattr("app.services.file_scan.scan_stored_file", unreachable)
    await dispatcher.scan_files(lambda: contextlib.nullcontext())
    assert asked == files[: 3 * HeldKeysDispatcher.SILENT_AFTER]
    assert sorted(_left(dispatcher)) == sorted(files)


async def test_files_the_scanner_never_answers_for_do_not_hold_up_the_others(
    twenty_files, monkeypatch
):
    dispatcher, files = twenty_files

    async def first_five_fail(session, kind, file_id, **kwargs):
        return "unreachable" if file_id in files[:5] else "clean"

    monkeypatch.setattr("app.services.file_scan.scan_stored_file", first_five_fail)
    await dispatcher.scan_files(lambda: contextlib.nullcontext())
    assert sorted(_left(dispatcher)) == sorted(files[:5])


async def test_a_stopped_scan_still_knows_what_is_left(twenty_files, monkeypatch):
    dispatcher, files = twenty_files

    async def stopped_at_the_third(session, kind, file_id, **kwargs):
        if file_id == files[2]:
            raise asyncio.CancelledError
        return "clean"

    monkeypatch.setattr("app.services.file_scan.scan_stored_file", stopped_at_the_third)
    with pytest.raises(asyncio.CancelledError):
        await dispatcher.scan_files(lambda: contextlib.nullcontext())
    assert sorted(_left(dispatcher)) == sorted(files[2:])
