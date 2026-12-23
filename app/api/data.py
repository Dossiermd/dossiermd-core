"""User-facing export & backup endpoints.

These are the everyday-user surface of the "you own your data" principle:
"Download my data" (readable) and "Download a backup" (encrypted, restorable).
Operators get the same capabilities plus restore via the ``dossiermd`` CLI.
"""

from __future__ import annotations

import asyncio
import datetime
import io
import re
import tempfile
import uuid
import zipfile
from collections.abc import AsyncIterator, Iterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import IO, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.api.uploads import read_capped_spooled, reject_oversized_body, scan_uploads_if_warm
from app.backup.archive import create_backup_archive
from app.config import get_settings
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_dispatcher,
    get_redis,
    note_foreign_refusal,
    refresh_current_user,
    require_family_access,
    require_family_admin,
    require_family_member,
    user_is_admin,
)
from app.export import archive_crypto
from app.export.exporter import export_family
from app.export.importer import import_tree
from app.export.portable import (
    ARCHIVE_TOTAL_CAP_MULTIPLIER,
    ArchiveReaderProof,
    apply_portable_import,
    build_portable_archive,
    prepare_portable_import,
)
from app.models.export_job import ExportJob
from app.models.family_key import FamilyKey, VaultBatch
from app.schemas import ArchiveImportResult, ExportJobOut, ExportRequest
from app.schemas.foreground import (
    FOREGROUND_ARCHIVE_RESPONSES,
    FOREGROUND_KDF_RESPONSES,
    FOREGROUND_ZIP_RESPONSES,
)
from app.schemas.quota import quota_responses
from app.schemas.recent_auth import BULK_RESPONSES
from app.security.boundary import CUSTODY_TNO_V3
from app.security.envelope import SLOT_PRIVATE, SLOT_STANDARD
from app.security.grant_context import (
    peek_vault_bundle_for_family,
    vault_locked_exception,
    vault_pending_batches_exception,
    vault_private_key_required_exception,
)
from app.security.locks import acquire_family_crypto_lock
from app.services import security_alerts
from app.services.archive_import import (
    ArchiveCapacity,
    InvalidPeriodArchive,
    check_duplicate_import,
    compute_archive_fingerprint,
    ensure_archive_capacity,
    prepare_archive_capacity,
    record_archive_import,
)
from app.services.cost_admission import admit_export_download, family_kdf_engine
from app.services.export_jobs import (
    capture_archive_authorization,
    create_export_job,
    defer_artifact_cleanup,
    delete_artifact,
    list_export_jobs,
    load_artifact,
    require_archive_release,
)
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.file_safety import FILE_SECURITY_HEADERS
from app.services.inbound_mail.constants import SCAN_MAX_FILE_BYTES
from app.services.malware import MalwareScanner, get_scanner
from app.services.members import get_member
from app.services.output_encoding import content_disposition
from app.services.ratelimit import client_identity, network_bucket, rate_limit
from app.services.recent_auth import (
    AdmittedEgressResponse,
    admit_bulk_egress,
    admitted_response,
)
from app.services.viewer_context import effective_viewer_context
from app.services.zip_build import zip_build_slot
from app.tasks import TaskDispatcher, commit_and_run_followups

router = APIRouter(prefix="/families/{family_id}", tags=["data"])


