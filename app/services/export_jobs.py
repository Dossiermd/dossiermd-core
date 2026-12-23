"""Async export/backup/import — create, run (worker or inline), and prune jobs.

The heavy build/import runs here off the request (see ``ExportJob``). ``run_export_job`` is called
by the ARQ worker (``build_export_job``) OR inline (tests / no-Redis) via the dispatcher, so the
same flow is exercised end-to-end without a worker.

Artifact storage is backend-aware, mirroring documents: the finished bytes live in
``ExportJob.artifact_bytes`` on the ``db`` blob backend, else in the blobstore under
``artifact_ref``. For an import job the same slot holds the uploaded source until the import
finishes, then it's cleared. Like a document, what is stored is ciphertext under the family's
key (``store_artifact`` seals, ``open_artifact`` opens); see the model docstring.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import logging
import uuid
import zipfile
from collections.abc import Awaitable, Callable, Iterator
from typing import IO, Any

from cryptography.exceptions import InvalidTag
from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import undefer

from app.backup.archive import create_backup_archive
from app.config import Settings
from app.export.portable import (
    ARCHIVE_TOTAL_CAP_MULTIPLIER,
    apply_portable_import,
    build_portable_archive,
    prepare_portable_import,
)
from app.models.export_job import ExportJob
from app.realtime import publish_change
from app.schemas.foreground import KMS_BUSY_CODE
from app.schemas.quota import QUOTA_STATUS
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.archive_import import (
    ArchiveTooLarge,
    UnsupportedArchive,
    record_archive_import,
)
from app.services.blob_mutation import stage_blob
from app.services.blobstore import BACKEND_DB, BlobNotFound, blob_store_for, get_blob_store, new_ref
from app.services.cost_admission import family_kdf_engine, thread_work_to_completion
from app.services.feature_flags import (
    POLICY_DENIED,
    PolicyAction,
    PolicyActor,
    evaluate_target_policy,
    require_target_policy,
)
from app.services.malware import get_scanner
from app.services.record_onset import ONSET_REFUSAL
from app.services.zip_build import zip_build_slot
from app.tasks import commit_and_run_followups

logger = logging.getLogger("mm.export_jobs")

EXPORT_PRINCIPAL = Principal.worker("export")
#: Finished artifacts are downloadable for this long, then pruned (a transient at-rest copy —
#: see the model docstring). Import sources are deleted as soon as the import finishes.
_TTL = datetime.timedelta(hours=24)
#: What a finished import invalidates, on top of the `exports` event every job publishes.
_IMPORTED_RESOURCES = ("members", "tree", "records", "measurements", "documents", "usage")


#: A file-store ref with this suffix holds a sealed artifact. A ref ending ``.zip`` was written
#: by a release before artifacts were sealed and holds the readable ZIP. The ref lives in the
#: database, so someone who can only write the file store cannot swap one for the other.
_SEALED_SUFFIX = ".zip.enc"
#: Every artifact a release before sealing stored was a ZIP. A sealed value starts with the
#: envelope's version byte, never with this.
_ZIP_MAGIC = b"PK\x03\x04"
#: The fixed code (never exception text) on an import whose stored source can no
#: longer be opened: retired by a change of the family's key, altered in storage, or the key
#: is gone. The clients ask for the archive to be uploaded again.
SOURCE_GONE_ERROR = "archive_source_gone"
#: AES-GCM seals one artifact in one call, which the library limits to this many bytes. A
#: streaming form for larger exports belongs to the stored-format design.
MAX_ARTIFACT_BYTES = 2**31 - 1
#: ``pg_dump`` reads a row as text, with these bytes in hexadecimal at twice their size, and
#: PostgreSQL cannot build a text over 1 GiB: one larger value fails the whole database dump.
#: The spare 1 MiB covers the seal's few bytes and the row's other columns.
MAX_DB_ARTIFACT_BYTES = 2**29 - 2**20

#: A running job touches its row this often, from whichever process runs it.
_BEAT_SECONDS = 60
#: A running job silent for this long has no process behind it (``end_stale_exports``).
_STALE_AFTER = datetime.timedelta(minutes=15)
#: arq drops a queued job a day after it was enqueued, so no queue still holds a job that has
#: been pending for longer. The spare hour covers a job enqueued late.
_LOST_AFTER = datetime.timedelta(hours=25)


def max_artifact_bytes() -> int:
    """The largest artifact the configured file store can hold."""
    return MAX_DB_ARTIFACT_BYTES if get_blob_store().backend == BACKEND_DB else MAX_ARTIFACT_BYTES


def max_import_bytes(settings: Settings) -> int:
    """The largest archive a background import takes: its source is stored as one artifact."""
    cap = settings.max_archive_mb * 1024 * 1024 * ARCHIVE_TOTAL_CAP_MULTIPLIER
    return min(cap, max_artifact_bytes())


class ArtifactTooLarge(Exception):
    """The artifact is over :func:`max_artifact_bytes` and cannot be stored in one piece."""


class ImportSourceGone(Exception):
    """The stored import source is missing or does not open under the family's current key."""


_INTERNAL_VIEWER_CONTEXT_KEYS = frozenset(
    {
        "_authorization",
        "_file_policy_version",
        "_wrapped_artifact_dek_pub",
        "_wrapped_artifact_dek_slot",
        "_wrapped_artifact_dek_std",
    }
)


def _artifact_aad(job: ExportJob) -> bytes:
    return f"dm-export-artifact-v1|{job.family_id}|{job.id}".encode("ascii")


