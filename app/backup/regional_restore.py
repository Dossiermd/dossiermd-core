"""Regional backups: the restore half. The operator CLI ``regional-restore`` (``app/cli.py``)
drives these steps on an operator machine holding the custody PRIVATE key; the app settings name
the TARGET database and blob store,
the ``DM_REGIONAL_BACKUP_*`` settings the source bucket.

There is no resumable state: the target database must be empty, and after any failure the operator
drops it and runs the command again. Output is fixed codes and counts — never row data, names or
emails (``pg_restore``'s own messages can quote rows, so only its exit status is logged).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import datetime
import json
import logging
import subprocess
import tempfile
import uuid
from collections.abc import Callable, Mapping
from typing import Any, BinaryIO, cast

from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.backup import regional
from app.backup.regional import (
    LEDGER,
    LEDGER_PREFIXES,
    Bucket,
    blob_key,
    dump_key,
    manifest_blobs,
    manifest_header,
    manifest_key,
)
from app.backup.regional_crypto import (
    RegionalCryptoError,
    decrypt_stream,
    load_custody_key,
    open_key,
)
from app.services.blobstore import BlobStore, FsBlobStore, S3BlobStore

logger = logging.getLogger("dossiermd.backup.regional_restore")

# The image's PostgreSQL 16 client (Dockerfile ``pg16-client`` stage). The CLI runs on an
# operator machine and installs no exec guard, so this launch needs no exec_guard entry.
PG_RESTORE = "/opt/pg16/bin/pg_restore"
PG_RESTORE_FLAGS = ("--no-owner", "--no-acl", "--exit-on-error", "--no-password")


class RegionalRestoreError(RuntimeError):
    """A fixed-code refusal: never a DSN, key, secret or row data."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _created(header: Mapping[str, Any]) -> datetime.datetime:
    return datetime.datetime.fromisoformat(header["created_at"])


# A set dated further ahead than this is refused: a planted future-dated set must not win
# ``latest`` (clock skew between the worker and the operator machine stays well inside it).
FUTURE_SKEW = datetime.timedelta(minutes=10)


def _checked(bucket: Bucket, header: dict[str, Any]) -> dict[str, Any]:
    """Before anything is written: every object the manifest names must sit at the key its own
    set id (the dump) or its ref and version (each file) gives — never another set's or any
    other key in the bucket."""
    set_id = header["set_id"]
    if header["dump"]["object"] != dump_key(set_id):
        raise RegionalRestoreError("manifest_invalid")
    with tempfile.TemporaryFile() as copy:
        with bucket.reader(manifest_key(set_id)) as src:
            for chunk in iter(lambda: src.read(1 << 20), b""):
                copy.write(chunk)
        copy.seek(0)
        for entry in manifest_blobs(copy):
            if entry["object"] != blob_key(entry["ref"], entry["version"]):
                raise RegionalRestoreError("manifest_invalid")
    return header


def pick_set(bucket: Bucket, wanted: str | None, now: datetime.datetime) -> dict[str, Any]:
    """The manifest header of ``wanted`` (a set id), or of the newest set when ``wanted`` is
    None/``latest``. Only sets with a manifest count (a set without one is incomplete); any age,
    expiry included — expiry keeps the newest set past its ``expires_at``, and the erasure
    replay brings any set up to date. A set from the future (beyond ``FUTURE_SKEW``) is skipped
    by ``latest`` and refused by id."""
    if wanted not in (None, "latest"):
        try:
            set_id = str(uuid.UUID(str(wanted)))
        except ValueError:
            raise RegionalRestoreError("set_not_found") from None
        if bucket.size(manifest_key(set_id)) is None:
            raise RegionalRestoreError("set_not_found")
        with bucket.reader(manifest_key(set_id)) as src:
            header = manifest_header(src)
        if header["set_id"] != set_id:
            raise RegionalRestoreError("manifest_invalid")
        if _created(header) > now + FUTURE_SKEW:
            raise RegionalRestoreError("set_from_future")
        return _checked(bucket, header)
    newest: dict[str, Any] | None = None
    for key, _modified in bucket.listing("sets/"):
        if not key.endswith("/manifest.json"):
            continue
        try:
            with bucket.reader(key) as src:
                header = manifest_header(src)
        except regional.RegionalBackupError:
            logger.warning("regional restore: unreadable manifest %s skipped", key)
            continue
        if not _canonical_uuid(header.get("set_id")) or key != manifest_key(header["set_id"]):
            continue
        if _created(header) > now + FUTURE_SKEW:
            logger.warning("regional restore: set %s dated in the future skipped", header["set_id"])
            continue
        if newest is None or _created(header) > _created(newest):
            newest = header
    if newest is None:
        raise RegionalRestoreError("no_set")
    return _checked(bucket, newest)