async def _require_archive_import_enabled(
    session: AsyncSession, current: CurrentUser, *, family_id: uuid.UUID
) -> None:
    """Importing a whole archive back into a unit is off by default at launch
    (``DM_ARCHIVE_IMPORT_ENABLED``, AND-ed with the ``archive_import`` operator flag — see
    ``app/services/archive_import.py``). When disabled these endpoints don't exist as far as a
    client is concerned — a 404, not a 403 — and the clients hide the import UI (via
    ``UsageOut.archive_import_enabled``). Export/download and the CLI are unaffected."""
    try:
        await require_target_policy(
            session,
            PolicyActor(current.user_id),
            family_id,
            "archive_import",
            PolicyAction("execute", "archive"),
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise


# The export/backup/archive GETs below are deliberately require_family_access:
# decrypted-export reads are open to viewers, who can already browse everything.

# Archive/backup builds are admitted by ``app.services.zip_build``: one family
# lease, then one of two process slots; a refusal is an immediate retryable 503, never a
# queue.
# The names build_portable_archive / create_backup_archive give their artifacts.
_PRODUCED_ZIP_NAME = re.compile(
    r"dossiermd-(?:archive|backup)-[A-Za-z0-9._-]{1,120}\.zip", re.ASCII
)


async def _archive_key(
    session: AsyncSession, family_id: uuid.UUID, passphrase: str
) -> archive_crypto.PreparedArchiveKey:
    """One admitted derive in the family's KDF lane (fresh salt). Called BEFORE the
    ZIP lease and the build, so a KDF refusal costs no build work; the caller holds the key
    in its ``with`` block until the wrap (zeroed on exit)."""
    return await archive_crypto.prepare_archive_key(
        passphrase,
        archive_crypto.new_archive_salt(),
        family_id=family_id,
        family_engine=family_kdf_engine(session),
    )


async def _unwrap_admitted(
    session: AsyncSession,
    family_id: uuid.UUID,
    spool: IO[bytes],
    plain: IO[bytes],
    passphrase_header: str,
) -> None:
    """Read and validate the header, derive ONCE in the target family's admitted KDF
    lane, then run the bounded framed AES core with the prepared key (zeroed on exit)."""
    passphrase = archive_crypto.passphrase_from_header(passphrase_header)
    salt = archive_crypto.read_archive_salt(spool)
    with await archive_crypto.prepare_archive_key(
        passphrase, salt, family_id=family_id, family_engine=family_kdf_engine(session)
    ) as archive_key:
        await asyncio.to_thread(archive_crypto.unwrap_stream_prepared, spool, plain, archive_key)


async def _throttle_export(current: CurrentUser, request: Request, redis) -> list[str]:
    """These are expensive boundary-opening builds/reconstructions (export, backup, AND
    import — import is the heavier side: full decrypt + re-encrypt), so every user gets a
    modest per-user cap. Demo visitors share one account and keep their own stricter
    per-IP + global caps. Fail-open helper: never blocks
    anyone when Redis is down.

    Returns each charged Redis bucket, so a failed build can refund it (``_export_budget``)."""
    if current.user.is_demo:
        bucket = network_bucket(client_identity(request))
        budgets = [(f"demoexport:ip:{bucket}", 3, 600)] if bucket is not None else []
        budgets.append(("demoexport:all", 30, 3600))
    else:
        budgets = [(f"dataexport:user:{current.user.id}", 6, 3600)]
    charged: list[str] = []
    for key, limit, window in budgets:
        bucket_key = await rate_limit(redis, key, limit=limit, window_seconds=window)
        if bucket_key is not None:
            charged.append(bucket_key)
    return charged


@asynccontextmanager
async def _export_budget(current: CurrentUser, request: Request, redis: Any) -> AsyncIterator[None]:
    """Charge the export budget for a synchronous build and give the charge back if the build
    fails. These GETs build the whole artifact before the first byte; a charge kept on failure
    meant six failed builds locked the user out of backup, export, import AND the async
    POST /exports fallback for an hour.

    The charge still lands BEFORE the build so the cap keeps bounding how many whole-corpus
    builds run (charging only on success lets an over-limit caller run a full build first). A
    build that SUCCEEDS stays charged even if the client stopped waiting: refunding a hang-up
    would let a client loop request-and-disconnect into unbounded builds. Imports keep the plain
    up-front charge — a failed import (a wrong archive passphrase) is what the cap must count."""
    charged = await _throttle_export(current, request, redis)
    try:
        yield
    except Exception:
        await _refund_export(redis, charged)
        raise


async def _refund_export(redis: Any, buckets: list[str]) -> None:
    if redis is None:
        return
    try:
        for bucket in buckets:
            if await redis.decr(bucket) < 0:
                # The window rolled over mid-build and the bucket had expired: DECR recreated
                # it at -1 with no TTL, a key that would never expire. Drop it.
                await redis.delete(bucket)
    except Exception:  # noqa: BLE001 — fail-open like rate_limit; never mask the build's error
        return


async def _ensure_capacity(session: AsyncSession, family_id: uuid.UUID, spool: IO[bytes]) -> None:
    """Quota-check the (already passphrase-unwrapped) upload from the ZIP's own declared
    contents, before anything is imported or a job is created. Leaves the spool rewound."""
    try:
        with zipfile.ZipFile(spool) as z:
            await ensure_archive_capacity(session, family_id, prepare_archive_capacity(z))
    except zipfile.BadZipFile:
        raise HTTPException(422, "not a valid archive (.zip expected)") from None
    finally:
        spool.seek(0)


def _stream_spooled_zip(spool: IO[bytes], filename: str) -> StreamingResponse:
    """Stream a spooled temp file as an ``application/zip`` download (with
    Content-Length), closing it when the response finishes."""
    spool.seek(0, 2)  # SEEK_END
    size = spool.tell()
    spool.seek(0)

    def _iter() -> Iterator[bytes]:  # sync generator: Starlette iterates it in a threadpool
        while True:
            chunk = spool.read(1 << 20)
            if not chunk:
                break
            yield chunk

    return StreamingResponse(
        _iter(),
        media_type="application/zip",
        headers={
            "content-disposition": content_disposition(filename),
            "content-length": str(size),
            **FILE_SECURITY_HEADERS,
        },
        background=BackgroundTask(spool.close),
    )


@router.get("/export", response_model=dict, responses=BULK_RESPONSES)
async def export_data(
    family_id: uuid.UUID,
    request: Request,
    fmt: str = Query("json", pattern="^(json|fhir)$", description="json | fhir"),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    step_up_token: str | None = Header(default=None, alias="X-Step-Up-Token"),
) -> Response:
    """Readable, decrypted export of everything this family owns. Audited."""
    async with _export_budget(current, request, redis):
        grant = await admit_bulk_egress(
            session, redis, current, request, family_id, token=step_up_token, kind=fmt
        )
        payload = await export_family(session, family_id, current.principal, fmt=fmt)
        owners = await security_alerts.notify_export_ordered(session, family_id)
        await session.commit()
        await security_alerts.announce_export_ordered(redis, family_id, owners, current.user_id)
    return admitted_response(
        JSONResponse(jsonable_encoder(payload), headers=FILE_SECURITY_HEADERS),
        current,
        request,
        family_id,
        grant,
        kind=fmt,
    )


@router.get("/backup", responses={**BULK_RESPONSES, **FOREGROUND_ZIP_RESPONSES})
async def download_backup(
    family_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    step_up_token: str | None = Header(default=None, alias="X-Step-Up-Token"),
) -> Response:
    """Portable, still-encrypted backup ZIP (``dossiermd.backup.v2``). Restore
    needs the recovery code (CLI ``dossiermd restore``)."""
    async with _export_budget(current, request, redis):
        grant = await admit_bulk_egress(
            session, redis, current, request, family_id, token=step_up_token, kind="backup"
        )
        # The builder reserves its own ZIP build slot (family lease, then a process slot).
        spool, filename = await create_backup_archive(session, family_id, current.principal)
        try:
            owners = await security_alerts.notify_export_ordered(session, family_id)
            await session.commit()
        except BaseException:
            spool.close()
            raise
        await security_alerts.announce_export_ordered(redis, family_id, owners, current.user_id)
    return admitted_response(
        _stream_spooled_zip(spool, filename), current, request, family_id, grant, kind="backup"
    )


@router.get("/archive", responses={**BULK_RESPONSES, **FOREGROUND_ARCHIVE_RESPONSES})
async def download_archive(
    family_id: uuid.UUID,
    request: Request,
    member_id: list[uuid.UUID] | None = Query(
        default=None,
        description="Optional: repeat to export only these people and their own data "
        "(a single person's slice). Omit for the whole unit. A member id from another "
        "family is silently excluded (the export is family-scoped).",
    ),
    passphrase: str | None = Header(
        default=None,
        alias="X-Archive-Passphrase",
        description="Optional: wrap the archive in an Argon2id + AES-256-GCM container so a "
        "leaked file is useless without it. You'll be asked for the same passphrase on import. "
        "There is no way to recover a forgotten archive passphrase. 8 to 256 characters, sent as "
        "percent-encoded UTF-8. Sent as a header (never the "
        "URL query) so a self-custody secret can't be co-logged with the request line.",
    ),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    step_up_token: str | None = Header(default=None, alias="X-Step-Up-Token"),
) -> Response:
    """A complete, browsable, re-importable ZIP archive: structured data + raw
    files + photos + an offline ``index.html`` viewer. Decrypted and audited —
    this is the GDPR/longevity export. Re-import via ``POST .../archive/import``.
    With ``passphrase`` set, the ZIP is streamed through a passphrase container first."""
    try:
        await require_target_policy(
            session,
            PolicyActor(current.user_id),
            family_id,
            None,
            PolicyAction("export", "archive"),
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise
    for selected in member_id or []:
        await get_member(session, family_id, selected, allow_missing=True)
    member_scope = set(member_id) if member_id else None
    # An empty header is refused too: never a plain ZIP for someone who asked for a protected one.
    if passphrase is not None:
        try:
            passphrase = archive_crypto.passphrase_from_header(passphrase)
        except archive_crypto.ArchivePassphraseError:
            raise HTTPException(
                422,
                "Use a passphrase of 8 to 256 characters, with no tabs, line breaks or "
                "unknown characters.",
            ) from None
    async with _export_budget(current, request, redis):
        grant = await admit_bulk_egress(
            session, redis, current, request, family_id, token=step_up_token, kind="archive"
        )
        viewer_context = await effective_viewer_context(session, current.user, family_id)
        async with AsyncExitStack() as held:
            # KDF first: a busy security-check lane refuses before any ZIP lease or build.
            archive_key = (
                held.enter_context(await _archive_key(session, family_id, passphrase))
                if passphrase
                else None
            )
            async with zip_build_slot(family_id, family_engine=family_kdf_engine(session)) as slot:
                spool, filename = await build_portable_archive(
                    session,
                    family_id,
                    current.principal,
                    member_ids=member_scope,
                    viewer_context=viewer_context,
                    reader_proof=ArchiveReaderProof(
                        current.user_id, current.token_version, current.device_id
                    ),
                    build_slot=slot,
                )
                try:
                    # Metadata only: never persisted, never exposed in the viewer context.
                    release = ExportJob(
                        family_id=family_id,
                        requested_by=current.user_id,
                        viewer_context={
                            "_authorization": capture_archive_authorization(
                                spool, family_id, current.user_id
                            )
                        },
                    )
                    owners = await security_alerts.notify_export_ordered(session, family_id)
                    await commit_and_run_followups(session)
                except BaseException:
                    spool.close()
                    raise
                await security_alerts.announce_export_ordered(
                    redis, family_id, owners, current.user_id
                )
                if archive_key is not None:
                    # Stream the plain ZIP spool through the passphrase wrapper into a second
                    # spool (1 MiB frames) on this build's ZIP worker, then serve that instead.
                    wrapped: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(
                        max_size=16 * 1024 * 1024
                    )
                    plain, key = spool, archive_key
                    try:
                        await slot.run(
                            lambda: archive_crypto.wrap_stream_prepared(plain, wrapped, key)
                        )
                    except BaseException:
                        wrapped.close()
                        raise
                    finally:
                        spool.close()
                    wrapped.seek(0)
                    spool, filename = wrapped, filename + ".enc"
    from app import db

    response = _stream_spooled_zip(spool, filename)

    async def ready(authority: AsyncSession) -> Response:
        await require_archive_release(authority, release)
        return response

    return AdmittedEgressResponse(
        ready,
        authority_sessions=db.SessionLocal,
        current=current,
        request=request,
        family_id=family_id,
        grant=grant,
        kind="archive",
        prepared_response=response,
    )


@router.post(
    "/archive/import", responses=FOREGROUND_KDF_RESPONSES, response_model=ArchiveImportResult
)
async def import_archive(
    family_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    force: bool = Query(
        False,
        description="Import even if this exact archive was already imported into this unit "
        "(the 409 `archive_already_imported` override).",
    ),
    x_archive_passphrase: str | None = Header(
        default=None,
        description="Passphrase if the archive was exported protected, as percent-encoded UTF-8.",
    ),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    scanner: MalwareScanner = Depends(get_scanner),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    redis=Depends(get_redis),
) -> ArchiveImportResult:
    """Import a portable archive ZIP into this unit. Additive; re-encrypts under
    this unit's key (so it works across versions). Returns counts of what landed,
    plus which imported person (if any) looks like the caller — see ``ArchiveImportResult``.
    If the archive was exported with a passphrase, send it in ``X-Archive-Passphrase``."""
    await _require_archive_import_enabled(session, current, family_id=family_id)
    await _throttle_export(current, request, redis)
    # An archive bundles every raw document. The upload streams to a spooled temp file
    # (disk-bound, not RAM), so the compressed upload gets the archive TOTAL cap; the
    # per-member/total decompression caps inside import_portable_archive guard bombs.
    max_bytes = get_settings().max_archive_mb * 1024 * 1024 * ARCHIVE_TOTAL_CAP_MULTIPLIER
    reject_oversized_body(request, max_bytes)
    spool = await read_capped_spooled(file, max_bytes)
    # A passphrase-wrapped archive is opaque bytes, not a ZIP — detect + decrypt it first.
    head = spool.read(len(archive_crypto.MAGIC))
    spool.seek(0)
    if archive_crypto.looks_encrypted(head):
        if not x_archive_passphrase:
            spool.close()
            raise HTTPException(422, "archive_passphrase_required")
        plain: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(
            max_size=16 * 1024 * 1024
        )
        try:
            await _unwrap_admitted(session, family_id, spool, plain, x_archive_passphrase)
        except archive_crypto.ArchivePassphraseError:
            spool.close()
            plain.close()
            raise HTTPException(422, "archive_passphrase_incorrect") from None
        finally:
            spool.close()
        plain.seek(0)
        spool = plain
    actor_id = current.user.id  # capture before a commit expires the ORM user
    try:
        await _scan_archive_if_warm(scanner, spool, file.filename, session, family_id, actor_id)
        # Fingerprint the PLAIN zip (the passphrase container is nonced), then refuse a
        # re-import of the same archive and fail fast on seats/storage — both before a row lands.
        fingerprint = await compute_archive_fingerprint(spool)
        await session.rollback()
        await _require_archive_import_enabled(session, current, family_id=family_id)
        await session.commit()
        with await prepare_portable_import(spool, scanner, family_id=family_id) as prepared:
            from app.deps import refresh_current_user
            from app.security.locks import acquire_family_crypto_lock

            await acquire_family_crypto_lock(session, family_id, blocking=True)
            await refresh_current_user(session, current)
            await _require_archive_import_enabled(session, current, family_id=family_id)
            await check_duplicate_import(session, family_id, fingerprint, force=force)
            # Fail fast on the archive's declared people/bytes before any row lands (a cheap
            # early refusal, never the charge); apply_portable_import then admits what it
            # actually wrote.
            await ensure_archive_capacity(
                session,
                family_id,
                ArchiveCapacity(prepared.incoming_members, prepared.incoming_bytes),
            )
            outcome = await apply_portable_import(
                session,
                family_id,
                prepared,
                current.principal,
                dispatcher=dispatcher,
                scanner=scanner,
                actor_user_id=current.user.id,
            )
        # Same transaction as the import: a rollback below takes the fingerprint with it.
        await record_archive_import(
            session, family_id, fingerprint, requested_by=actor_id, filename=file.filename
        )
        await commit_and_run_followups(session)
        return ArchiveImportResult(
            counts=outcome.counts,
            created_member_ids=outcome.created_member_ids,
            suggested_self_member_id=outcome.suggested_self_member_id,
        )
    except InvalidPeriodArchive as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        spool.close()


async def _scan_archive_if_warm(
    scanner: MalwareScanner,
    spool: IO[bytes],
    filename: str | None,
    session: AsyncSession,
    family_id: uuid.UUID,
    actor_id: uuid.UUID,
) -> None:
    """The warm-only scan of the uploaded zip itself: a signature is a
    422 before anything lands; a cold scanner lets it through, since every file inside is
    stored pending and scanned on its own. A zip larger than clamd's stream cap
    (StreamMaxLength = MaxFileSize) can't be scanned whole, so it isn't read into memory."""
    size = spool.seek(0, io.SEEK_END)
    spool.seek(0)
    if size > SCAN_MAX_FILE_BYTES:
        return
    data = spool.read()
    spool.seek(0)
    await scan_uploads_if_warm(
        scanner, [(filename or "archive.zip", data)], session, family_id, actor_id
    )


# --- Async export/backup/import (worker-offloaded — see app/models/export_job.py) ---------
#
# The GETs above build in-request (fine for a small family, instant). For a big / decades-long
# family that build can OOM, time out, or pin a scarce DB connection for minutes — so these
# endpoints hand the work to the ARQ worker and return a job to poll / get a realtime `exports`
# event for, then download the finished artifact.


def _job_out(job: ExportJob) -> ExportJobOut:
    return ExportJobOut.model_validate(job)


async def _require_private_keys(
    session: AsyncSession, family_id: uuid.UUID, *, reads_entries: bool = True
) -> None:
    """An archive or import job reads, writes and stores private entries, so its keys must
    include the private one, and the ingest seed while entries stored without keys wait to be
    merged (a finished archive opens without it: ``reads_entries=False``). A device first
    sends the standard key only: each 428 makes it re-send with one more, where the worker could
    only fail the job. A family whose keys the server holds sends none."""
    bundle = peek_vault_bundle_for_family(family_id)
    if bundle is None:
        custody = await session.scalar(
            select(FamilyKey.custody_mode).where(FamilyKey.family_id == family_id)
        )
        if custody == CUSTODY_TNO_V3:
            raise vault_locked_exception(family_id=family_id)
        return
    has_private = bundle.dk_private is not None
    seeds = {SLOT_STANDARD: bundle.priv_vault_seed, SLOT_PRIVATE: bundle.priv_vault_private_seed}
    missing = [slot for slot, seed in seeds.items() if seed is None]
    bundle.zeroize()
    if not has_private:
        raise vault_private_key_required_exception(family_id=family_id)
    if not reads_entries or not missing:
        return
    waiting = await session.scalar(
        select(VaultBatch.slot)
        .where(VaultBatch.family_id == family_id, VaultBatch.slot.in_(missing))
        .limit(1)
    )
    if waiting is not None:
        raise vault_pending_batches_exception(family_id=family_id, slot=waiting)


@router.post(
    "/exports",
    response_model=ExportJobOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses=BULK_RESPONSES,
)
async def request_export(
    family_id: uuid.UUID,
    req: ExportRequest,
    request: Request,
    # Creating a persisted async job is an action (member+); viewers keep the sync GET /archive.
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    redis=Depends(get_redis),
    step_up_token: str | None = Header(default=None, alias="X-Step-Up-Token"),
) -> ExportJobOut:
    """Kick off an async archive/backup build. Returns a pending job; the worker builds it
    off-request and publishes an `exports` event when it's ready to download."""
    if req.kind == "backup" and not await user_is_admin(session, current.user.id, family_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "requires owner/admin role")
    if req.kind == "archive":
        await _require_private_keys(session, family_id)
    await _throttle_export(current, request, redis)
    grant = await admit_bulk_egress(
        session,
        redis,
        current,
        request,
        family_id,
        token=step_up_token,
        kind=req.kind,
        preparing=True,
    )
    await refresh_current_user(session, current)
    await require_target_policy(
        session,
        PolicyActor(current.user_id),
        family_id,
        None,
        PolicyAction("backup", "backup")
        if req.kind == "backup"
        else PolicyAction("write", "archive"),
    )
    job = await create_export_job(
        session,
        family_id=family_id,
        requested_by=current.user_id,
        kind=req.kind,
        request_session_id=grant.binding.session_ref,
        request_credential_epoch=grant.binding.credential_epoch,
        request_credential_fingerprint=grant.binding.credential_fingerprint,
        recent_auth_audit_id=grant.audit_id,
        request_device_id=grant.binding.device_id,
    )
    if req.kind == "archive":
        # Captured now (click time) — the worker that builds this job runs user-less,
        # so it can't derive "what would this user have seen" itself.
        job.viewer_context = await effective_viewer_context(session, current.user, family_id)
    await dispatcher.run_export(session, job.id)
    owners = await security_alerts.notify_export_ordered(session, family_id)
    await commit_and_run_followups(session)  # dispatch only after the job is committed
    await security_alerts.announce_export_ordered(redis, family_id, owners, current.user_id)
    await session.refresh(job)  # inline dispatcher may have already finished it
    return _job_out(job)


@router.post(
    "/exports/import",
    responses=FOREGROUND_KDF_RESPONSES,
    response_model=ExportJobOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def request_import(
    family_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    force: bool = Query(
        False,
        description="Import even if this exact archive was already imported into this unit "
        "(the 409 `archive_already_imported` override).",
    ),
    x_archive_passphrase: str | None = Header(default=None),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    scanner: MalwareScanner = Depends(get_scanner),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    redis=Depends(get_redis),
) -> ExportJobOut:
    """Async archive import: store the (passphrase-unwrapped) upload, then import off-request.
    The passphrase is used transiently here and NEVER stored — only the plain ZIP is persisted
    for the worker. The zip gets its warm-only scan here; the worker stores each file pending
    and queues its scan.

    Duplicate + quota checks run HERE, not in the worker: the client still has the file in
    hand, so "already imported" can be answered with an "Import anyway" retry instead of a
    failed job the user has to re-upload for."""
    await _require_archive_import_enabled(session, current, family_id=family_id)
    await _require_private_keys(session, family_id)
    await _throttle_export(current, request, redis)
    from app.services.export_jobs import ArtifactTooLarge, max_import_bytes

    # The stored source is one sealed value, so a larger upload is refused before it is read.
    max_bytes = max_import_bytes(get_settings())
    reject_oversized_body(request, max_bytes)
    spool = await read_capped_spooled(file, max_bytes)
    try:
        head = spool.read(len(archive_crypto.MAGIC))
        spool.seek(0)
        if archive_crypto.looks_encrypted(head):
            if not x_archive_passphrase:
                raise HTTPException(422, "archive_passphrase_required")
            plain: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(
                max_size=16 * 1024 * 1024
            )
            try:
                await _unwrap_admitted(session, family_id, spool, plain, x_archive_passphrase)
            except archive_crypto.ArchivePassphraseError:
                plain.close()
                raise HTTPException(422, "archive_passphrase_incorrect") from None
            plain.seek(0)
            spool.close()
            spool = plain
        await _scan_archive_if_warm(
            scanner, spool, file.filename, session, family_id, current.user.id
        )
        fingerprint = await compute_archive_fingerprint(spool)
        await check_duplicate_import(session, family_id, fingerprint, force=force)
        await _ensure_capacity(session, family_id, spool)
        spool.seek(0)
        source = spool.read()
    finally:
        spool.close()

    await _require_archive_import_enabled(session, current, family_id=family_id)

    try:
        job = await create_export_job(
            session,
            family_id=family_id,
            requested_by=current.user.id,
            kind="import",
            source=source,
            source_fingerprint=fingerprint,
            principal=current.principal,
        )
    except ArtifactTooLarge:
        raise HTTPException(413, "archive too large to import here") from None
    await dispatcher.run_export(session, job.id)
    await commit_and_run_followups(session)
    await session.refresh(job)
    return _job_out(job)


@router.get("/exports", response_model=list[ExportJobOut])
async def list_exports(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[ExportJobOut]:
    """This family's recent async export/backup/import jobs, newest first. Another user's
    ARCHIVE job is left out: it holds content decrypted for its requester alone."""
    can_backup = await user_is_admin(session, current.user.id, family_id)
    return [
        _job_out(j)
        for j in await list_export_jobs(
            session, family_id, user_id=current.user.id, is_admin=can_backup
        )
    ]


def _archive_of_someone_else(job: ExportJob, user_id: uuid.UUID) -> bool:
    """A readable archive is built under its requester's journal rules (export_jobs), so it
    is theirs alone — nobody else lists, downloads or deletes it, admins included. Backup and
    import jobs keep family-wide visibility (a backup is ciphertext)."""
    return job.kind == "archive" and job.requested_by != user_id


async def _load_export_job(
    session: AsyncSession, family_id: uuid.UUID, job_id: uuid.UUID, user_id: uuid.UUID
) -> ExportJob:
    # Ownership, TTL and dataset authority use metadata only. Cleanup needs no plaintext.
    job = await session.get(ExportJob, job_id, populate_existing=True)
    # Someone else's archive answers exactly like a missing job: 404, not 403, so its
    # existence isn't confirmed.
    if job is None or job.family_id != family_id or _archive_of_someone_else(job, user_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "export job not found")
    return job


async def _load_export_job_metadata(
    session: AsyncSession, family_id: uuid.UUID, job_id: uuid.UUID, user_id: uuid.UUID
) -> ExportJob:
    job = await session.scalar(
        select(ExportJob)
        .where(ExportJob.id == job_id, ExportJob.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if (
        job is None
        or _archive_of_someone_else(job, user_id)
        or (job.kind == "backup" and not await user_is_admin(session, user_id, family_id))
    ):
        raise HTTPException(404, "export job not found")
    return job


async def _ready_artifact_response(
    session: AsyncSession, job: ExportJob, current: CurrentUser
) -> StreamingResponse:
    # Imported here, not at the top: devdocs cites line ranges of this file's first half.
    from cryptography.exceptions import InvalidTag

    from app.services.blobstore import BlobNotFound
    from app.services.export_jobs import open_artifact

    if job.status != "ready":
        raise HTTPException(409, f"export is {job.status}")
    if job.kind == "archive" and (job.viewer_context or {}).get("_file_policy_version") != 1:
        defer_artifact_cleanup(job)
        await session.commit()  # cron deletes the old artifact; a refusal releases no bytes
        raise HTTPException(
            409,
            "Export a new archive to download your files safely.",
            headers=FILE_SECURITY_HEADERS,
        )
    expires_at = job.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=datetime.UTC)
    if expires_at is not None and expires_at <= datetime.datetime.now(datetime.UTC):
        raise HTTPException(status.HTTP_409_CONFLICT, "export is expired")
    if job.kind == "archive":
        await require_archive_release(session, job)
    if job.storage_backend == "db":
        await session.refresh(job, ["artifact_bytes"])
    try:
        data = await open_artifact(session, job, await load_artifact(job), current.principal)
    except (InvalidTag, LookupError, BlobNotFound):
        # Altered or missing in storage, or the family's key is gone: nothing is released.
        # (The cipher reports the failed authentication itself.)
        raise HTTPException(
            status.HTTP_409_CONFLICT, "export is unavailable", headers=FILE_SECURITY_HEADERS
        ) from None
    # Only a name in a producer's own fixed shape is served: a stored filename is row
    # metadata (download_export refuses import jobs before this point), so a tampered or
    # legacy value can never choose the download name or its suffix.
    filename = (
        job.filename
        if job.filename and _PRODUCED_ZIP_NAME.fullmatch(job.filename)
        else f"dossiermd-{job.kind}.zip"
    )

    def _iter() -> Iterator[bytes]:
        view = memoryview(data)
        for i in range(0, len(view), 1 << 20):
            yield bytes(view[i : i + (1 << 20)])

    return StreamingResponse(
        _iter(),
        media_type="application/zip",
        headers={
            "content-disposition": content_disposition(filename),
            "content-length": str(len(data)),
            **FILE_SECURITY_HEADERS,
        },
    )


@router.get("/exports/{job_id}/download", responses=BULK_RESPONSES)
async def download_export(
    family_id: uuid.UUID,
    job_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    step_up_token: str | None = Header(default=None, alias="X-Step-Up-Token"),
    redis=Depends(get_redis),
) -> Response:
    """Download a finished export artifact (authenticated — no public token). Streams the
    stored bytes back; 409 if the job isn't ready/expired."""
    # The stored artifact is ciphertext; `_ready_artifact_response` opens it. (The docstring
    # above is the published operation description in openapi.json: unchanged on purpose.)
    from app import db

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    try:
        await require_target_policy(
            session, PolicyActor(current.user_id), family_id, None, PolicyAction("read", "archive")
        )
    except HTTPException:
        await note_foreign_refusal(session, current.user_id, family_id)
        raise
    job = await _load_export_job_metadata(session, family_id, job_id, current.user_id)
    if job.kind == "import":
        raise HTTPException(409, "import source is not downloadable")
    kind = job.kind
    if kind == "archive":
        await _require_private_keys(session, family_id, reads_entries=False)
    await session.commit()  # Release metadata authority locks before receipt-store I/O.
    grant = await admit_bulk_egress(
        session,
        redis,
        current,
        request,
        family_id,
        token=step_up_token,
        kind=kind,
        job_id=job_id,
    )
    await admit_export_download(redis, family_id)

    async def ready(authority: AsyncSession) -> Response:
        metadata = await _load_export_job_metadata(authority, family_id, job_id, current.user_id)
        return await _ready_artifact_response(authority, metadata, current)

    return AdmittedEgressResponse(
        ready,
        authority_sessions=db.SessionLocal,
        current=current,
        request=request,
        family_id=family_id,
        grant=grant,
        kind=kind,
        job_id=job_id,
    )


@router.delete(
    "/exports/{job_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={503: {"description": "Artifact cleanup deferred; retry deletion."}},
)
async def delete_export(
    family_id: uuid.UUID,
    job_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    """Delete a job + its stored artifact now (don't wait for the TTL prune)."""
    job = await _load_export_job(session, family_id, job_id, current.user.id)
    if not await delete_artifact(job):
        if job.status == "ready":
            defer_artifact_cleanup(job)
            await session.commit()
        raise HTTPException(503, "artifact_cleanup_deferred")
    await session.delete(job)
    await session.commit()


@router.post(
    "/import",
    responses=quota_responses("member_limit_reached", "person_creation_limit", conflicts=(409,)),
)
async def import_data(
    family_id: uuid.UUID,
    export: dict[str, Any],
    request: Request,
    include_records: bool = Query(default=True),
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> dict[str, int]:
    """Import a tree export (members + relationships [+ records]) into this unit.

    Additive: imported people get fresh ids and are never marked as anyone's
    'self'. Records are re-encrypted under this unit's key.
    """
    await _throttle_export(current, request, redis)
    try:
        return await import_tree(
            session,
            family_id,
            export,
            current.principal,
            actor_user_id=current.user.id,
            include_records=include_records,
        )
    except ValueError as exc:  # same convention as the archive import: a bad file is a 422
        raise HTTPException(422, str(exc)) from exc