async def _encrypt_tno_artifact(session: AsyncSession, job: ExportJob, data: bytes) -> bytes | None:
    """Encrypt ``archive`` / ``import`` artifacts under ``Pub_Vault_Private`` / ``DK_Private``."""
    if job.kind not in ("archive", "import"):
        return None
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3, verify_pub_vault_mac
    from app.security.envelope import (
        SLOT_PRIVATE,
        SLOT_STANDARD,
        PrivateSlotUnavailableError,
        encrypt_with_file_dek,
        generate_dek,
    )
    from app.security.grant_context import peek_vault_bundle_for_family, vault_locked_exception
    from app.security.opaque import b64u_encode
    from app.security.xwing import xwing_encaps

    fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == job.family_id))
    if fk is None or fk.custody_mode != CUSTODY_TNO_V3:
        return None
    bundle = peek_vault_bundle_for_family(job.family_id)
    try:
        target_pub = fk.pub_vault_private or fk.pub_vault
        if target_pub is None and bundle is None:
            raise vault_locked_exception(
                family_id=job.family_id,
                message="TNO v3 export artifact requires Pub_Vault or an unlocked vault bundle",
            )
        if bundle is not None and bundle.dk_private is None:
            raise PrivateSlotUnavailableError(
                "DK_Private is required for private-inclusive archive/import artifacts"
            )
        artifact_dek = generate_dek()
        aad = _artifact_aad(job)
        ctx_updates: dict[str, Any] = dict(job.viewer_context or {})
        if target_pub is not None:
            if fk.pub_vault_private is not None:
                target_slot = SLOT_PRIVATE
                target_sig = fk.pub_vault_private_sig
            else:
                target_slot = SLOT_STANDARD
                target_sig = fk.pub_vault_sig
            await verify_pub_vault_mac(
                job.family_id,
                key_epoch=fk.key_epoch,
                slot=target_slot,
                pub_vault=target_pub,
                stored_sig=target_sig,
            )
            ct, ss = xwing_encaps(target_pub)
            wrap_key = HKDF(
                algorithm=hashes.SHA256(),
                length=32,
                salt=None,
                info=b"dm-export-pub-wrap|" + aad,
            ).derive(ss)
            nonce_pub = generate_dek()[:12]
            ctx_updates["_wrapped_artifact_dek_pub"] = b64u_encode(
                ct + nonce_pub + AESGCM(wrap_key).encrypt(nonce_pub, bytes(artifact_dek), aad)
            )
            ctx_updates["_wrapped_artifact_dek_slot"] = target_slot
        if bundle is not None:
            assert bundle.dk_private is not None  # noqa: S101
            sym_wrap_key = HKDF(
                algorithm=hashes.SHA256(),
                length=32,
                salt=None,
                info=b"dm-export-stdpriv-wrap|" + aad,
            ).derive(bytes(bundle.dk_standard) + bytes(bundle.dk_private))
            nonce_std = generate_dek()[:12]
            ctx_updates["_wrapped_artifact_dek_std"] = b64u_encode(
                nonce_std + AESGCM(sym_wrap_key).encrypt(nonce_std, bytes(artifact_dek), aad)
            )
        job.viewer_context = ctx_updates
        return encrypt_with_file_dek(
            artifact_dek, data, family_id=str(job.family_id), doc_id=job.id
        )
    finally:
        if bundle is not None:
            bundle.zeroize()


def _decrypt_tno_artifact(job: ExportJob, raw: bytes) -> bytes:
    ctx = job.viewer_context if isinstance(job.viewer_context, dict) else {}
    wrapped_pub = ctx.get("_wrapped_artifact_dek_pub")
    wrapped_std = ctx.get("_wrapped_artifact_dek_std")
    if not wrapped_pub and not wrapped_std:
        return raw
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    from app.security.envelope import (
        SLOT_PRIVATE,
        PrivateSlotUnavailableError,
        decrypt_with_file_dek,
    )
    from app.security.grant_context import (
        resolve_vault_bundle_for_family,
        vault_locked_exception,
    )
    from app.security.opaque import b64u_decode
    from app.security.xwing import XWING_CT_LEN, xwing_decaps, xwing_keygen_derand

    bundle = resolve_vault_bundle_for_family(job.family_id)
    aad = _artifact_aad(job)
    artifact_dek: bytes | None = None
    pub_slot = ctx.get("_wrapped_artifact_dek_slot")
    if isinstance(wrapped_pub, str):
        seed = (
            bundle.priv_vault_private_seed if pub_slot == SLOT_PRIVATE else bundle.priv_vault_seed
        )
        if pub_slot == SLOT_PRIVATE and bundle.dk_private is None:
            raise PrivateSlotUnavailableError(
                "DK_Private is required for private-inclusive archive/import artifacts"
            )
        if seed is not None:
            wire = b64u_decode(wrapped_pub)
            ct = wire[:XWING_CT_LEN]
            nonce = wire[XWING_CT_LEN : XWING_CT_LEN + 12]
            enc_dek = wire[XWING_CT_LEN + 12 :]
            kp = xwing_keygen_derand(bytes(seed))
            try:
                ss = xwing_decaps(ct, kp)
            finally:
                kp.zeroize()
            wrap_key = HKDF(
                algorithm=hashes.SHA256(),
                length=32,
                salt=None,
                info=b"dm-export-pub-wrap|" + aad,
            ).derive(ss)
            artifact_dek = AESGCM(wrap_key).decrypt(nonce, enc_dek, aad)
    if artifact_dek is None and isinstance(wrapped_std, str):
        if bundle.dk_private is None:
            raise PrivateSlotUnavailableError(
                "DK_Private is required for private-inclusive archive/import artifacts"
            )
        sym_wrap_key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"dm-export-stdpriv-wrap|" + aad,
        ).derive(bytes(bundle.dk_standard) + bytes(bundle.dk_private))
        wire_std = b64u_decode(wrapped_std)
        nonce_std, enc_std = wire_std[:12], wire_std[12:]
        artifact_dek = AESGCM(sym_wrap_key).decrypt(nonce_std, enc_std, aad)
    if artifact_dek is None:
        raise vault_locked_exception(family_id=job.family_id)
    return decrypt_with_file_dek(artifact_dek, raw, family_id=str(job.family_id), doc_id=job.id)


