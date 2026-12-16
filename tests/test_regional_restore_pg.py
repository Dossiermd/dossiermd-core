"""Regional restore round trip on REAL PostgreSQL 16: seed a source database
through the API (logins, sessions, a stored file, a share link, a second family), capture it with
``run_regional_backup`` into a filesystem bucket, erase the second family AFTER the snapshot, then
run ``python -m app.cli regional-restore`` into a SECOND, empty database and file directory.

Needs a disposable PostgreSQL (``DM_TEST_DATABASE_URL``, a role that may CREATE DATABASE) and the
PG16 client tools (``DM_TEST_PG_TOOLS``, see tests/test_regional_backup_pg.py). Both databases
are this test's own: a capture reads every row, and a restore needs an empty target. Synthetic
data only.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import asyncpg
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import app.db as app_db
from app import cli
from app.backup import regional
from app.config import get_settings
from app.models.auth_session import AuthSession
from app.models.family import Family
from app.models.family_key import FamilyKey
from app.models.restore_replay import RestoreReplay
from app.models.user import User
from app.services.blobstore import FsBlobStore
from tests import test_regional_backup_pg as capture_pg
from tests.capability_helpers import auth, register
from tests.test_regional_backup import _private_pem

pytestmark = [pytest.mark.pg]

_REPO = Path(__file__).resolve().parents[1]
_URL = os.environ.get("DM_TEST_DATABASE_URL", "")
_TOOLS = capture_pg._TOOLS
enabled = capture_pg.enabled
_DRIVER = """
import sys
from app.backup import regional, regional_restore
tools, bucket_dir = sys.argv[1], sys.argv[2]
regional.PG_LIB = tools + "/lib"
regional_restore.PG_RESTORE = tools + "/bin/pg_restore"
bucket = regional.FsBucket(bucket_dir)
regional.S3Bucket.from_settings = classmethod(lambda cls, settings: bucket)
from app.cli import main
main(sys.argv[3:])
"""


@pytest.fixture
def databases(monkeypatch):
    """(source, target): a freshly migrated source and an EMPTY target, both dropped after."""
    if "postgresql" not in _URL:
        pytest.skip("no Postgres (DM_TEST_DATABASE_URL) — pg lane skipped")
    if not (_TOOLS / "bin/pg_restore").exists():
        pytest.skip("PostgreSQL 16 client tools not available (set DM_TEST_PG_TOOLS)")
    names = [f"rr_{role}_{uuid.uuid4().hex[:10]}" for role in ("source", "target")]
    admin = capture_pg._plain(_URL, database="postgres")

    async def ddl(*statements: str) -> None:
        conn = await asyncpg.connect(admin)
        try:
            for statement in statements:
                await conn.execute(statement)
        finally:
            await conn.close()

    asyncio.run(ddl(*(f"CREATE DATABASE {name}" for name in names)))
    source, target = (
        make_url(_URL).set(database=name).render_as_string(hide_password=False) for name in names
    )
    try:
        done = subprocess.run(  # noqa: S603 - this interpreter, fixed argv
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=_REPO,
            env={**os.environ, "DM_DATABASE_URL": source, "PYTHONPATH": str(_REPO)},
            capture_output=True,
            timeout=900,
        )
        assert done.returncode == 0, done.stderr[-2000:]
        # pg_client binds the API to DM_TEST_DATABASE_URL when it is set up (after this).
        monkeypatch.setenv("DM_TEST_DATABASE_URL", source)
        yield source, target
    finally:
        asyncio.run(ddl(*(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)" for name in names)))


def _restore(target: str, files: Path, bucket: Path, key: Path, *extra: str):
    env = {
        **os.environ,
        "PYTHONPATH": str(_REPO),
        "DM_DATABASE_URL": target,
        "DM_BLOB_BACKEND": "fs",
        "DM_BLOB_FS_ROOT": str(files),
        "DM_REGIONAL_BACKUP_BUCKET": "backups",
        "DM_REGIONAL_BACKUP_ACCESS_KEY": "AK",
        "DM_REGIONAL_BACKUP_SECRET_KEY": "SK",
    }
    env.pop("DM_TEST_DATABASE_URL", None)
    return subprocess.run(  # noqa: S603 - this interpreter, fixed argv
        [
            sys.executable,
            "-c",
            _DRIVER,
            str(_TOOLS),
            str(bucket),
            "regional-restore",
            "--custody-key",
            str(key),
            *extra,
        ],
        cwd=key.parent,  # neutral: the code comes from PYTHONPATH, never the cwd
        env=env,
        capture_output=True,
        timeout=900,
    )


@pytest.mark.parametrize(
    ("extra", "label"),
    [((), "regional restore ok"), (("--verify-only",), "regional restore drill ok")],
)
async def test_a_set_restores_into_an_empty_database_with_every_grant_revoked(
    databases, enabled, pg_client, monkeypatch, tmp_path, extra, label
):
    """The restore and the monthly drill are one code path; only the wording differs."""
    source, target = databases
    settings = get_settings()
    # The file store IS the ledger store with the fs backend: the suite already indexed this
    # database's (empty) erasure history into the per-test ledger directory, so files go there.
    source_files, target_files = Path(settings.erasure_ledger_dir), tmp_path / "target-files"
    monkeypatch.setattr(settings, "blob_backend", "fs")
    monkeypatch.setattr(settings, "blob_fs_root", str(source_files))
    client = pg_client

    # --- the source: a family with a stored file and a share link, and one to erase later
    token, keep_family, me = await register(client, "rr-keep@example.com")
    _, erase_family, _ = await register(client, "rr-erase@example.com")
    uploaded = await client.post(
        f"/families/{keep_family}/documents",
        data={"member_id": me, "document_type": "lab_report"},
        files={"file": ("labs.pdf", b"%PDF-1.4 synthetic restore file", "application/pdf")},
        headers=auth(token),
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()[0]["id"]
    link = await client.post(
        f"/families/{keep_family}/documents/{document_id}/share-links",
        json={"password_protect": False},
        headers=auth(token),
    )
    assert link.status_code == 201, link.text

    engine = create_async_engine(source, pool_size=3, max_overflow=0)
    try:
        async with engine.connect() as conn:
            ref = await conn.scalar(
                text("SELECT storage_ref FROM documents WHERE id = :id"),
                {"id": uuid.UUID(document_id)},
            )
            version = await conn.scalar(
                text("SELECT token_version FROM users WHERE email = 'rr-keep@example.com'")
            )
        assert ref
        store = FsBlobStore(str(source_files))
        file_bytes = await store.get(ref)

        # --- capture, then erase the second family after the snapshot
        bucket_dir = tmp_path / "bucket"
        summary = await regional.run_regional_backup(
            source=regional.PgSource(engine, source),
            bucket=regional.FsBucket(str(bucket_dir)),
            stores={"fs": store, regional.LEDGER: store},
            now=datetime.datetime.now(datetime.UTC),
        )
        assert summary is not None and summary["missing"] == 0
    finally:
        await engine.dispose()
    monkeypatch.setattr(cli, "SessionLocal", app_db.SessionLocal)
    await cli._erase(
        argparse.Namespace(
            scope="family",
            family=erase_family,
            member=None,
            email=None,
            reason="synthetic",
            new_owner=None,
        )
    )
    # The region's file store survived: it already holds the erasure the set predates.
    for prefix in regional.LEDGER_PREFIXES:
        if (source_files / prefix).exists():
            shutil.copytree(source_files / prefix, target_files / prefix)
    assert any((target_files / "erasure-ledger").iterdir())

    # --- restore into the empty target
    key = tmp_path / "custody.pem"
    key.write_bytes(_private_pem())
    done = _restore(target, target_files, bucket_dir, key, *extra)
    output = (done.stdout + done.stderr).decode()
    assert done.returncode == 0, output[-3000:]
    line = done.stdout.decode().strip().splitlines()[-1]
    payload = line.split(": ", 1)[1]
    assert line.startswith(label + ": ")
    figures = json.loads(payload)
    assert figures["set_id"] == summary["set_id"] and figures["families_failed"] == 0
    assert f"regional restore: set {summary['set_id']} created " in done.stderr.decode()
    assert figures["families_verified"] >= 1 and figures["files_copied"] >= 1
    assert figures["families_being_erased"] + figures["families_verified"] >= 2
    for private in ("rr-keep", "rr-erase", "@example.com", "synthetic restore file"):
        assert private not in output

    # --- the restored database
    restored = create_async_engine(target, pool_size=2, max_overflow=0)
    try:
        async with AsyncSession(restored) as session:
            user = await session.scalar(select(User).where(User.email == "rr-keep@example.com"))
            assert user is not None and user.token_version == version + 1
            assert not await session.scalar(
                select(func.count())
                .select_from(AuthSession)
                .where(AuthSession.revoked_at.is_(None))
            )
            assert not await session.scalar(text("SELECT count(*) FROM refresh_credentials"))
            assert not await session.scalar(
                text("SELECT count(*) FROM document_share_links WHERE revoked_at IS NULL")
            )
            # The family erased after the snapshot is not resurrected.
            assert not await session.scalar(
                select(func.count())
                .select_from(FamilyKey)
                .where(FamilyKey.family_id == uuid.UUID(erase_family))
            )
            erased = await session.get(Family, uuid.UUID(erase_family))
            assert erased is None or erased.erasure_requested_at is not None
            kept = await session.get(Family, uuid.UUID(keep_family))
            assert kept is not None and kept.erasure_requested_at is None
            markers = list(await session.scalars(select(RestoreReplay)))
            assert markers and all(m.state == "complete" for m in markers)
    finally:
        await restored.dispose()
    assert await FsBlobStore(str(target_files)).get(ref) == file_bytes

    # A second run refuses: the target is no longer empty.
    again = _restore(target, target_files, bucket_dir, key, *extra)
    assert again.returncode == 1
    assert b"(target_not_empty)" in again.stderr
