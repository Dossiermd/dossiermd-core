"""Regional backups on REAL PostgreSQL 16: ``pg_dump --snapshot`` from an
exported snapshot into a filesystem bucket, opened with the custody PRIVATE key into an archive
PostgreSQL 16's ``pg_restore --list`` accepts.

Needs a disposable PostgreSQL (``DM_TEST_DATABASE_URL``, a role that may CREATE DATABASE) and the
PG16 client tools: ``DM_TEST_PG_TOOLS=<dir with bin/ and lib/>`` (the Dockerfile's
``pg16-client`` stage, ``/opt/pg16``), else the image's own ``/opt/pg16``. Each run migrates a
FRESH database of its own: a capture reads every row, and the shared race database holds other
tests' file references. Synthetic rows and files only.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import io
import os
import subprocess
import sys
import uuid
from pathlib import Path

import asyncpg
import pytest
from pydantic import SecretStr
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.backup import regional
from app.backup.regional_crypto import decrypt_stream, open_key
from app.config import get_settings
from app.extensions import decoys
from app.models.family import Family, FamilyMember
from app.security.locks import backup_capture_lock
from app.services.blobstore import FsBlobStore
from tests.test_regional_backup import _private_pem, _public_pem

pytestmark = [pytest.mark.pg]

_REPO = Path(__file__).resolve().parents[1]
_URL = os.environ.get("DM_TEST_DATABASE_URL", "")
_TOOLS = Path(os.environ.get("DM_TEST_PG_TOOLS") or "/opt/pg16")
SENTINEL = b"Synthetic Title Sentinel"


def _plain(url, **changes) -> str:
    return (
        make_url(url).set(drivername="postgresql", **changes).render_as_string(hide_password=False)
    )


@pytest.fixture(scope="module")
def database():
    if "postgresql" not in _URL:
        pytest.skip("no Postgres (DM_TEST_DATABASE_URL) — pg lane skipped")
    if not (_TOOLS / "bin/pg_dump").exists():
        pytest.skip("PostgreSQL 16 client tools not available (set DM_TEST_PG_TOOLS)")
    name = f"rb_capture_{uuid.uuid4().hex[:12]}"
    admin = _plain(_URL, database="postgres")

    async def ddl(statement: str) -> None:
        conn = await asyncpg.connect(admin)
        try:
            await conn.execute(statement)
        finally:
            await conn.close()

    asyncio.run(ddl(f"CREATE DATABASE {name}"))
    url = make_url(_URL).set(database=name).render_as_string(hide_password=False)
    try:
        # This checkout's migrations, whatever the installed package is (CI installs it
        # non-editable), from the checkout so alembic.ini's relative paths resolve.
        done = subprocess.run(  # noqa: S603 - this interpreter, fixed argv
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=_REPO,
            env={**os.environ, "DM_DATABASE_URL": url, "PYTHONPATH": str(_REPO)},
            capture_output=True,
            timeout=900,
        )
        assert done.returncode == 0, done.stderr[-2000:]
        yield url
    finally:
        asyncio.run(ddl(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))


@pytest.fixture
def enabled(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "regional_backup_bucket", "backups")
    monkeypatch.setattr(settings, "regional_backup_access_key", "AK")
    monkeypatch.setattr(settings, "regional_backup_secret_key", SecretStr("SK"))
    monkeypatch.setattr(settings, "regional_backup_custody_public_key", _public_pem())
    monkeypatch.setattr(regional, "PG_DUMP", str(_TOOLS / "bin/pg_dump"))
    monkeypatch.setattr(regional, "PG_LIB", str(_TOOLS / "lib"))


def _tool(name: str, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603 - fixed argv
        [str(_TOOLS / "bin" / name), *args],
        env={"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(_TOOLS / "lib")},
        capture_output=True,
        timeout=120,
    )


async def _seed(engine, store: FsBlobStore, family_id: uuid.UUID, count: int) -> list[str]:
    refs = []
    async with AsyncSession(engine) as session:
        if await session.get(Family, family_id) is None:
            session.add(Family(id=family_id, name="Synthetic", storage_quota_bytes=0))
            await session.flush()
        for _ in range(count):
            ref = f"{family_id}/{uuid.uuid4().hex}.bin"
            await store.put(ref, os.urandom(48) + SENTINEL)
            session.add(
                FamilyMember(
                    family_id=family_id,
                    display_name="Synthetic Person",
                    photo_storage_backend="fs",
                    photo_storage_ref=ref,
                    has_photo=True,
                )
            )
            refs.append(ref)
        await session.commit()
    return refs


def test_the_pg_dump_client_is_postgresql_16():
    if not (_TOOLS / "bin/pg_dump").exists():
        pytest.skip("PostgreSQL 16 client tools not available (set DM_TEST_PG_TOOLS)")
    for name in ("pg_dump", "pg_restore"):
        assert _tool(name, "--version").stdout.startswith(f"{name} (PostgreSQL) 16.".encode())


async def test_a_capture_restores_with_the_custody_private_key(database, enabled, tmp_path):
    engine = create_async_engine(database, pool_size=3, max_overflow=0)
    store = FsBlobStore(str(tmp_path / "files"))
    family_id = uuid.uuid4()
    late: list[str] = []
    try:
        refs = await _seed(engine, store, family_id, 2)

        class LateWriter(regional.PgSource):
            def _dump(self, snapshot_id, consume):
                # Committed after the snapshot was exported: neither the dump nor the file
                # inventory may see it.
                async def write() -> None:
                    late_engine = create_async_engine(database, pool_size=1, max_overflow=0)
                    try:
                        late.extend(await _seed(late_engine, store, family_id, 1))
                    finally:
                        await late_engine.dispose()

                asyncio.run(write())
                return super()._dump(snapshot_id, consume)

        bucket = regional.FsBucket(str(tmp_path / "bucket"))
        summary = await regional.run_regional_backup(
            source=LateWriter(engine, database),
            bucket=bucket,
            stores={"fs": store, regional.LEDGER: store},
            now=datetime.datetime.now(datetime.UTC),
        )
        assert summary is not None and summary["blobs"] == 2 and summary["missing"] == 0
        with bucket.reader(regional.manifest_key(summary["set_id"])) as src:
            raw = src.read()
        header = regional.manifest_header(io.BytesIO(raw))
        entries = list(regional.manifest_blobs(io.BytesIO(raw)))
        assert {e["ref"] for e in entries} == set(refs)
        assert late and late[0] not in raw.decode()
        async with engine.connect() as conn:
            revision = (
                await conn.exec_driver_sql("SELECT version_num FROM alembic_version")
            ).scalar()
        assert header["alembic_revision"] == revision

        dump = header["dump"]
        data_key = open_key(_private_pem(), base64.b64decode(dump["sealed_key"]))
        archive = tmp_path / "db.dump"
        with bucket.reader(dump["object"]) as src, open(archive, "wb") as out:
            decrypt_stream(src, out, key=data_key, context=dump["object"].encode())
        listing = _tool("pg_restore", "--list", str(archive))
        assert listing.returncode == 0, listing.stderr
        toc = listing.stdout.decode()
        assert "TABLE DATA public family_members" in toc
        # The rows of a registered decoy table are never read (a scan raises db.canary_read).
        registered = decoys()
        if registered is not None:
            assert f"TABLE DATA public {registered.table}" not in toc
        rows = _tool("pg_restore", "--data-only", "--table=family_members", "-f", "-", str(archive))
        assert rows.returncode == 0
        assert all(ref.encode() in rows.stdout for ref in refs)
        assert late[0].encode() not in rows.stdout
        assert SENTINEL not in archive.read_bytes()  # files live in the bucket, not the dump
    finally:
        await engine.dispose()


async def test_the_capture_and_rotate_dek_exclude_each_other(database, enabled, tmp_path):
    engine = create_async_engine(database, pool_size=3, max_overflow=0)
    try:
        async with backup_capture_lock(engine) as held:
            assert held
            async with backup_capture_lock(engine) as second:
                assert not second  # rotate-dek's attempt while a capture runs
            skipped = await regional.run_regional_backup(
                source=regional.PgSource(engine, database),
                bucket=regional.FsBucket(str(tmp_path / "bucket")),
                stores={},
                now=datetime.datetime.now(datetime.UTC),
            )
            assert skipped is None
        async with backup_capture_lock(engine) as again:
            assert again  # released on exit
    finally:
        await engine.dispose()