async def store_artifact(
    session: AsyncSession,
    job: ExportJob,
    data: bytes,
    principal: Principal = EXPORT_PRINCIPAL,
    *,
    reason: str = "store export artifact",
) -> None:
    """Seal ``data`` and persist it for ``job``: blobstore (fs/s3) or the row column (db).

    Nothing readable is stored. A ``tno_v3`` family's archive or import source is
    sealed to its vault public key (:func:`_encrypt_tno_artifact`: the server needs no read key to
    write it). Every other artifact is sealed under the family's key through the boundary, bound
    to this job's id, as for a stored document -- except a ``tno_v3`` family's encrypted backup,
    which holds only ciphertext and Tier-0 columns the database already holds in the clear, and
    whose family key the server does not hold."""
    if len(data) > max_artifact_bytes():
        raise ArtifactTooLarge()
    sealed = await _encrypt_tno_artifact(session, job, data)
    suffix = _SEALED_SUFFIX
    if sealed is None and await _server_custody(session, job.family_id):
        async with open_family_cipher(session, job.family_id, principal, reason=reason) as cipher:
            # CPU-bound on a multi-MB archive: off the event loop, as for documents. A cancelled
            # caller waits for the thread, so the build slot and the key outlive the work.
            context = job.aad_context("artifact_bytes")
            sealed = await thread_work_to_completion(lambda: cipher.encrypt(data, context=context))
    if sealed is None:
        sealed, suffix = data, ".zip"
    store = get_blob_store()
    job.storage_backend = store.backend
    if store.backend != BACKEND_DB:
        ref = new_ref(job.family_id, suffix=suffix)
        job.artifact_ref = ref  # before the write: a failed job deletes the file it names
        await stage_blob(session, store=store, ref=ref, data=sealed)
        job.artifact_bytes = None
    else:
        job.artifact_bytes = sealed
        job.artifact_ref = None


async def load_artifact(job: ExportJob) -> bytes:
    """Read ``job``'s bytes back exactly as stored: ciphertext (see :func:`open_artifact`)."""
    if job.storage_backend != BACKEND_DB and job.artifact_ref:
        return await blob_store_for(job.storage_backend).get(job.artifact_ref)
    return job.artifact_bytes or b""


async def _server_custody(session: AsyncSession, family_id: uuid.UUID) -> bool:
    """True unless the family is ``tno_v3``: the server holds (a wrap of) its key."""
    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3

    mode = await session.scalar(
        select(FamilyKey.custody_mode).where(FamilyKey.family_id == family_id)
    )
    return mode != CUSTODY_TNO_V3


def _tno_sealed(job: ExportJob) -> bool:
    ctx = job.viewer_context if isinstance(job.viewer_context, dict) else {}
    return bool(ctx.get("_wrapped_artifact_dek_pub") or ctx.get("_wrapped_artifact_dek_std"))


def _stored_readable(job: ExportJob, stored: bytes) -> bool:
    """True for an artifact stored as it was built: from a release before sealing (they live at
    most one TTL), or a ``tno_v3`` family's encrypted backup (see :func:`store_artifact`)."""
    if job.storage_backend != BACKEND_DB and job.artifact_ref:
        return not job.artifact_ref.endswith(_SEALED_SUFFIX)
    return stored.startswith(_ZIP_MAGIC)


async def open_artifact(
    session: AsyncSession,
    job: ExportJob,
    stored: bytes,
    principal: Principal,
    *,
    reason: str = "read export artifact",
) -> bytes:
    """The plaintext of what :func:`load_artifact` returned, for download or import."""
    if stored and _tno_sealed(job):
        # Opened with the vault bundle of this request or worker ticket (428 when locked).
        return _decrypt_tno_artifact(job, stored)
    if not stored or _stored_readable(job, stored):
        return stored
    family_id, context = job.family_id, job.aad_context("artifact_bytes")
    async with open_family_cipher(
        session, family_id, principal, reason=reason, for_write=False
    ) as cipher:
        # A cancelled download waits for its decrypt thread: the cipher is not closed (and its
        # key zeroed) under work that is still running.
        return await thread_work_to_completion(lambda: cipher.decrypt(stored, context=context))


async def delete_artifact(job: ExportJob) -> bool:
    """Clear fields only after successful cleanup or confirmed object absence.

    Downloads retain their artifact; explicit DELETE, pruning and import completion clean it.
    """
    if job.storage_backend != BACKEND_DB and job.artifact_ref:
        try:
            await blob_store_for(job.storage_backend).delete(job.artifact_ref)
        except BlobNotFound:
            pass
        except Exception:  # noqa: BLE001 — retain the pointer for a later cleanup attempt
            logger.warning(
                "export artifact cleanup deferred job=%s backend=%s", job.id, job.storage_backend
            )
            return False
    job.artifact_ref = None
    job.artifact_bytes = None
    return True