async def target_is_empty(engine: AsyncEngine) -> bool:
    async with engine.connect() as conn:
        names = await conn.run_sync(lambda sync: inspect(sync).get_table_names())
    return not names


def stream_dump(bucket: Bucket, dump: Mapping[str, Any], data_key: bytes, sink: BinaryIO) -> None:
    """Authenticate and decrypt the dump into ``sink``. The stored size is checked before a byte
    is written; the ciphertext SHA-256 the manifest recorded is checked as it streams (every frame
    is already authenticated before it is written)."""
    key = dump["object"]
    if bucket.size(key) != dump["size"]:
        raise RegionalRestoreError("dump_mismatch")
    with bucket.reader(key) as src:
        reader = regional._HashingReader(src)
        try:
            decrypt_stream(cast(BinaryIO, reader), sink, key=data_key, context=key.encode())
        except RegionalCryptoError:
            raise RegionalRestoreError("dump_invalid") from None
    if reader.size != dump["size"] or reader.digest.hexdigest() != dump["sha256"]:
        raise RegionalRestoreError("dump_mismatch")


def pg_restore(feed: Callable[[BinaryIO], None], database_url: str, db_ssl: str) -> None:
    """Run PostgreSQL 16 ``pg_restore`` into the target, ``feed`` writing the archive to its
    stdin. Connection by environment (the password never on argv)."""
    database = make_url(database_url).database or ""
    argv = [PG_RESTORE, *PG_RESTORE_FLAGS, f"--dbname={database}"]
    env = regional.pg_env(database_url, db_ssl, appname="dm-cli")
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, absolute path, no shell
        argv,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,  # its messages can quote rows
    )
    stdin = cast(BinaryIO, proc.stdin)
    try:
        feed(stdin)
        stdin.close()
    except BrokenPipeError:
        pass  # pg_restore stopped reading: its exit status says why
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    with contextlib.suppress(BrokenPipeError):
        stdin.close()
    status = proc.wait()
    if status != 0:
        logger.error("regional restore: pg_restore exited %s", status)
        raise RegionalRestoreError("pg_restore_failed")


def _present(store: BlobStore, ref: str) -> bool:
    if isinstance(store, FsBlobStore):
        return store._resolve(ref).is_file()
    if isinstance(store, S3BlobStore):
        client: Any = store._client
        try:
            client.head_object(Bucket=store._bucket, Key=ref)
        except Exception as exc:
            if regional._missing(exc):
                return False
            raise
        return True
    raise RegionalRestoreError("blob_backend_unsupported")


def _canonical_uuid(value: Any) -> bool:
    """A set id as the backup writes it: a lowercase, hyphenated UUID string."""
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _blob_cap() -> int:
    """No stored file is larger than an upload or an archive member may be."""
    from app.config import get_settings

    settings = get_settings()
    return max(settings.max_upload_mb, settings.max_archive_mb) << 20


