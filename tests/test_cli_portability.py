"""Real operator wrappers: recovery under a new master key, then readable exports."""

import json
import uuid
import zipfile

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import cli, db
from app.backup.archive import create_backup_archive
from app.config import get_settings
from app.security import boundary
from app.security.kms import LocalKMS
from app.security.principal import Principal
from tests.edition import hosted_cases
from tests.test_scaling_backup import (
    DOC_BYTES,
    SECRET_TITLE,
    _assert_no_auth_in_zip,
    _assert_no_restored_authority,
    _ctx,
    _seed,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("host_restore_runner")]


async def test_cli_restore_and_export_work_with_http_import_off(
    client, db_session, monkeypatch, tmp_path, capsys
):
    token, family, member, phrase = await _ctx(client, "cli-portability@example.com")
    await _seed(client, token, family, member)
    settings = get_settings()
    monkeypatch.setattr(settings, "archive_import_enabled", False)
    async with db.SessionLocal() as source:
        spool, _ = await create_backup_archive(
            source, uuid.UUID(family), Principal.worker("backup")
        )
        await source.commit()
    backup = tmp_path / "backup.zip"
    try:
        backup.write_bytes(spool.read())
    finally:
        spool.close()
    assert SECRET_TITLE.encode() not in backup.read_bytes()

    # db_session uses the suite's separate, FK-enforcing destination schema.
    destination = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(cli, "SessionLocal", destination)
    monkeypatch.setattr(db, "SessionLocal", destination)
    monkeypatch.setattr(boundary, "get_kms", lambda: LocalKMS(b"\x17" * 32))

    async def forbidden(*args, **kwargs):
        raise AssertionError("operator portability must not call billing, HTTP import or step-up")

    from app.services import recent_auth

    monkeypatch.setattr(recent_auth, "require_recent_auth", forbidden)
    billing = hosted_cases("billing_helpers")
    if billing is not None:
        billing.forbid_stripe(monkeypatch, forbidden)
    monkeypatch.setattr(client, "post", forbidden)
    parser = cli.build_parser()
    await cli._restore(
        parser.parse_args(
            [
                "restore",
                "--in",
                str(backup),
                "--recovery-code",
                phrase,
            ]
        )
    )
    readable = tmp_path / "restored.json"
    await cli._export(
        parser.parse_args(
            [
                "export",
                "--family",
                family,
                "--format",
                "json",
                "--out",
                str(readable),
                "--recovery-code",
                phrase,
            ]
        )
    )
    assert any(row["title"] == SECRET_TITLE for row in json.loads(readable.read_text())["records"])
    archive_path = tmp_path / "restored-archive.zip"
    await cli._archive(
        parser.parse_args(
            [
                "archive",
                "--family",
                family,
                "--out",
                str(archive_path),
                "--recovery-code",
                phrase,
            ]
        )
    )
    with zipfile.ZipFile(archive_path) as archive:
        _assert_no_auth_in_zip(archive, ())
        assert {"index.html", "manifest.json", "viewer/data/boot.js"} <= set(archive.namelist())
        document = json.loads(archive.read("data/documents.json"))[0]
        assert archive.read(document["file_path"]) == DOC_BYTES
        readme = archive.read("README.md").decode()
        assert "This archive opens offline." in readme
        assert "Settings → Your data → Import archive" not in readme
    async with destination() as session:
        await _assert_no_restored_authority(session)
    captured = capsys.readouterr()
    assert phrase not in captured.out + captured.err