def defer_artifact_cleanup(job: ExportJob) -> None:
    """Make a ready artifact eligible for cron without extending an earlier expiry."""
    past = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
    expiry = job.expires_at
    if expiry is not None and expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=datetime.UTC)
    job.expires_at = min(expiry, past) if expiry is not None else past


async def retire_family_archives(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    blob_delete: Callable[[str, str], Awaitable[None]],
) -> int:
    """Expire every open or ready family archive at a person cut.

    A family archive holds every person, so one built before the cut would keep serving the
    erased person's data until its TTL. The caller holds the family lock, so a build that is
    still running cannot publish afterwards (``require_export_execution`` needs pending or
    running). Blob artifacts are deleted through ``blob_delete`` with the erasure's receipts.
    """
    jobs = list(
        await session.scalars(
            select(ExportJob)
            .where(
                ExportJob.family_id == family_id,
                ExportJob.kind == "archive",
                ExportJob.status.in_(("pending", "running", "ready")),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for job in jobs:
        if job.storage_backend != BACKEND_DB and job.artifact_ref:
            await blob_delete(job.storage_backend, job.artifact_ref)
        job.artifact_ref = None
        job.artifact_bytes = None
        job.byte_size = None
        job.expires_at = None
        job.status = "expired"
    return len(jobs)


def valid_archive_authorization(job: ExportJob) -> bool:
    """Match the metadata-only snapshot to its stored requester and family."""
    context = job.viewer_context
    snapshot = context.get("_authorization") if isinstance(context, dict) else None
    return (
        isinstance(snapshot, dict)
        and type(snapshot.get("version")) is int
        and snapshot["version"] == 2
        and type(snapshot.get("intake_answers")) is bool
        and job.requested_by is not None
        and snapshot.get("requester_id") == str(job.requested_by)
        and snapshot.get("family_id") == str(job.family_id)
    )


def capture_archive_authorization(
    spool: IO[bytes], family_id: uuid.UUID, requested_by: uuid.UUID | None
) -> dict[str, Any]:
    """Bind this build's dataset decision, never recover authority from an old artifact."""
    try:
        with zipfile.ZipFile(spool) as archive:
            manifest = json.loads(archive.read("manifest.json"))
    finally:
        spool.seek(0)
    return {
        "version": 2,
        "intake_answers": "intake_submissions" not in manifest["dataset_omissions"],
        "requester_id": str(requested_by),
        "family_id": str(family_id),
    }


async def require_archive_release(session: AsyncSession, job: ExportJob) -> None:
    """Caller holds the family lock; never load bytes to recover missing authority."""
    await require_target_policy(
        session,
        PolicyActor(job.requested_by),
        job.family_id,
        None,
        PolicyAction("export", "archive"),
    )
    context = job.viewer_context
    if context is None or not valid_archive_authorization(job):
        raise HTTPException(409, "export_authority_changed")
    decision = await evaluate_target_policy(
        session,
        PolicyActor(job.requested_by),
        job.family_id,
        None,
        PolicyAction("export", "intake_submissions"),
    )
    if context["_authorization"]["intake_answers"] and not decision.allowed:
        raise HTTPException(409, "export_authority_changed")


async def create_export_job(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    requested_by: uuid.UUID | None,
    kind: str,
    source: bytes | None = None,
    source_fingerprint: str | None = None,
    request_session_id: str | None = None,
    request_credential_epoch: int | None = None,
    request_credential_fingerprint: str | None = None,
    recent_auth_audit_id: uuid.UUID | None = None,
    request_device_id: uuid.UUID | None = None,
    principal: Principal = EXPORT_PRINCIPAL,
) -> ExportJob:
    """Create a pending job. For ``kind='import'`` ``source`` is the uploaded archive bytes,
    stored now (sealed under the family's key as ``principal``, backend-aware) so the worker
    can read them off-request, and
    ``source_fingerprint`` is that archive's hash — the duplicate check already ran at request
    time; the worker records the import against it once the rows land."""
    job = ExportJob(
        family_id=family_id,
        requested_by=requested_by,
        kind=kind,
        status="pending",
        source_fingerprint=source_fingerprint,
        request_session_id=request_session_id,
        request_credential_epoch=request_credential_epoch,
        request_credential_fingerprint=request_credential_fingerprint,
        recent_auth_audit_id=recent_auth_audit_id,
        request_device_id=request_device_id,
    )
    session.add(job)
    await session.flush()
    if source is not None:
        await store_artifact(session, job, source, principal, reason="store import source")
    return job


#: The fixed code of a build refused by ZIP admission (pending while the worker
#: retries; failed once its attempts are spent, or at once when run inline). It is the
#: admission refusal's own code; until an earlier migration it was
#: stored as the sentence "Build is busy. Try again shortly.".
BUILD_BUSY_ERROR = "zip_busy"
EXPORT_BUILD_TRIES = 3

#: User-correctable import failures, each a fixed code the clients turn into fixed copy.
ARCHIVE_INVALID = "archive_invalid"
ARCHIVE_UNSUPPORTED = "archive_unsupported"
ARCHIVE_TOO_LARGE = "archive_too_large"
#: An archive or backup that was built but is over :func:`max_artifact_bytes`. The direct
#: download stores nothing, and the fs and s3 stores hold more: the clients point to both.
EXPORT_TOO_LARGE = "export_too_large"
#: The capacity refusals ``apply_portable_import`` can raise, stored as their own
#: quota codes (``app/schemas/quota.py``) so the clients reuse the quota sentences.
IMPORT_QUOTA_CODES = frozenset(
    {"member_limit_reached", "storage_limit_reached", "person_creation_limit"}
)


def _import_failure_code(exc: BaseException) -> str:
    """The fixed ``error`` for a failed job, never exception text: a capacity refusal, an
    unsupported, an over-size or an unreadable archive and a lost source each get their own
    code; anything else is
    ``export_failed``. (A key-service refusal is decided at the seam in ``run_export_job``,
    where the drift guard in ``tests/test_kms_callers.py`` looks for it.)"""
    if isinstance(exc, HTTPException):
        detail: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
        code = detail.get("code")
        if code in IMPORT_QUOTA_CODES and exc.status_code == QUOTA_STATUS[code]:
            return str(code)
        if exc.status_code == 422 and code == ONSET_REFUSAL["code"]:
            return ARCHIVE_INVALID  # an archived record carries a malformed onset age
        return "export_failed"
    if isinstance(exc, UnsupportedArchive):
        return ARCHIVE_UNSUPPORTED
    if isinstance(exc, ArchiveTooLarge):
        return ARCHIVE_TOO_LARGE
    if isinstance(exc, ImportSourceGone):
        return SOURCE_GONE_ERROR
    # The archive checks raise ValueError (the synchronous import answers 422 for exactly
    # these); a member whose bytes fail their CRC raises BadZipFile.
    if isinstance(exc, (ValueError, zipfile.BadZipFile)):
        return ARCHIVE_INVALID
    return "export_failed"


class ExportBuildBusy(Exception):
    """ZIP admission refused the build (``zip_busy`` / ``security_store_unavailable``). The
    job was committed back to ``pending`` with :data:`BUILD_BUSY_ERROR` and no artifact."""


def _build_refused(exc: BaseException) -> bool:
    detail = exc.detail if isinstance(exc, HTTPException) else None
    return (
        isinstance(exc, HTTPException)
        and exc.status_code == 503
        and isinstance(detail, dict)
        and detail.get("code") in {"zip_busy", "security_store_unavailable"}
    )


async def mark_export_busy_failed(session: AsyncSession, job_id: uuid.UUID) -> None:
    """The busy job's last word: failed, fixed copy, no artifact. The client offers an
    explicit new prepare attempt; nothing re-queues it automatically."""
    job = await session.scalar(
        select(ExportJob)
        .where(ExportJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is not None and job.status == "pending":  # "running" is another run's by now
        job.status = "failed"
        job.error = BUILD_BUSY_ERROR
        job.artifact_ref = None
        job.artifact_bytes = None
        job.byte_size = None
    await session.commit()


@contextlib.contextmanager
def _sign_of_life(job_id: uuid.UUID) -> Iterator[None]:
    """Touch the running job's row every minute, so that ``end_stale_exports`` can tell a long
    build from one whose process has gone."""
    from app import db

    async def beat() -> None:
        while True:
            await asyncio.sleep(_BEAT_SECONDS)
            try:
                async with db.SessionLocal() as session:
                    await session.execute(
                        update(ExportJob)
                        .where(ExportJob.id == job_id, ExportJob.status == "running")
                        .values(updated_at=func.now())
                    )
                    await session.commit()
            except Exception:  # noqa: BLE001 — one missed beat is harmless; the next one tries again
                logger.warning("export job %s could not record a sign of life", job_id)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()


async def run_export_job(
    session: AsyncSession,
    job_id: uuid.UUID,
    *,
    redis: Any = None,
    authority_sessions: async_sessionmaker[AsyncSession] | None = None,
    worker_ticket: str | None = None,
    resume: bool = False,
) -> None:
    """Build (archive/backup) or import, off the request. Sets status + stores/loads the artifact.
    A lost Redis answer can leave one job queued AND running inline, so a run first claims the
    pending job; only a worker retry (``resume``) may take over one that is already running.
    A failure lands as ``status='failed'`` + ``error`` so the client can see it. The one raise
    is :class:`ExportBuildBusy`, after the job is committed back to ``pending``."""
    from app.security.worker_ticket import with_worker_vault_ticket

    row = (
        await session.execute(
            select(ExportJob.kind, ExportJob.family_id, ExportJob.requested_by).where(
                ExportJob.id == job_id
            )
        )
    ).one_or_none()
    if row is None:
        return
    kind, family_id, requested_by = row
    # Before the claim: a process that cannot open the ticket leaves the job to one that can.
    with (
        _sign_of_life(job_id),
        with_worker_vault_ticket(
            worker_ticket,
            purpose="export",
            family_id=family_id,
            resource_id=job_id,
        ),
    ):
        claimed = await session.scalar(
            update(ExportJob)
            .where(
                ExportJob.id == job_id,
                ExportJob.status.in_(("pending", "running") if resume else ("pending",)),
            )
            .values(status="running")
            .returning(ExportJob.id)
        )
        await session.commit()
        if claimed is None:
            return
        if kind in {"archive", "backup"}:
            await _run_download_job(
                session, job_id, redis=redis, authority_sessions=authority_sessions
            )
            return
        job: ExportJob | None = None
        try:
            if kind == "import":
                await acquire_family_crypto_lock(session, family_id, blocking=True)
                await require_target_policy(
                    session,
                    PolicyActor(requested_by),
                    family_id,
                    "archive_import",
                    PolicyAction("execute", "archive"),
                )
                job = await session.scalar(
                    select(ExportJob)
                    .where(ExportJob.id == job_id)
                    .options(undefer(ExportJob.artifact_bytes))
                    .execution_options(populate_existing=True)
                )
                if job is None or job.requested_by != requested_by or job.family_id != family_id:
                    raise HTTPException(404, "feature not available")
                try:
                    source = await open_artifact(
                        session,
                        job,
                        await load_artifact(job),
                        EXPORT_PRINCIPAL,
                        reason="read import source",
                    )
                except (InvalidTag, LookupError, BlobNotFound) as exc:
                    raise ImportSourceGone() from exc
                if not source:
                    raise ImportSourceGone()
                from app.tasks import ArqDispatcher, InlineDispatcher

                await session.commit()  # keeps the key-use audit; releases the family lock
                await require_target_policy(
                    session,
                    PolicyActor(requested_by),
                    family_id,
                    "archive_import",
                    PolicyAction("execute", "archive"),
                )
                await session.commit()
                with await prepare_portable_import(
                    source, get_scanner(), family_id=family_id
                ) as prepared:
                    await acquire_family_crypto_lock(session, family_id, blocking=True)
                    await require_target_policy(
                        session,
                        PolicyActor(requested_by),
                        family_id,
                        "archive_import",
                        PolicyAction("execute", "archive"),
                    )
                    # Capacity (seats, actual stored bytes, the requester's daily new-person
                    # allowance) is admitted inside apply_portable_import.
                    outcome = await apply_portable_import(
                        session,
                        family_id,
                        prepared,
                        EXPORT_PRINCIPAL,
                        dispatcher=ArqDispatcher(redis)
                        if redis is not None
                        else InlineDispatcher(),
                        actor_user_id=requested_by,
                    )
                job = await session.scalar(
                    select(ExportJob)
                    .where(ExportJob.id == job_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                # Ended as stale: the person may have started again, so these rows must not land.
                if job is None or job.status != "running":
                    raise RuntimeError("import job was deleted or ended")
                if not await delete_artifact(job):
                    defer_artifact_cleanup(job)
                # `result` stays the flat counts map (mobile decodes it as Map<String,Int>); the
                # rest of the outcome rides in its own columns.
                job.result = outcome.counts
                job.created_member_ids = [str(mid) for mid in outcome.created_member_ids]
                job.suggested_self_member_id = outcome.suggested_self_member_id
                if job.source_fingerprint:
                    # Duplicates were rejected at request time; between then and now another
                    # import of the same archive could have committed. Benign on THIS async/worker
                    # path specifically: record_archive_import is get-or-create, so the worst case
                    # is one extra copy. (The sync HTTP import path isn't this forgiving — see
                    # record_archive_import's docstring.)
                    await record_archive_import(
                        session,
                        job.family_id,
                        job.source_fingerprint,
                        requested_by=job.requested_by,
                        filename=job.filename,
                    )
                job.status = "ready"
        except Exception as exc:  # noqa: BLE001 — surface the failure on the job, don't crash the worker
            policy_denied = (
                isinstance(exc, HTTPException)
                and exc.status_code == 404
                and exc.detail == "feature not available"
            )
            if not policy_denied:
                logger.exception("export job %s (%s) failed", job_id, kind)
            await session.rollback()
            job = await session.scalar(
                select(ExportJob)
                .where(ExportJob.id == job_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            # Only while it still runs: an overlapping retry must not fail a finished import.
            if job is not None and job.status == "running":
                job.status = "failed"
                # A key-service refusal is the fixed code ``kms_busy`` (the clients' copy
                # "This is busy. Try again shortly."), never exception text; the patient retries
                # explicitly with a new job. A bad or unsupported archive and a capacity
                # refusal get their own fixed codes. Anything else is the fixed ``export_failed``:
                # the exception text stays in the log above, never in this listed Tier-0 column.
                job.error = (
                    POLICY_DENIED
                    if policy_denied
                    else KMS_BUSY_CODE
                    if type(exc).__name__ == "KMSBusy"
                    else _import_failure_code(exc)
                )
                # A failed import is over: its uploaded source goes now, or at the next prune.
                if job.kind == "import" and not await delete_artifact(job):
                    defer_artifact_cleanup(job)

        await commit_and_run_followups(session)
        if redis is not None and job is not None:
            with contextlib.suppress(Exception):  # a publish miss never fails the job
                await publish_change(redis, job.family_id, "exports")
                if job.kind == "import" and job.status == "ready":
                    # An import rewrites the whole unit off-request, so every open view has to
                    # refetch — not just the exports list.
                    for resource in _IMPORTED_RESOURCES:
                        await publish_change(redis, job.family_id, resource)


async def prune_expired_exports(session: AsyncSession, *, now: datetime.datetime) -> int:
    """Delete artifacts of ready jobs past their TTL + mark them expired (and the bytes a failed
    job still holds past its TTL). Returns the count. Bounded per run so a big backlog can't
    stall the cron."""
    rows = list(
        (
            await session.execute(
                select(ExportJob)
                .where(
                    or_(
                        ExportJob.status == "ready",
                        # A failed job still holding its bytes (an import source a whole-database
                        # restore cancelled) is cleaned up the same way.
                        and_(
                            ExportJob.status == "failed",
                            or_(
                                ExportJob.artifact_ref.is_not(None),
                                ExportJob.artifact_bytes.is_not(None),
                            ),
                        ),
                    ),
                    or_(
                        and_(ExportJob.expires_at.is_not(None), ExportJob.expires_at < now),
                        # A failed import from before sources were deleted on failure has no
                        # expiry at all, and would keep its readable upload for ever.
                        and_(
                            ExportJob.status == "failed",
                            ExportJob.kind == "import",
                            ExportJob.expires_at.is_(None),
                        ),
                    ),
                )
                .order_by(ExportJob.updated_at, ExportJob.id)
                .limit(200)
            )
        ).scalars()
    )
    completed = 0
    for job in rows:
        if not await delete_artifact(job):
            # Retry later without a full failed batch starving untouched artifacts.
            job.updated_at = now
            continue
        if job.kind == "import":
            job.expires_at = None
        elif job.status == "ready":
            job.status = "expired"
        completed += 1
    if rows:
        await commit_and_run_followups(session)
    return completed


async def end_stale_exports(
    session: AsyncSession, *, now: datetime.datetime, redis: Any = None
) -> int:
    """Fail running jobs whose process has gone (no :func:`_sign_of_life`) and pending jobs the
    queue has lost (:data:`_LOST_AFTER`), so that the client stops waiting and the person can
    start again. An import's source goes with it. A retry the
    queue still holds then finds the job ended and does nothing. A row someone holds locked is
    being worked on, so it is left alone. Returns the count."""
    jobs = list(
        await session.scalars(
            select(ExportJob)
            .where(
                or_(
                    and_(ExportJob.status == "running", ExportJob.updated_at < now - _STALE_AFTER),
                    and_(ExportJob.status == "pending", ExportJob.created_at < now - _LOST_AFTER),
                )
            )
            .order_by(ExportJob.updated_at, ExportJob.id)
            .limit(200)
            .with_for_update(skip_locked=True)
        )
    )
    for job in jobs:
        reason = "its process stopped" if job.status == "running" else "the queue lost it"
        logger.warning("export job %s (%s) ended: %s", job.id, job.kind, reason)
        job.status = "failed"
        job.error = "export_failed"
        defer_artifact_cleanup(job)
    families = {job.family_id for job in jobs}
    # The rows are released before the files go, so a slow file store holds up nothing. The
    # nightly prune retries a file that is still there.
    await session.commit()
    session.expunge_all()
    if redis is not None:
        for family_id in families:
            with contextlib.suppress(Exception):  # a publish miss never fails the sweep
                await publish_change(redis, family_id, "exports")
    for job in jobs:
        if await delete_artifact(job):
            await session.execute(
                update(ExportJob)
                .where(ExportJob.id == job.id)
                .values(artifact_ref=None, artifact_bytes=None)
            )
            await session.commit()
    return len(jobs)


async def list_export_jobs(
    session: AsyncSession, family_id: uuid.UUID, *, user_id: uuid.UUID, is_admin: bool
) -> list[ExportJob]:
    """The recent jobs this user may see, newest first (bounded). Another user's archive holds
    content decrypted for its requester alone, and backups are for admins; both are left out
    before the limit, so they never push the user's own jobs off the list."""
    visible = [
        ExportJob.family_id == family_id,
        or_(ExportJob.kind != "archive", ExportJob.requested_by == user_id),
    ]
    if not is_admin:
        visible.append(ExportJob.kind != "backup")
    return list(
        (
            await session.execute(
                select(ExportJob).where(*visible).order_by(ExportJob.created_at.desc()).limit(50)
            )
        ).scalars()
    )


class ExportAuthorizationChanged(Exception):
    """Queued authority was cut; the public error is always fixed."""


async def require_export_execution(session: AsyncSession, job_id: uuid.UUID) -> ExportJob:
    from fastapi import HTTPException

    from app.services.recent_auth import AuthBinding, lock_egress_binding

    locator = await session.get(ExportJob, job_id, populate_existing=True)
    if (
        locator is None
        or locator.kind not in {"archive", "backup"}
        or locator.status not in {"pending", "running"}
        or locator.requested_by is None
        or locator.request_session_id is None
        or locator.request_credential_epoch is None
        or locator.request_credential_fingerprint is None
        or locator.recent_auth_audit_id is None
    ):
        raise ExportAuthorizationChanged()
    binding = AuthBinding(
        locator.requested_by,
        locator.request_credential_epoch,
        locator.request_credential_fingerprint,
        locator.request_session_id,
        locator.request_device_id,
    )
    provenance = (locator.family_id, locator.kind, locator.recent_auth_audit_id)
    try:
        job = await lock_egress_binding(
            session, binding, provenance[0], kind=provenance[1], preparing=True, job_id=job_id
        )
    except HTTPException:
        raise ExportAuthorizationChanged() from None
    if (
        job is None
        or job.status not in {"pending", "running"}
        or job.requested_by != binding.user_id
        or job.request_session_id != binding.session_ref
        or job.request_credential_epoch != binding.credential_epoch
        or job.request_credential_fingerprint != binding.credential_fingerprint
        or job.request_device_id != binding.device_id
        or job.recent_auth_audit_id != provenance[2]
    ):
        raise ExportAuthorizationChanged()
    await require_target_policy(
        session,
        PolicyActor(job.requested_by),
        job.family_id,
        None,
        PolicyAction("backup", "backup")
        if job.kind == "backup"
        else PolicyAction("export", "archive"),
    )
    return job


async def _run_download_job(
    session: AsyncSession,
    job_id: uuid.UUID,
    *,
    redis: Any,
    authority_sessions: async_sessionmaker[AsyncSession] | None,
) -> None:
    from app import db
    from app.services.recent_auth import fresh_egress_transaction

    factory = authority_sessions or db.SessionLocal
    family_id = None
    artifact_ref = None
    busy = False
    try:
        async with factory() as authority:
            await fresh_egress_transaction(authority)
            job = await require_export_execution(authority, job_id)
            family_id, kind = job.family_id, job.kind
            requested_by, viewer_context = job.requested_by, job.viewer_context
            execution_authority = (
                job.family_id,
                job.kind,
                job.requested_by,
                job.request_session_id,
                job.request_credential_epoch,
                job.request_credential_fingerprint,
                job.request_device_id,
                job.recent_auth_audit_id,
            )
            await authority.commit()
        # ONE ZIP build slot (family lease, then a process slot) around the build,
        # the bounded read of the finished spool and the artifact store, so finished jobs
        # cannot form an unbounded second population of whole-artifact buffers. A refusal
        # (zip_busy / security_store_unavailable) puts the job back to pending, below.
        async with zip_build_slot(family_id, family_engine=family_kdf_engine(session)) as slot:
            # No authority locks while building. Backup owns its REPEATABLE READ snapshot.
            if kind == "backup":
                spool, filename = await create_backup_archive(
                    session, family_id, EXPORT_PRINCIPAL, build_slot=slot
                )
            else:
                spool, filename = await build_portable_archive(
                    session,
                    family_id,
                    Principal.user(str(requested_by)),
                    viewer_context={
                        k: v
                        for k, v in (viewer_context or {}).items()
                        if k not in _INTERNAL_VIEWER_CONTEXT_KEYS
                    },
                    build_slot=slot,
                )
            try:
                if kind == "archive":
                    viewer_context = dict(viewer_context or {})
                    viewer_context["_authorization"] = capture_archive_authorization(
                        spool, family_id, requested_by
                    )
                data = await slot.read_all(spool)
            finally:
                spool.close()
            await commit_and_run_followups(session)  # retain successful build/boundary audits
            session.expire_all()
            async with factory() as authority:
                await fresh_egress_transaction(authority)
                job = await require_export_execution(authority, job_id)
                if execution_authority != (
                    job.family_id,
                    job.kind,
                    job.requested_by,
                    job.request_session_id,
                    job.request_credential_epoch,
                    job.request_credential_fingerprint,
                    job.request_device_id,
                    job.recent_auth_audit_id,
                ):
                    raise ExportAuthorizationChanged()
                if kind == "archive":
                    job.viewer_context = viewer_context
                    await require_archive_release(authority, job)
                try:
                    await store_artifact(authority, job, data)
                    artifact_ref = job.artifact_ref
                    job.filename = filename
                    job.byte_size = len(data)
                    job.expires_at = datetime.datetime.now(datetime.UTC) + _TTL
                    if kind == "archive":
                        job.viewer_context = {
                            **(job.viewer_context or {}),
                            "_file_policy_version": 1,
                        }
                    job.status = "ready"
                    await authority.commit()
                    artifact_ref = None  # committed ownership now belongs to the job
                except BaseException:
                    # Read before rollback expires the ORM instance.
                    artifact_ref = artifact_ref or job.__dict__.get("artifact_ref")
                    raise
    except BaseException as exc:
        await session.rollback()
        async with factory() as failed:
            await fresh_egress_transaction(failed)
            surviving = await failed.scalar(
                select(ExportJob)
                .where(ExportJob.id == job_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            # COMMIT may have succeeded even when its acknowledgement was lost.
            # Resolve ownership under the job lock before deleting this attempt's object.
            if artifact_ref is not None and (
                surviving is None or surviving.artifact_ref != artifact_ref
            ):
                try:
                    await get_blob_store().delete(artifact_ref)
                except Exception:
                    # Storage failure must not prevent the durable failed-job transition.
                    logger.warning("unpublished export artifact cleanup failed")
            if (
                surviving is not None
                and surviving.kind in {"archive", "backup"}
                and surviving.status in {"pending", "running"}
                and _build_refused(exc)
            ):
                # Refused before any build work: same job id, back to pending, no artifact.
                family_id = surviving.family_id
                busy = True
                surviving.status = "pending"
                surviving.error = BUILD_BUSY_ERROR
                surviving.artifact_ref = None
                surviving.artifact_bytes = None
                surviving.byte_size = None
                await failed.commit()
            elif (
                surviving is not None
                and surviving.kind in {"archive", "backup"}
                and surviving.status in {"pending", "running"}
            ):
                family_id = surviving.family_id
                surviving.status = "failed"
                surviving.error = (
                    "export_authorization_changed"
                    if isinstance(exc, ExportAuthorizationChanged)
                    or (
                        isinstance(exc, HTTPException)
                        and exc.status_code == 409
                        and exc.detail == "export_authority_changed"
                    )
                    else POLICY_DENIED
                    if isinstance(exc, HTTPException)
                    and exc.status_code == 404
                    and exc.detail == "feature not available"
                    else KMS_BUSY_CODE
                    if type(exc).__name__ == "KMSBusy"
                    else EXPORT_TOO_LARGE
                    if isinstance(exc, ArtifactTooLarge)
                    else "export_failed"
                )
                if surviving.error == "export_failed":
                    logger.error("export job %s (%s) failed", job_id, surviving.kind, exc_info=exc)
                surviving.artifact_ref = None
                surviving.artifact_bytes = None
                surviving.byte_size = None
                await failed.commit()
        if not isinstance(exc, Exception):
            raise
    if redis is not None and family_id is not None:
        with contextlib.suppress(Exception):
            await publish_change(redis, family_id, "exports")
    if busy:
        raise ExportBuildBusy()