def _open_object(bucket: Bucket, key: str, data_key: bytes) -> bytes:
    cap = _blob_cap()
    stored = bucket.size(key)
    if stored is not None and stored > cap + (1 << 20):  # the envelope adds far less than 1 MiB
        raise RegionalRestoreError("blob_too_large")
    with tempfile.SpooledTemporaryFile(max_size=8 << 20) as out:
        with bucket.reader(key) as src:
            try:
                decrypt_stream(src, cast(BinaryIO, out), key=data_key, context=key.encode())
            except RegionalCryptoError:
                raise RegionalRestoreError("blob_invalid") from None
        if out.tell() > cap:
            raise RegionalRestoreError("blob_too_large")
        out.seek(0)
        return out.read()


async def restored_file_refs(conn: AsyncConnection) -> dict[str, str]:
    """ref → backend of every file the restored rows name, minus export artifacts and import
    sources: the invalidation expired every export job, and the prune cron deletes what their
    refs still name (in a surviving store), so their bytes are never brought back."""
    refs = dict(await regional.inventory(conn))
    rows = await conn.execute(
        text("SELECT artifact_ref FROM export_jobs WHERE artifact_ref IS NOT NULL")
    )
    for (ref,) in rows:
        refs.pop(str(ref), None)
    return refs


@dataclasses.dataclass
class BlobCounts:
    copied: int = 0
    present: int = 0
    unreferenced: int = 0


async def copy_blobs(
    bucket: Bucket,
    header: Mapping[str, Any],
    private_pem: bytes,
    refs: Mapping[str, str],
    stores: Mapping[str, BlobStore],
    *,
    ledger: bool,
) -> BlobCounts:
    """Copy manifest files into the target store, write-if-absent: with ``ledger`` the
    ``erasure-ledger`` objects (into the ledger store, before the erasure replay reads it),
    otherwise every file the restored rows still name. ``refs`` is the restored database's
    ref → backend (:func:`restored_file_refs`) read AFTER the replay, so a file erased since the
    snapshot, or an export artifact the invalidation expired, is never restored."""
    counts = BlobCounts()
    custody = load_custody_key(private_pem)  # parsed once, not per file
    with tempfile.TemporaryFile() as copy:

        def fetch() -> None:
            with bucket.reader(manifest_key(header["set_id"])) as src:
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    copy.write(chunk)
            copy.seek(0)

        await asyncio.to_thread(fetch)
        for entry in manifest_blobs(copy):
            ref = entry["ref"]
            if entry["object"] != blob_key(ref, entry["version"]):
                raise RegionalRestoreError("manifest_changed")  # it passed pick_set's check
            if ref.startswith(LEDGER_PREFIXES) != ledger:
                continue
            backend = LEDGER if ledger else refs.get(ref)
            if backend is None:
                counts.unreferenced += 1
                continue
            store = stores.get(backend)
            if store is None:
                raise RegionalRestoreError("blob_backend_unconfigured")
            if await asyncio.to_thread(_present, store, ref):
                counts.present += 1
                continue
            try:
                data_key = open_key(custody, base64.b64decode(entry["sealed_key"]))
            except RegionalCryptoError:
                raise RegionalRestoreError("blob_key_invalid") from None
            data = await asyncio.to_thread(_open_object, bucket, entry["object"], data_key)
            await store.put(ref, data)
            counts.copied += 1
    return counts


def summary_line(*, verify_only: bool, header: Mapping[str, Any], values: Mapping[str, Any]) -> str:
    """The one line the command prints: ids, ages and counts only."""
    label = "regional restore drill ok" if verify_only else "regional restore ok"
    return f"{label}: " + json.dumps({"set_id": header["set_id"], **values}, sort_keys=True)


__all__ = [
    "PG_RESTORE",
    "BlobCounts",
    "RegionalRestoreError",
    "copy_blobs",
    "pg_restore",
    "pick_set",
    "restored_file_refs",
    "stream_dump",
    "summary_line",
    "target_is_empty",
]
