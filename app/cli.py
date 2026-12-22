"""``dossiermd`` operator CLI — the self-hoster's layer of progressive disclosure.

Wraps the same core the API uses, so operators get simple commands instead of
hand-rolled SQL or curl:

    python -m app.cli gen-key                         # make a KMS master key
    python -m app.cli export   --family <id> [--format json|fhir] [--out f.json]
    python -m app.cli backup   --family <id> [--out backup.zip]
    python -m app.cli restore  --in backup.zip --recovery-code - < phrase.txt

Backups are encrypted (v2 = a streamed .zip; restore also accepts the legacy v1
JSON); restore requires the recovery code shown at signup.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import dataclasses
import datetime
import json
import os
import shutil
import sys
import uuid
from collections.abc import Callable, Coroutine
from functools import wraps
from typing import IO, Any, NoReturn

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import operator_cli, secops_cli, selfhost_cli
from app.backup.archive import create_backup_archive
from app.db import SessionLocal
from app.export.exporter import export_family
from app.export.portable import build_portable_archive, import_portable_archive
from app.extensions import extension_cli_commands
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.user import User
from app.observability.private_logging import install_private_logging
from app.security.principal import Principal
from app.services import audit_repair
from app.services.email import drain_spawned_emails
from app.services.erasure.guard import ErasedFamilyError, pending_login_erasure
from app.services.feature_flags import PolicyActor
from app.services.secops import flusher

_OPERATOR = Principal.worker("cli")
ERASURE_DRAIN_MAX_ITERATIONS = 1000
_RECOVERY_REISSUE_NOTICE = (
    "The recovery phrase still restores backups. Account recovery by phrase needs an owner "
    "to reissue the phrase in Settings → Security."
)
_CLAIM_LINK_NOTICE = (
    "The restored family has no logins. Run `claim-link --family {family_id}` and send the link "
    "to the person who should own it."
)


_RESTORE_INCOMPLETE = "error: restore replay is incomplete; run reapply-erasures before serving"
_RESTORE_GATE_BUSY = "error: restore gate is busy; stop traffic and retry"
_LEDGER_INDEX_INCOMPLETE = (
    "error: erasure ledger index is not verified complete; run the command again, or "
    "`reapply-erasures` when history is missing"
)
_LEDGER_HISTORY_INCOMPLETE = (
    "error: erasure ledger history is incomplete or inconsistent; never restore the ledger "
    "with an older database"
)
_LEDGER_INDEX_UNAVAILABLE = "error: erasure ledger index is unavailable; check its storage"


def _drain_security_emails(
    command: Callable[[argparse.Namespace], Coroutine[Any, Any, None]],
) -> Callable[[argparse.Namespace], Coroutine[Any, Any, None]]:
    """Finish committed notices before asyncio.run closes the command's event loop."""

    @wraps(command)
    async def run(args: argparse.Namespace) -> None:
        try:
            await command(args)
        finally:
            await drain_spawned_emails(timeout=30)

    return run


def _private_file(out: str, mode: str) -> IO[Any]:
    """``out`` opened for writing, readable by this user only (an export holds plaintext
    health data): created 0600, an existing file truncated and set to 0600, never a link."""
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    os.fchmod(fd, 0o600)
    return os.fdopen(fd, mode, encoding="utf-8" if "b" not in mode else None)


def _write_failed(out: str, exc: OSError) -> NoReturn:
    """One plain line, never a traceback, when the output file cannot be written (inside
    the containers everything but /tmp is read-only)."""
    print(f"error: cannot write {out}: {exc.strerror or exc}", file=sys.stderr)
    raise SystemExit(1) from None


def _emit(payload: dict[str, Any], out: str | None) -> None:
    text = json.dumps(payload, indent=2)
    if out:
        try:
            with _private_file(out, "w") as fh:
                fh.write(text)
        except OSError as exc:
            _write_failed(out, exc)
        print(f"wrote {out}", file=sys.stderr)
    else:
        print(text)


async def _expire_invite_proofs(args: argparse.Namespace) -> None:
    from app.services.invitation_proof import expire_pending_invite_proofs

    total = 0
    async with SessionLocal() as session:
        while count := await expire_pending_invite_proofs(session, batch=args.batch):
            await session.commit()
            total += count
        await session.commit()
    print(total)


def _invite_proof_batch(value: str) -> int:
    batch = int(value)
    if not 1 <= batch <= 500:
        raise argparse.ArgumentTypeError("batch must be between 1 and 500")
    return batch


async def _export(args: argparse.Namespace) -> None:
    from app.security.grant_context import with_vault_bundle

    family_id = uuid.UUID(args.family)
    async with SessionLocal() as session:
        bundle = await _operator_tno_bundle(
            session, family_id, getattr(args, "recovery_code", None), what="an export"
        )
        try:
            with contextlib.ExitStack() as stack:
                if bundle is not None:
                    stack.enter_context(with_vault_bundle(bundle))
                payload = await export_family(session, family_id, _OPERATOR, fmt=args.format)
                await session.commit()
        finally:
            if bundle is not None:
                bundle.zeroize()
    _emit(payload, args.out)


def _write_spool(spool: IO[bytes], out: str) -> int:
    """Copy a spooled temp file to ``out``; returns the byte count."""
    try:
        with _private_file(out, "wb") as fh:
            shutil.copyfileobj(spool, fh)
            return fh.tell()
    except OSError as exc:
        _write_failed(out, exc)
    finally:
        spool.close()


async def _backup(args: argparse.Namespace) -> None:
    async with SessionLocal() as session:
        spool, filename = await create_backup_archive(session, uuid.UUID(args.family), _OPERATOR)
        await session.commit()
    out = args.out or filename
    size = _write_spool(spool, out)
    print(f"wrote {out} ({size} bytes)", file=sys.stderr)


def _migrate() -> None:
    """``alembic upgrade head`` for the core, then for each loaded extension's own chain."""
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    from app.extension_migrations import upgrade_extensions

    root = Path(__file__).resolve().parent.parent
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    command.upgrade(cfg, "head")
    for name in upgrade_extensions():
        print(f"migrated extension {name}", file=sys.stderr)


async def _extension_guard() -> None:
    """Erasure and restore must not run while an extension's tables lack their owner."""
    from app.config import get_settings
    from app.services.extension_guard import startup_guard

    await startup_guard(production=get_settings().is_production)


async def _purge_extension(args: argparse.Namespace) -> None:
    from app.services.extension_guard import PurgeRefusedError, purge, purge_phrase

    confirmation = args.confirm
    if confirmation is None:
        print(
            f"This drops every table recorded for the extension {args.name}, with the data in "
            f"them. It cannot be undone. Type '{purge_phrase(args.name)}' to continue.",
            file=sys.stderr,
        )
        confirmation = input("> ").strip()
    try:
        dropped = await purge(args.name, confirmation=confirmation, actor_id="cli")
    except PurgeRefusedError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    print(f"dropped {len(dropped)} table(s): {', '.join(dropped) or 'none were present'}")


@_drain_security_emails
async def _restore(args: argparse.Namespace) -> None:
    from cryptography.exceptions import InvalidTag
    from sqlalchemy.exc import SQLAlchemyError

    from app.backup.archive import _restore_validated
    from app.backup.limits import BackupValidationError
    from app.backup.runner import RestoreProfile, prepare_backup_restore
    from app.security.recovery import is_valid_recovery_code
    from app.services.erasure.restore import (
        RestoreGateBusyError,
        SQLiteRecoveryRefusedError,
        recovery_scope,
        resume_restore_replays,
    )

    summaries: dict[uuid.UUID, Any] = {}
    try:
        async with contextlib.AsyncExitStack() as stack:
            try:
                async with asyncio.timeout(RestoreProfile().wall_seconds):
                    fh = stack.enter_context(open(getattr(args, "in"), "rb"))
                    # Bounded admission first (no database), then exclusive recovery BEFORE
                    # the working session, held through the row+marker commit, every replay
                    # commit and the final verification.
                    prepared = await stack.enter_async_context(await prepare_backup_restore(fh))
                    # A legacy (BIP39) phrase carries a checksum: check it before any
                    # key work, so a mistyped word gets a clear message. A tno_v3 family's
                    # phrase comes from the apps' own word list and has none; its unwrap
                    # decides.
                    if prepared.backup.tno_key_metadata is None and not is_valid_recovery_code(
                        args.recovery_code
                    ):
                        print(
                            "error: that doesn't look like a valid recovery phrase — check "
                            "for a mistyped, missing, or out-of-order word (BIP39 checksum "
                            "failed).",
                            file=sys.stderr,
                        )
                        raise SystemExit(2)
                    await stack.enter_async_context(recovery_scope())
                    # Inside the scope: outside it a pending replay refuses every session.
                    await _extension_guard()
                    async with SessionLocal() as session:
                        try:
                            family_id = await _restore_validated(
                                session,
                                prepared.backup,
                                prepared.blobs,
                                args.recovery_code,
                                _OPERATOR,
                            )
                            await session.commit()
                        except BaseException:
                            await session.rollback()
                            raise
            except (SQLiteRecoveryRefusedError, RestoreGateBusyError):
                raise
            except ErasedFamilyError as exc:
                print(f"error: {exc}", file=sys.stderr)
                raise SystemExit(1) from None
            except (BackupValidationError, InvalidTag, OSError, TimeoutError, SQLAlchemyError):
                print("error: backup restore failed.", file=sys.stderr)
                raise SystemExit(1) from None
            # The working session is closed: replay opens its own, one at a time.
            await resume_restore_replays(summaries=summaries)
            if family_id not in summaries or not await _restore_verified(family_id):
                print(_RESTORE_INCOMPLETE, file=sys.stderr)
                raise SystemExit(1)
    except SQLiteRecoveryRefusedError:
        print(f"error: {SQLiteRecoveryRefusedError.message}", file=sys.stderr)
        raise SystemExit(1) from None
    except RestoreGateBusyError:
        print(_RESTORE_GATE_BUSY, file=sys.stderr)
        raise SystemExit(1) from None
    # Success is announced only after the generation is verified complete.
    print(f"restored family {family_id}", file=sys.stderr)
    print(_RECOVERY_REISSUE_NOTICE, file=sys.stderr)
    print(_CLAIM_LINK_NOTICE.format(family_id=family_id), file=sys.stderr)
    print(json.dumps(dataclasses.asdict(summaries[family_id]), indent=2, default=str))


async def _restore_verified(family_id: uuid.UUID) -> bool:
    from app.models.restore_replay import RestoreReplay

    async with SessionLocal() as session:
        marker = await session.get(RestoreReplay, family_id)
        return (
            marker is not None
            and marker.state == "complete"
            and marker.checkpoint == "verified"
            and marker.completed_at is not None
        )


async def _restore_status(args: argparse.Namespace) -> None:
    """Read-only operator view of the restore fence: ids, fixed states and timestamps only."""
    from app.services.erasure.restore import restore_status

    markers = await restore_status()
    print(json.dumps(markers, indent=2))
    if any(not marker["complete"] for marker in markers):
        print(_RESTORE_INCOMPLETE, file=sys.stderr)
        raise SystemExit(1)


async def _erasure_ledger_index(args: argparse.Namespace) -> None:
    """Operator surface over the same indexed-ledger code startup uses. Fixed
    copy only; exit 1 whenever the index is not verified complete and current."""
    from app.services.erasure.ledger_index import (
        LEDGER_VERIFICATION_SENTINEL,
        LedgerHistoryIncomplete,
        LedgerIndexUnavailable,
        index_status,
        reset_for_rebuild,
        verify_until_settled,
    )
    from app.services.erasure.restore import (
        RestoreGateBusyError,
        RestoreReplayPendingError,
        SQLiteRecoveryRefusedError,
        recovery_scope,
        restore_status,
    )

    if args.status:
        fence = next(
            (
                m
                for m in await restore_status()
                if m["family_id"] == str(LEDGER_VERIFICATION_SENTINEL)
            ),
            None,
        )
        status: dict[str, Any]
        try:
            async with SessionLocal() as session:
                status = await index_status(session)
        except (RestoreReplayPendingError, RestoreGateBusyError):
            status = {"fenced": True}
        except LedgerHistoryIncomplete:
            status = {"error": "history_incomplete"}
        except LedgerIndexUnavailable:
            status = {"error": "index_unavailable"}
        status["verification_fence"] = (
            None
            if fence is None
            else {k: fence[k] for k in ("state", "checkpoint", "last_error", "complete")}
        )
        print(json.dumps(status, indent=2))
        if not status.get("current") or (fence is not None and not fence["complete"]):
            print(_LEDGER_INDEX_INCOMPLETE, file=sys.stderr)
            raise SystemExit(1)
        return
    try:
        async with recovery_scope():
            if args.rebuild:
                async with SessionLocal() as session:
                    await reset_for_rebuild(session)
                    await session.commit()
            # Only --initialize may adopt an empty index beside existing request rows.
            progress = await verify_until_settled(initialize=bool(args.initialize))
    except SQLiteRecoveryRefusedError:
        print(f"error: {SQLiteRecoveryRefusedError.message}", file=sys.stderr)
        raise SystemExit(1) from None
    except RestoreGateBusyError:
        print(_RESTORE_GATE_BUSY, file=sys.stderr)
        raise SystemExit(1) from None
    except LedgerHistoryIncomplete:
        print(_LEDGER_HISTORY_INCOMPLETE, file=sys.stderr)
        raise SystemExit(1) from None
    except LedgerIndexUnavailable:
        print(_LEDGER_INDEX_UNAVAILABLE, file=sys.stderr)
        raise SystemExit(1) from None
    print(json.dumps(dataclasses.asdict(progress), indent=2))
    if not progress.complete:
        print(_LEDGER_INDEX_INCOMPLETE, file=sys.stderr)
        raise SystemExit(1)


async def _replay_erasures(*, restored_database: bool) -> Any:
    """``reapply-erasures``' core, inside the caller's ``recovery_scope`` (also run by
    ``regional-restore``). Returns the ``ReapplySummary``, or None while a restore replay is
    still incomplete."""
    from app.services.erasure.ledger import reapply_erasures
    from app.services.erasure.restore import (
        incomplete_restore_count,
        prepare_database_replay,
        resume_restore_replays,
    )

    if restored_database:
        # Raw DB/PITR restore: an in-DB marker cannot prove the snapshot replayed.
        async with SessionLocal() as session:
            await prepare_database_replay(session)
            await session.commit()
    await resume_restore_replays()
    if await incomplete_restore_count():
        return None
    return await reapply_erasures()


@_drain_security_emails
async def _reapply_erasures(args: argparse.Namespace) -> None:
    from app.services.erasure.restore import (
        RestoreGateBusyError,
        SQLiteRecoveryRefusedError,
        recovery_scope,
    )

    try:
        async with recovery_scope():
            # Inside the scope: outside it a pending replay refuses every session.
            await _extension_guard()
            summary = await _replay_erasures(
                restored_database=getattr(args, "restored_database", False)
            )
            if summary is None:
                print(_RESTORE_INCOMPLETE, file=sys.stderr)
                raise SystemExit(1)
    except SQLiteRecoveryRefusedError:
        print(f"error: {SQLiteRecoveryRefusedError.message}", file=sys.stderr)
        raise SystemExit(1) from None
    except RestoreGateBusyError:
        print(_RESTORE_GATE_BUSY, file=sys.stderr)
        raise SystemExit(1) from None
    print(json.dumps(dataclasses.asdict(summary), indent=2, default=str))
    if summary.ownerless_families:
        print(
            "Families without an owner: " + ", ".join(map(str, summary.ownerless_families)),
            file=sys.stderr,
        )
        print(
            "Make a member the owner: python -m app.cli assign-owner --family <id>. If nobody "
            "qualifies, save its data (python -m app.cli archive --family <id> --out <file>) or "
            "run python -m app.cli erase --scope family --family <id> --reason <reason>.",
            file=sys.stderr,
        )


_REGIONAL_DROP_AND_RERUN = "Drop the target database, recreate it empty, and run the command again."
# Refusals raised before anything is written to the target.
_REGIONAL_BEFORE_WRITE = frozenset(
    {
        "drill_needs_fs_scratch",
        "postgresql_required",
        "no_set",
        "set_not_found",
        "set_from_future",
        "manifest_invalid",
        "target_not_empty",
        "custody_key_invalid",
        "custody_open_failed",
    }
)


async def _verify_restored_families() -> tuple[int, int, list[str]]:
    """Every live family's DEK unwraps under the current master key and its readable export
    builds (``export_family`` opens the audited boundary), or on ``tno_v3`` its ``pub_vault``
    authenticity tags verify under the current seal key. Returns (verified, being erased,
    failures as ``"<family id> (<error class>)"``) — ids and classes only."""
    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3, verify_pub_vault_mac
    from app.security.envelope import SLOT_PRIVATE, SLOT_STANDARD

    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(
                    Family.id,
                    Family.erasure_requested_at,
                    FamilyKey.id,
                    FamilyKey.custody_mode,
                    FamilyKey.key_epoch,
                    FamilyKey.pub_vault,
                    FamilyKey.pub_vault_sig,
                    FamilyKey.pub_vault_private,
                    FamilyKey.pub_vault_private_sig,
                )
                .outerjoin(FamilyKey, FamilyKey.family_id == Family.id)
                .order_by(Family.id)
            )
        ).all()
    verified = erasing_count = 0
    failures: list[str] = []
    for (
        family_id,
        erasing,
        key_id,
        custody_mode,
        key_epoch,
        pub_vault,
        pub_vault_sig,
        pub_vault_private,
        pub_vault_private_sig,
    ) in rows:
        if erasing is not None:
            erasing_count += 1  # its key is gone by design; the sweep finishes it
            continue
        if key_id is None:
            failures.append(f"{family_id} (family_key_missing)")
            continue
        try:
            if custody_mode == CUSTODY_TNO_V3:
                if pub_vault is None:
                    raise PermissionError("missing pub_vault")
                await verify_pub_vault_mac(
                    family_id,
                    key_epoch=int(key_epoch or 1),
                    slot=SLOT_STANDARD,
                    pub_vault=pub_vault,
                    stored_sig=pub_vault_sig,
                )
                if pub_vault_private is not None:
                    await verify_pub_vault_mac(
                        family_id,
                        key_epoch=int(key_epoch or 1),
                        slot=SLOT_PRIVATE,
                        pub_vault=pub_vault_private,
                        stored_sig=pub_vault_private_sig,
                    )
            else:
                async with SessionLocal() as session:
                    await export_family(session, family_id, _OPERATOR, fmt="json")
                    await session.commit()
        except Exception as exc:
            if type(exc).__name__ == "KMSBusy":
                raise
            failures.append(f"{family_id} ({type(exc).__name__})")
            continue
        verified += 1
    return verified, erasing_count, failures


async def _run_regional_restore(
    args: argparse.Namespace, private_pem: bytes, started: float
) -> tuple[str, list[str]]:
    """The restore steps, one path for a restore and for the drill."""
    import time

    import app.db as _db
    from app.backup import regional
    from app.backup import regional_restore as rr
    from app.backup.regional_crypto import open_key
    from app.config import get_settings
    from app.services.admin_sessions import invalidate_restored_operator_auth_locked
    from app.services.blobstore import BlobStore, FsBlobStore
    from app.services.erasure.ledger import ledger_store
    from app.services.erasure.restore import recovery_scope
    from app.services.recovery.registry import invalidate_restored_authority

    settings = get_settings()
    stores: dict[str, BlobStore]
    if args.verify_only:
        # The drill writes files only into the scratch directory, never production storage,
        # and never mails (an erasure replay can send a completion notice).
        if settings.blob_backend != "fs" or not settings.blob_fs_root:
            raise rr.RegionalRestoreError("drill_needs_fs_scratch")
        settings.email_backend = "console"
        settings.blob_s3_bucket = ""
        scratch = FsBlobStore(settings.blob_fs_root)
        stores = {"fs": scratch, "s3": scratch, regional.LEDGER: ledger_store()}
    else:
        stores = regional._source_stores()
    now = datetime.datetime.now(datetime.UTC)
    bucket = regional.S3Bucket.from_settings(settings)
    # 1. The newest complete, unexpired set (or --set).
    header = await asyncio.to_thread(rr.pick_set, bucket, args.set_id, now)
    print(
        f"regional restore: set {header['set_id']} created {header['created_at']}",
        file=sys.stderr,
    )
    # 2. Only into an empty database: nothing to overwrite, nothing to resume.
    if not await rr.target_is_empty(_db.engine):
        raise rr.RegionalRestoreError("target_not_empty")
    if _db.engine.dialect.name != "postgresql":
        raise rr.RegionalRestoreError("postgresql_required")
    # 3. Dump → PostgreSQL 16 pg_restore, then this code's migrations.
    dump = header["dump"]
    data_key = open_key(private_pem, base64.b64decode(dump["sealed_key"]))
    await asyncio.to_thread(
        rr.pg_restore,
        lambda sink: rr.stream_dump(bucket, dump, data_key, sink),
        settings.database_url,
        settings.db_ssl,
    )
    # The core's chain, then each loaded extension's (a dump holds both).
    await asyncio.to_thread(_migrate)
    await _db.engine.dispose()  # connections opened on the empty database
    async with recovery_scope():
        # 5. Revoke restored operator authority (invalidate-operator-auth --after-db-restore),
        # then every other restored grant through the registry (and every token_version).
        async with SessionLocal() as session:
            operators = await invalidate_restored_operator_auth_locked(session, now=now)
        async with SessionLocal() as session:
            invalidated = await invalidate_restored_authority(session)
            await session.commit()
        # 4a. The set's erasure ledger, beside anything newer the store already holds.
        ledger = await rr.copy_blobs(bucket, header, private_pem, {}, stores, ledger=True)
        # 6. Reapply every recorded erasure (marks each family pending, then replays).
        replay = await _replay_erasures(restored_database=True)
        if replay is None:
            raise rr.RegionalRestoreError("replay_incomplete")
        # 4b. The files the rows still name after the replay.
        async with _db.engine.connect() as conn:
            refs = await rr.restored_file_refs(conn)
        files = await rr.copy_blobs(bucket, header, private_pem, refs, stores, ledger=False)
        async with SessionLocal() as session:
            await secops_cli.mark_after_restore(session, datetime.datetime.now(datetime.UTC))
    # 7. Every family readable under the current master key.
    families, erasing, failures = await _verify_restored_families()
    created = datetime.datetime.fromisoformat(header["created_at"])
    line = rr.summary_line(
        verify_only=args.verify_only,
        header=header,
        values={
            "set_age_hours": round((now - created).total_seconds() / 3600, 1),
            "seconds": round(time.monotonic() - started),
            "families_verified": families,
            "files_copied": files.copied,
            "files_present": files.present,
            "files_not_restored": files.unreferenced,
            "files_missing_at_capture": header["counts"]["missing"],
            "ledger_copied": ledger.copied,
            "grants_invalidated": sum(invalidated.values()),
            "operators_invalidated": operators,
            "families_being_erased": erasing,
            "ownerless_families": [str(f) for f in replay.ownerless_families],
            "families_failed": len(failures),
        },
    )
    return line, failures


@_drain_security_emails
async def _regional_restore(args: argparse.Namespace) -> None:
    import time

    from app.backup.regional import RegionalBackupError
    from app.backup.regional_crypto import RegionalCryptoError
    from app.backup.regional_restore import RegionalRestoreError
    from app.services.erasure.restore import RestoreGateBusyError, SQLiteRecoveryRefusedError
    from app.services.recovery.registry import RegistryDriftError

    started = time.monotonic()
    try:
        with open(args.custody_key, "rb") as fh:
            private_pem = fh.read()
    except OSError:
        print("error: the custody key file cannot be read", file=sys.stderr)
        raise SystemExit(2) from None
    try:
        line, failures = await _run_regional_restore(args, private_pem, started)
    except (RegionalRestoreError, RegionalBackupError, RegionalCryptoError) as exc:
        print(f"error: regional restore failed ({exc.code})", file=sys.stderr)
        if exc.code not in _REGIONAL_BEFORE_WRITE:
            print(_REGIONAL_DROP_AND_RERUN, file=sys.stderr)
        raise SystemExit(1) from None
    except RegistryDriftError as exc:
        print("error: unclassified restored authority: " + ", ".join(exc.items), file=sys.stderr)
        raise SystemExit(1) from None
    except SQLiteRecoveryRefusedError:
        print(f"error: {SQLiteRecoveryRefusedError.message}", file=sys.stderr)
        raise SystemExit(1) from None
    except RestoreGateBusyError:
        print(_RESTORE_GATE_BUSY, file=sys.stderr)
        raise SystemExit(1) from None
    except Exception as exc:  # noqa: BLE001 — driver text can quote rows or parameters
        if type(exc).__name__ == "KMSBusy":
            raise
        print(f"error: {type(exc).__name__}: regional restore failed", file=sys.stderr)
        print(_REGIONAL_DROP_AND_RERUN, file=sys.stderr)
        raise SystemExit(1) from None
    print(line)
    if failures:
        # The restore itself completed: rerunning it would not change these families.
        print(
            "error: the restore completed, but these families failed verification: "
            + ", ".join(failures),
            file=sys.stderr,
        )
        raise SystemExit(1)


@_drain_security_emails
async def _erase_closed_accounts(args: argparse.Namespace) -> None:
    """Queue audited legacy closures; administrative deactivation is not consent to erase."""
    await _extension_guard()
    from app.models.audit import AuditAction, AuditLog
    from app.models.erasure import ErasureRequest
    from app.services.erasure.login import LoginErasurePendingError, erase_login

    async def eligible(user: User) -> bool:
        return not user.is_active and bool(
            await session.scalar(
                select(
                    select(AuditLog.id)
                    .where(
                        AuditLog.action == AuditAction.account_close,
                        AuditLog.actor_id == str(user.id),
                    )
                    .exists()
                    & ~select(ErasureRequest.id)
                    .where(ErasureRequest.target_user_id == user.id)
                    .exists()
                )
            )
        )

    async with SessionLocal() as session:
        users = list(
            await session.scalars(
                select(User)
                .where(
                    User.is_active.is_(False),
                    ~select(ErasureRequest.id)
                    .where(ErasureRequest.target_user_id == User.id)
                    .exists(),
                )
                .order_by(User.id)
            )
        )
        closed = set(
            await session.scalars(
                select(AuditLog.actor_id).where(
                    AuditLog.action == AuditAction.account_close,
                    AuditLog.actor_id.in_([str(user.id) for user in users]),
                )
            )
        )
        targets = [user.id for user in users if str(user.id) in closed]
    ownerless: set[str] = set()
    if not args.dry_run:
        # Each login has its own transaction, so the next target's family locks
        # cannot follow a previous target's user-row lock or mutation.
        queued = []
        for user_id in targets:
            async with SessionLocal() as session:
                user = await session.get(User, user_id)
                if user is None:
                    continue
                try:
                    parent, _, _ = await erase_login(
                        session,
                        user,
                        via="operator",
                        actor_id="cli",
                        reason="legacy account closure",
                        eligible=eligible,
                    )
                except (LookupError, LoginErasurePendingError):
                    continue
                await session.commit()
                queued.append(user_id)
                ownerless.update(parent.options.get("ownerless_families", []))
        targets = queued
    print(
        json.dumps(
            {
                "count": len(targets),
                "ids": [str(user_id) for user_id in targets],
                "ownerless_families": sorted(ownerless),
            }
        )
    )


@_drain_security_emails
async def _erase(args: argparse.Namespace) -> None:
    await _extension_guard()
    from contextlib import AsyncExitStack

    from app.audit.log import AuditDetails, record_audit
    from app.models.audit import ActorType, AuditAction
    from app.security.locks import acquire_family_crypto_lock
    from app.services.erasure.cut import (
        MembershipChangedError,
        SharedChoiceError,
        auto_promote_owner,
        cut_family,
        cut_person,
        has_active_successor,
        validate_shared_choice,
        validate_successor,
    )
    from app.services.erasure.engine import has_due_erasure_work, run_due_erasures
    from app.services.erasure.login import LoginErasurePendingError, erase_login
    from app.services.erasure.outbox import run_due_side_effects
    from app.services.erasure.preparation import prepare_erasure
    from app.services.units import has_surviving_owner

    reason = args.reason.strip()
    valid_target = (
        (args.scope == "family" and args.family and not args.member and not args.email)
        or (args.scope == "person" and args.member and not args.email)
        or (args.scope == "login" and args.email and not args.family and not args.member)
    )
    if (
        not valid_target
        or not reason
        or len(reason) > 196
        or (args.new_owner is not None and args.scope != "person")
    ):
        print(
            "error: erase requires --family for family, --member for person, "
            "or --email for login, and a reason of 1–196 characters",
            file=sys.stderr,
        )
        raise SystemExit(2)
    actor_id = "cli"
    try:
        async with SessionLocal() as session, AsyncExitStack() as preparation_stack:
            if args.scope == "login":
                user = await session.scalar(
                    select(User).where(User.email == args.email.lower().strip())
                )
                if user is None:
                    raise LookupError("target not found")
                req, _, _ = await erase_login(
                    session, user, via="operator", actor_id=actor_id, reason=reason
                )
            else:
                if args.scope == "person":
                    family_id = await session.scalar(
                        select(FamilyMember.family_id).where(
                            FamilyMember.id == uuid.UUID(args.member)
                        )
                    )
                    if family_id is None or (args.family and family_id != uuid.UUID(args.family)):
                        raise LookupError("target not found")
                else:
                    family_id = uuid.UUID(args.family)
                await preparation_stack.enter_async_context(
                    prepare_erasure(session, family_ids=[family_id])
                )
                await acquire_family_crypto_lock(session, family_id, blocking=True)
                family = (
                    await session.execute(
                        select(Family).where(Family.id == family_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if family is None or family.erasure_requested_at is not None:
                    raise LookupError("target not found")
                if args.scope == "family":
                    req = (
                        await cut_family(
                            session,
                            family_id,
                            requested_by=None,
                            via="operator",
                            actor_id=actor_id,
                        )
                    ).request
                else:
                    # Match leave's lock order and validate the claimed login before detaching it.
                    memberships = list(
                        (
                            await session.execute(
                                select(Membership)
                                .where(
                                    Membership.family_id == family_id,
                                    ~pending_login_erasure(Membership.user_id),
                                )
                                .order_by(Membership.id)
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            )
                        ).scalars()
                    )
                    member = (
                        await session.execute(
                            select(FamilyMember)
                            .where(
                                FamilyMember.id == uuid.UUID(args.member),
                                FamilyMember.family_id == family_id,
                            )
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).scalar_one_or_none()
                    if member is None or member.erasure_requested_at is not None:
                        raise LookupError("target not found")
                    new_owner = uuid.UUID(args.new_owner) if args.new_owner else None
                    if member.user_id is not None:
                        if not any(m.user_id == member.user_id for m in memberships):
                            raise LookupError("target not found")
                        active_successor = await has_active_successor(
                            session, memberships, member.user_id
                        )
                        validate_shared_choice(
                            memberships,
                            member.user_id,
                            ("nothing", new_owner),
                            surviving_owner=await has_surviving_owner(
                                session, family_id, member.user_id
                            ),
                            require_successor=active_successor,
                        )
                        await validate_successor(session, new_owner, family_id=family_id)
                        if not active_successor and new_owner is None:
                            await auto_promote_owner(
                                session,
                                memberships,
                                member.user_id,
                                actor_id=actor_id,
                                reason="auto-promoted on owner person erasure",
                            )
                    elif new_owner is not None:
                        raise SharedChoiceError("invalid_successor")
                    person_request = await cut_person(
                        session,
                        family_id,
                        member_id=uuid.UUID(args.member),
                        stays="nothing",
                        new_owner_user_id=new_owner,
                        via="operator",
                        actor_id=actor_id,
                    )
                    assert person_request is not None  # noqa: S101 — member-addressed cut
                    req = person_request
                    if (
                        await session.scalar(
                            select(Membership.id)
                            .where(
                                Membership.family_id == family_id,
                                Membership.role == Role.owner,
                                ~pending_login_erasure(Membership.user_id),
                            )
                            .limit(1)
                        )
                        is None
                    ):
                        req.options = {**req.options, "ownerless_families": [str(family_id)]}
            if args.scope != "login":
                ownerless = req.options.get("ownerless_families", [])
                await record_audit(
                    session,
                    actor_type=ActorType.admin,
                    actor_id=actor_id,
                    action=AuditAction.admin_erasure,
                    resource=f"erasure:{req.id}",
                    details=AuditDetails(
                        related_ids=tuple(uuid.UUID(value) for value in ownerless)
                    ),
                )
            request_id = req.id
            await session.commit()
    except LoginErasurePendingError:
        print("error: erasure already requested", file=sys.stderr)
        raise SystemExit(2) from None
    except SharedChoiceError as exc:
        message = {
            "sole_login": "sole login: use --scope family --family <family id>",
            "new_owner_required": "last owner: --new-owner <user id> is required",
            "invalid_successor": "--new-owner must name another login in this family",
            "successor_unverified": (
                "That person needs to verify their email address before they can become an owner."
            ),
            "owner_only": "--new-owner is allowed only when erasing an owner's person",
        }[exc.code]
        print(f"error: {message}", file=sys.stderr)
        raise SystemExit(2) from None
    except (LookupError, ValueError, MembershipChangedError):
        print(
            "error: erasure target unavailable or invalid; check the scope and ids", file=sys.stderr
        )
        raise SystemExit(2) from None

    due_work = False
    for _ in range(ERASURE_DRAIN_MAX_ITERATIONS):
        completed = await run_due_erasures()
        effects_completed = await run_due_side_effects()
        async with SessionLocal() as session:
            requests = list(
                (
                    await session.execute(
                        select(ErasureRequest).where(
                            (ErasureRequest.id == request_id)
                            | (ErasureRequest.parent_id == request_id)
                        )
                    )
                ).scalars()
            )
            parent = next(row for row in requests if row.id == request_id)
            # A login is rescheduled while its children run. Once ready, drain it
            # immediately without advancing any failed request's retry clock.
            ready_parent = (
                parent.scope == "login"
                and parent.status == "accepted"
                and all(row.status == "completed" for row in requests if row.id != request_id)
            )
            if ready_parent:
                parent.next_attempt_at = datetime.datetime.now(datetime.UTC)
                await session.commit()
            due_work = await has_due_erasure_work(session)
        if not completed and not effects_completed and not due_work:
            break
    else:
        if due_work:
            print("error: erasure drain iteration limit reached; due work remains", file=sys.stderr)
    async with SessionLocal() as session:
        requests = list(
            (
                await session.execute(
                    select(ErasureRequest).where(
                        (ErasureRequest.id == request_id) | (ErasureRequest.parent_id == request_id)
                    )
                )
            ).scalars()
        )
        effects = list(
            (
                await session.execute(
                    select(ErasureSideEffect).where(
                        ErasureSideEffect.request_id.in_([row.id for row in requests]),
                        ErasureSideEffect.completed_at.is_(None),
                    )
                )
            ).scalars()
        )
        counts: dict[str, int] = {}
        for row in requests:
            for table, count in row.counts.items():
                counts[table] = counts.get(table, 0) + count
        pending = sum(row.status != "completed" for row in requests)
    print(
        json.dumps(
            {
                "request_id": str(request_id),
                "counts": counts,
                "pending_requests": pending,
                "pending_side_effects": len(effects),
                "ownerless_families": parent.options.get("ownerless_families", []),
            },
            indent=2,
        )
    )
    if pending or effects or due_work:
        raise SystemExit(1)


async def _operator_tno_bundle(
    session: AsyncSession, family_id: uuid.UUID, recovery_code: str | None, *, what: str
) -> Any:
    """The family's keys for an operator read of a ``tno_v3`` family, from its recovery phrase.

    The server holds no key for such a family, so an operator export or archive needs the
    phrase; without it the command stops with a plain message (exit 2) before any read. None
    for every other family (and a demo-only one), which opens through the server-held key.
    """
    from app.backup.archive import _unwrap_v3_recovery_sync
    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3, _is_demo_only_family

    key_row = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
    if (
        key_row is None
        or key_row.custody_mode != CUSTODY_TNO_V3
        or await _is_demo_only_family(session, family_id)
    ):
        return None
    if not recovery_code:
        print(
            f"error: --recovery-code is required to build {what} for a "
            "Zero-Standing-Key (tno_v3) family.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if not key_row.recovery_wrapped_dek:
        print(
            f"error: family has no recovery-wrapped key; cannot build {what}.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    try:
        return await asyncio.to_thread(
            _unwrap_v3_recovery_sync,
            family_id,
            recovery_code,
            key_row.recovery_salt or b"",
            key_row.recovery_wrapped_dek,
            {
                "key_epoch": key_row.key_epoch,
                "pub_vault": key_row.pub_vault,
                "pub_vault_private": key_row.pub_vault_private,
            },
        )
    except Exception:  # noqa: BLE001 — never echo phrase or crypto internals
        print("error: invalid recovery phrase.", file=sys.stderr)
        raise SystemExit(2) from None


async def _archive(args: argparse.Namespace) -> None:
    from app.security.grant_context import with_vault_bundle

    family_id = uuid.UUID(args.family)
    async with SessionLocal() as session:
        bundle = await _operator_tno_bundle(
            session,
            family_id,
            getattr(args, "recovery_code", None),
            what="a portable archive",
        )
        try:
            with contextlib.ExitStack() as stack:
                if bundle is not None:
                    stack.enter_context(with_vault_bundle(bundle))
                spool, filename = await build_portable_archive(
                    session,
                    family_id,
                    _OPERATOR,
                    export_actor=PolicyActor(None, export_mode="operator"),
                )
                await session.commit()
        finally:
            if bundle is not None:
                bundle.zeroize()
    out = args.out or filename
    size = _write_spool(spool, out)
    print(f"wrote {out} ({size} bytes)", file=sys.stderr)


async def _import_archive(args: argparse.Namespace) -> None:
    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3, _is_demo_only_family
    from app.tasks import InlineDispatcher, commit_and_run_followups

    family_id = uuid.UUID(args.family)
    async with SessionLocal() as session:
        # The server keeps no key for a tno_v3 family, so it cannot write into one. Say
        # so plainly instead of failing deep in the import as a key-service error.
        custody = await session.scalar(
            select(FamilyKey.custody_mode).where(FamilyKey.family_id == family_id)
        )
        if custody == CUSTODY_TNO_V3 and not await _is_demo_only_family(session, family_id):
            print(
                "error: this family keeps no server key (Zero-Standing-Key, tno_v3), so "
                "the CLI cannot import into it. Import the archive from Your data in the "
                "web app instead.",
                file=sys.stderr,
            )
            raise SystemExit(2)
    with open(getattr(args, "in"), "rb") as fh:
        async with SessionLocal() as session:
            # People the archive creates spend a REAL login's daily allowance; an
            # archive that creates people is refused without --actor-email.
            actor_user_id = None
            if args.actor_email:
                actor_user_id = await session.scalar(
                    select(User.id).where(
                        User.email == args.actor_email.lower().strip(), User.is_active.is_(True)
                    )
                )
                if actor_user_id is None:
                    raise SystemExit("--actor-email does not name an active login")
            # No worker here: drain scans in fresh sessions after the import commits (an
            # unreachable scanner leaves it pending for the worker's sweep).
            outcome = await import_portable_archive(
                session,
                family_id,
                fh,
                _OPERATOR,
                dispatcher=InlineDispatcher(),
                actor_user_id=actor_user_id,
            )
            await commit_and_run_followups(session)
    print(json.dumps(outcome.counts, indent=2))


async def _grant_admin(args: argparse.Namespace) -> None:
    """The legacy patient ``is_superuser`` flag. No route reads it any more: the operator
    console has its own accounts (``create-admin``), and the message says so."""
    email = args.email.strip().lower()
    async with SessionLocal() as session:
        user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if user is None:
            print(f"no user with email {email}", file=sys.stderr)
            return
        user.is_superuser = not args.revoke
        await session.commit()
    verb = "cleared" if args.revoke else "set"
    print(
        f"{verb} the legacy is_superuser flag for {email}. It grants no access: the operator "
        "console uses its own accounts (create-admin).",
        file=sys.stderr,
    )


async def _backfill_shared_parents(args: argparse.Namespace) -> None:
    """Repair full siblings that lack shared parent edges (data created before the
    maintenance existed, or via raw seeds). Idempotent; safe to re-run."""
    from app.models.relationship import MemberRelationship, RelationType
    from app.services.tree import EdgeGuard, ParentEdge, closure_parent_edges

    async with SessionLocal() as session:
        stmt = select(MemberRelationship)
        if args.family:
            stmt = stmt.where(MemberRelationship.family_id == uuid.UUID(args.family))
        rels = list((await session.execute(stmt)).scalars())
        by_family: dict[uuid.UUID, list[MemberRelationship]] = {}
        for r in rels:
            by_family.setdefault(r.family_id, []).append(r)

        total = 0
        for fid, frels in by_family.items():
            guard = EdgeGuard(frels)
            added = [e for e in closure_parent_edges(frels) if guard.add(ParentEdge(*e)) is None]
            for parent_id, child_id in added:
                session.add(
                    MemberRelationship(
                        family_id=fid,
                        from_member_id=parent_id,
                        to_member_id=child_id,
                        relation_type=RelationType.parent,
                    )
                )
            if added:
                print(f"family {fid}: +{len(added)} shared-parent edge(s)", file=sys.stderr)
            total += len(added)
        await session.commit()
    print(f"backfilled {total} shared-parent edge(s)", file=sys.stderr)


async def _import_food(args: argparse.Namespace) -> None:
    """Bulk-import an Open Food Facts / USDA dump into the local food catalog, so
    search + barcode lookup never call an external API. Updates the admin status row."""
    import datetime

    from app.services.catalog_releases import release_of
    from app.services.food_import import (
        import_food_dump,
        parse_off,
        parse_usda,
        resolve_records,
        set_source_status,
    )

    source = args.source
    records = resolve_records(source, args.file)
    parser = parse_off if source == "off" else parse_usda

    async with SessionLocal() as session:
        await set_source_status(
            session, source, status="running", running_progress=0, last_error=None
        )
        await session.commit()
    try:
        async with SessionLocal() as session:
            result = await import_food_dump(
                session,
                source=source,
                records=records,
                parser=parser,
                max_items=args.max,
                require_nutrition=not args.allow_no_nutrition,
                track_status=True,
            )
        async with SessionLocal() as session:
            now = datetime.datetime.now(tz=datetime.UTC)
            await set_source_status(
                session,
                source,
                status="ok",
                running_progress=0,
                last_import_at=now,
                imported_release=release_of(source, [args.file], today=now.date()),
                last_import_seen=result["seen"],
                last_import_imported=result["imported"],
                last_import_skipped=result["skipped"],
                last_error=None,
            )
            await session.commit()
        print(f"{source}: {result}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 — record the failure for the admin panel
        async with SessionLocal() as session:
            await set_source_status(session, source, status="error", last_error=str(exc)[:500])
            await session.commit()
        raise


async def _import_code(args: argparse.Namespace) -> None:
    """Bulk-import a medical code system (ICD-10-CM codes file / SNOMED RF2 Description
    file) into the local catalog so the coded-condition picker searches it locally.
    Updates the admin status row."""
    import datetime

    from app.services.catalog_releases import release_of
    from app.services.code_import import (
        import_code_dump,
        resolve_lines,
        set_code_status,
    )

    system = args.system
    async with SessionLocal() as session:
        await set_code_status(
            session, system, status="running", running_progress=0, last_error=None
        )
        await session.commit()
    try:
        async with SessionLocal() as session:
            result = await import_code_dump(
                session,
                system=system,
                lines=resolve_lines(args.file, system),
                max_items=args.max,
                track_status=True,
            )
        async with SessionLocal() as session:
            now = datetime.datetime.now(tz=datetime.UTC)
            await set_code_status(
                session,
                system,
                status="ok",
                running_progress=0,
                last_import_at=now,
                imported_release=release_of(system, [args.file], today=now.date()),
                last_import_seen=result["seen"],
                last_import_imported=result["imported"],
                last_import_skipped=result["skipped"],
                last_error=None,
            )
            await session.commit()
        print(f"{system}: {result}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 — record the failure for the admin panel
        async with SessionLocal() as session:
            await set_code_status(session, system, status="error", last_error=str(exc)[:500])
            await session.commit()
        raise


async def _import_dsld(args: argparse.Namespace) -> None:
    """Bulk-import a NIH DSLD supplement dump into the catalog (operator-provided)."""
    import datetime

    from app.services.supplement_import import (
        import_dsld_dump,
        resolve_dsld_records,
        set_supplement_source_status,
    )

    async with SessionLocal() as session:
        await set_supplement_source_status(
            session, "dsld", status="running", running_progress=0, last_error=None
        )
        await session.commit()
    try:
        async with SessionLocal() as session:
            result = await import_dsld_dump(
                session,
                records=resolve_dsld_records(args.file),
                max_items=args.max,
                track_status=True,
            )
        async with SessionLocal() as session:
            await set_supplement_source_status(
                session,
                "dsld",
                status="ok",
                running_progress=0,
                last_import_at=datetime.datetime.now(tz=datetime.UTC),
                last_import_seen=result["seen"],
                last_import_imported=result["imported"],
                last_import_skipped=result["skipped"],
                last_error=None,
            )
            await session.commit()
        print(f"dsld: {result}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 — record the failure for the admin panel
        async with SessionLocal() as session:
            await set_supplement_source_status(
                session, "dsld", status="error", last_error=str(exc)[:500]
            )
            await session.commit()
        raise


async def _reindex(args: argparse.Namespace) -> None:
    """(Re)build a family's RAG vector store. ``--full`` re-embeds every processable
    record/document (use after changing the embedding model); otherwise incremental."""
    from app.rag.indexer import reindex_family

    async with SessionLocal() as session:
        count = await reindex_family(session, uuid.UUID(args.family), full=args.full)
        await session.commit()
    print(json.dumps({"family": args.family, "full": args.full, "chunks": count}, indent=2))


async def _compact(args: argparse.Namespace) -> None:
    """Pack device/health_app readings older than the watermark into encrypted day-chunks
    now — pace historical backfill on an existing
    deployment instead of waiting for the nightly cron. Respects DM_MEASUREMENT_COMPACTION
    unless ``--mode`` overrides it. Processes up to the per-run group cap per family; re-run
    to continue."""
    import datetime as _dt

    from app.config import get_settings
    from app.services.measurement_compaction import compact_family, families_with_compaction_work

    mode = args.mode or get_settings().measurement_compaction
    if mode not in ("shadow", "on"):
        print("compaction is off — set DM_MEASUREMENT_COMPACTION=shadow|on, or pass --mode")
        return
    now = _dt.datetime.now(tz=_dt.UTC)
    async with SessionLocal() as session:
        if args.family:
            family_ids = [uuid.UUID(args.family)]
        else:
            family_ids = await families_with_compaction_work(session, now)
    results = []
    for fid in family_ids:
        async with SessionLocal() as session:
            stats = await compact_family(session, fid, mode=mode, now=now)
            await session.commit()
        results.append(
            {
                "family": str(fid),
                "groups": stats.groups,
                "rows_packed": stats.rows_packed,
                "chunks_written": stats.chunks_written,
            }
        )
    print(json.dumps({"mode": mode, "families": len(family_ids), "results": results}, indent=2))


def _sleep_batch_size(value: str) -> int:
    size = int(value)
    if not 1 <= size <= 500:
        raise argparse.ArgumentTypeError("batch size must be between 1 and 500")
    return size


async def _backfill_sleep_semantics(args: argparse.Namespace) -> None:
    from app.services.sleep_semantics_repair import (
        REPAIR_PRINCIPAL,
        backfill_sleep_semantics,
        sleep_repair_families,
    )

    after = None
    while True:
        if args.family is not None:
            families = [args.family]
        else:
            async with SessionLocal() as discovery:
                families = await sleep_repair_families(discovery, after=after)
        if not families:
            return
        after = families[-1]
        for fid in families:
            try:
                async with SessionLocal() as session:
                    result = await backfill_sleep_semantics(
                        session,
                        fid,
                        REPAIR_PRINCIPAL,
                        batch_size=args.batch_size,
                        resume_paused=args.family is not None,
                    )
                print(json.dumps(result))
            except Exception:  # noqa: BLE001 — operational output contains ids only
                print(json.dumps({"family": str(fid), "error": "sleep_semantics_repair_failed"}))
        if args.family is not None:
            return


async def _backfill_rollups(args: argparse.Namespace) -> None:
    """Rebuild the per-bucket measurement rollup cache.

    Needed for any family whose readings were written outside the normal write path —
    a backup restore, an archive import, a bulk demo seed — and after a payload-version
    bump. Until it runs, ``GET /measurements/daily`` honestly reports the cache
    incomplete and the clients stay on raw readings, so this repairs a slow chart, never
    a wrong one.

    Resumable: it commits per window and records how far it got, so an interrupted run
    continues with ``--since`` instead of starting again. Paced so a decade-scale family
    doesn't saturate the database.
    """
    import datetime as _dt

    from app.config import get_settings
    from app.services.measurement import backfill_rollups, families_needing_rollups

    settings = get_settings()
    async with SessionLocal() as session:
        if args.family:
            family_ids = [uuid.UUID(args.family)]
        else:
            family_ids = await families_needing_rollups(
                session, limit=args.max_families or settings.rollup_backfill_max_families
            )
    since = _dt.date.fromisoformat(args.since) if args.since else None
    pace = settings.rollup_backfill_pace_ms if args.pace_ms is None else args.pace_ms
    results = []
    for fid in family_ids:
        async with SessionLocal() as session:
            days = await backfill_rollups(
                session,
                fid,
                Principal.worker("rollup-backfill"),
                since=since,
                pace_ms=pace,
            )
            await session.commit()
        results.append({"family": str(fid), "days": days})
    print(json.dumps({"families": len(family_ids), "results": results}, indent=2))


def _canonical_batch_size(value: str) -> int:
    try:
        size = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("batch size must be between 1 and 500") from None
    if not 1 <= size <= 500:
        raise argparse.ArgumentTypeError("batch size must be between 1 and 500")
    return size


async def _backfill_measurement_canonical(args: argparse.Namespace) -> None:
    from app.services.measurement_canonical_repair import (
        backfill_measurement_canonical,
        canonical_repair_candidates,
    )

    after = None
    results = []
    while True:
        if args.family is not None:
            family_ids = [args.family]
        else:
            async with SessionLocal() as discovery:
                family_ids = await canonical_repair_candidates(discovery, after=after, limit=50)
        if not family_ids:
            break
        for fid in family_ids:
            async with SessionLocal() as session:
                results.append(
                    await backfill_measurement_canonical(
                        session,
                        fid,
                        _OPERATOR,
                        batch_size=args.batch_size,
                        resume_paused=args.family is not None,
                    )
                )
        if args.family is not None:
            break
        after = family_ids[-1]
    print(json.dumps({"families": len(results), "results": results}, indent=2))
    if any(
        result["phase"] != "complete"
        or result["busy"]
        or result["pending_rows"]
        or result["pending_chunks"]
        for result in results
    ):
        raise SystemExit(1)


def _catalog_batch_size(value: str) -> int:
    size = int(value)
    if not 1 <= size <= 200:
        raise argparse.ArgumentTypeError("batch size must be between 1 and 200")
    return size


async def _backfill_condition_catalog(args: argparse.Namespace) -> None:
    from app.realtime import publish_change
    from app.services.condition_catalog_repair import (
        catalog_repair_candidates,
        catalog_repair_counts,
        catalog_repair_inventory,
        repair_condition_catalog_batch,
    )

    failed = busy = 0
    if not args.status_only:
        after = None
        while True:
            if args.family is not None:
                ids = [args.family]
            else:
                async with SessionLocal() as discovery:
                    ids = await catalog_repair_candidates(discovery, after=after)
            if not ids:
                break
            for fid in ids:
                resume = args.family is not None
                try:
                    while True:
                        async with SessionLocal() as session:
                            batch = await repair_condition_catalog_batch(
                                session,
                                fid,
                                _OPERATOR,
                                batch_size=args.batch_size,
                                resume_paused=resume,
                                blocking=args.family is not None,
                            )
                        resume = False
                        if batch.changed:
                            for resource in ("records", "hubs"):
                                try:
                                    await publish_change(None, fid, resource)
                                except Exception:  # noqa: BLE001 — notification is best effort
                                    print(
                                        "warning: condition catalog refresh unavailable",
                                        file=sys.stderr,
                                    )
                        busy += batch.busy
                        if batch.phase in ("complete", "paused") or batch.busy or batch.missing:
                            break
                except Exception:  # noqa: BLE001 — safe incomplete output, no exception text
                    failed += 1
            if args.family is not None:
                break
            after = ids[-1]
    async with SessionLocal() as session:
        if args.family is not None:
            status = await catalog_repair_counts(session, args.family)
            output: dict[str, Any] = {"family": str(args.family), **status.model_dump()}
        else:
            output = dict(await catalog_repair_inventory(session))
    output.update(failed=failed, busy=bool(busy) if args.family is not None else busy)
    print(json.dumps(output, indent=2))
    if failed or busy or not output["counts_complete"]:
        raise SystemExit(1)
    if output["unresolved"]:
        raise SystemExit(2)


async def _ingest_mail(args: argparse.Namespace) -> None:
    """Homelab/testing entry point: feed one raw email into Email in (e.g. a Postfix pipe)."""
    import app.db as _db  # late: the test harness rebinds SessionLocal
    from app.config import get_settings
    from app.models.inbound_mail import InboundVia
    from app.services.inbound_mail.receive import ReceiveResult, receive_message

    cap = get_settings().inbound_max_mb * 1024 * 1024
    path = getattr(args, "in")
    if path:
        with open(path, "rb") as fh:
            raw = fh.read(cap + 1)
    else:
        raw = sys.stdin.buffer.read(cap + 1)
    if len(raw) > cap:
        result = ReceiveResult(dropped=1)
    else:
        async with _db.SessionLocal() as session:
            result = await receive_message(session, None, raw, [args.to], InboundVia.cli)
    print(f"accepted={result.accepted} duplicates={result.duplicates} dropped={result.dropped}")
    if result.dropped and not result.accepted:
        print(
            "nothing was stored — check DM_INBOUND_ADDRESS_DOMAIN, that the address is turned "
            "on, and the email_in flag",
            file=sys.stderr,
        )


REWRAP_MASTER_REFUSED = (
    "this installation holds zero-standing-key families or OPAQUE sign-ins, and DM_KHS_SEED is "
    "not set where the master key lives. Their sign-in keys, the server's signing key and the "
    "public vault key check derive from that seed, which defaults to DM_MASTER_KEY, so a new "
    "master key would lock every account out. Set DM_KHS_SEED to the CURRENT DM_MASTER_KEY "
    "(on the kms container under Compose), restart, check that you can sign in, then run this "
    "again. Nothing was changed."
)


async def _khs_seed_pinned(kms: Any) -> bool:
    """Whether the sign-in key seed survives the master key's swap: asked of the key service
    when it holds the key, else read from this process's own settings."""
    from app.config import get_settings
    from app.security.kms import ServiceKMS

    if isinstance(kms, ServiceKMS):
        return await kms.khs_seed_pinned_async()
    return bool(get_settings().khs_seed.get_secret_value().strip())


async def _holds_master_derived_keys(session: Any) -> bool:
    """True when swapping the master key would break keys derived from it (not wrapped by
    it): any zero-standing-key family, or any login with an OPAQUE record."""
    from sqlalchemy import select

    from app.models.family_key import FamilyKey
    from app.models.user import User
    from app.security.boundary import CUSTODY_TNO_V3

    family = await session.scalar(
        select(FamilyKey.family_id).where(FamilyKey.custody_mode == CUSTODY_TNO_V3).limit(1)
    )
    opaque = await session.scalar(select(User.id).where(User.opaque_record.is_not(None)).limit(1))
    return family is not None or opaque is not None


async def _rewrap_master(args: argparse.Namespace) -> None:
    """Rotate the KMS master key: re-wrap every family DEK (and stored TOTP secret) from
    the CURRENT master key to a new one. The DEK itself is unchanged, so no Tier-1 data is
    re-encrypted — this only touches the small wrapped-key blobs. Families commit separately;
    on failure retain BOTH keys and rerun with the same old configuration and --new-key.
    Completed families are verified and skipped. TOTP/address tokens commit together last.

    Stop ingress and workers first. Run while DM_MASTER_KEY is still the OLD key, then
    swap to the NEW key and restart only after the entire command succeeds."""
    from functools import partial

    from app.security.kms import LocalKMS, get_kms, master_key_from_string
    from app.security.rotation import SkippedCredentials, opens_wrap, rewrap_all
    from app.services.oauth_health import kms_credential_aad

    raw = args.new_key
    if raw.startswith("@"):  # read the key from a file rather than the argv/shell history
        with open(raw[1:], encoding="utf-8") as fh:
            raw = fh.read()
    from app.config import degenerate_master_key_problem
    from app.security.kms_preparation import OperatorPacer

    new_key = master_key_from_string(raw)
    # Startup refuses a degenerate key in every environment, so moving everything onto one
    # would leave a server that won't start. Refuse before touching anything.
    problem = degenerate_master_key_problem(new_key)
    if problem:
        print(f"error: the new key is refused. {problem}", file=sys.stderr)
        raise SystemExit(1)
    new_kms = LocalKMS(new_key)
    old_kms = get_kms()  # the currently-configured master key
    async with SessionLocal() as session:
        if await _holds_master_derived_keys(session) and not await _khs_seed_pinned(old_kms):
            print(f"error: {REWRAP_MASTER_REFUSED}", file=sys.stderr)
            raise SystemExit(1)
        await session.rollback()  # nothing is held while the key service is asked
        pacer = OperatorPacer()
        aad = kms_credential_aad(uuid.uuid4())
        probe = await pacer.call(partial(old_kms.wrap_async, os.urandom(32), aad=aad))
        if await opens_wrap(new_kms, probe, aad=aad):
            print("error: the new key is the current key. Nothing was changed.", file=sys.stderr)
            raise SystemExit(1)
        # A busy key service is waited out with no transaction or lock held, up to
        # the one-hour preparation deadline; only then does the command fail (exit 1).
        try:
            counts = await rewrap_all(
                session,
                old_kms,
                new_kms,
                pacer=pacer,
                accept_skipped=args.accept_skipped,
            )
        except SkippedCredentials as refused:
            print(
                "error: these open under neither the current key nor the new one: "
                f"{json.dumps(refused.counts)}. This run changed nothing. If an earlier run used "
                "another new key, run this again with that key. Otherwise run this again with "
                "--accept-skipped to leave them as they are.",
                file=sys.stderr,
            )
            raise SystemExit(1) from None
        await session.commit()  # Remaining TOTP/address-token transaction.
    print(json.dumps(counts, indent=2))
    print(
        "Done. Now set DM_MASTER_KEY to the new key and restart the app/worker.",
        file=sys.stderr,
    )


@_drain_security_emails
async def _rotate_dek(args: argparse.Namespace) -> None:
    """Rotate ONE family's DEK: mint a new DEK and re-encrypt every Tier-1/2 field under
    it. Heavy but all-or-nothing. Prints the NEW recovery phrase (the old one is now
    void). The family's RAG store is dropped — run `dossiermd reindex --family <id>`
    afterwards to rebuild it under the new key."""
    from app.security.kms import KMSBusy
    from app.security.kms_preparation import OperatorPacer
    from app.security.locks import backup_capture_lock
    from app.security.rotation import purge_rotation_blobs, rotate_family_dek

    pacer = OperatorPacer()
    # A running regional backup capture holds this lock: rotating now would delete the files
    # its snapshot lists. Held through the post-commit purge as well.
    async with backup_capture_lock(SessionLocal.kw["bind"]) as held:
        if not held:
            raise SystemExit("A regional backup capture is running; retry rotate-dek after it.")
        while True:
            refused: KMSBusy | None = None
            async with SessionLocal() as session:
                try:
                    phrase = await rotate_family_dek(session, uuid.UUID(args.family), _OPERATOR)
                    await session.commit()
                except KMSBusy as busy:
                    # Its KMS calls precede every write, so nothing was staged; the session
                    # (and its family lock) is gone before the wait below.
                    await session.rollback()
                    refused = busy
                else:
                    try:
                        # Shown before the clean-up, which can be slow or be killed: the old
                        # phrase is already void, and the new one is shown only here.
                        print(
                            json.dumps(
                                {"family": args.family, "new_recovery_phrase": phrase}, indent=2
                            ),
                            flush=True,
                        )
                        print(
                            "Deleting files under the old key. Leave the command running.",
                            file=sys.stderr,
                        )
                    finally:
                        # Only now that the new DEK + swapped blob refs are durably committed
                        # do we delete the superseded old-DEK blobs (fs backend). Before commit
                        # this would risk data loss. Their refs are only in this session, so a
                        # closed terminal must not skip it.
                        await purge_rotation_blobs(session)
            if refused is None:
                break
            await pacer.wait(refused)
    print(_RECOVERY_REISSUE_NOTICE, file=sys.stderr)


def _parse_utc_timestamp(raw: str) -> datetime:
    from datetime import UTC, datetime

    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


async def _revoke_active_tno_window(args: argparse.Namespace) -> None:
    """Incident-response command. It does NOT rotate any key.

    For every ``tno_v3`` family with ``key_unwrap`` audit activity in ``[--since, --until]``
    it revokes the API and AI-assistant tokens that carry a wrapped copy of the family's
    standard key, switches off emergency-access grants and deletes their sealed key shares,
    deletes the 72-hour recovery escrow, and writes a ``security_alert`` audit row with the
    reason ``rotation_required``. The family's keys and data are left exactly as they were:
    the operator never holds them, and there is no key rotation for this custody mode yet.
    """
    from datetime import UTC, datetime

    from app.security.rotation import flag_active_tno_window_for_rotation

    since = _parse_utc_timestamp(args.since)
    until = _parse_utc_timestamp(args.until) if args.until else datetime.now(UTC)
    if until < since:
        raise SystemExit("--until must be >= --since")
    async with SessionLocal() as session:
        flagged = await flag_active_tno_window_for_rotation(session, since=since, until=until)
        await session.commit()
    print(
        json.dumps(
            {
                "since": since.isoformat(),
                "until": until.isoformat(),
                "flagged_count": len(flagged),
                "flagged_families": [str(fid) for fid in flagged],
            },
            indent=2,
        )
    )
    print(
        "No key was rotated. Tokens, emergency-access key shares and recovery escrow of the "
        "listed families were revoked; their owners must set those up again.",
        file=sys.stderr,
    )


async def _rescan(args: argparse.Namespace) -> None:
    """Re-queue files stored ``not_scanned`` (they predate scanning, or none was configured)
    for a malware scan. They become ``pending`` — unservable until scanned — and the worker's
    ``scan_sweep`` picks them up within minutes."""
    from app.services.file_scan import ScanKind, queue_rescan_batch

    family_id = uuid.UUID(args.family) if args.family else None
    count = 0
    after: dict[ScanKind, uuid.UUID] = {}
    incomplete = False
    while True:
        async with SessionLocal() as session:
            batch = await queue_rescan_batch(session, family_id=family_id, after=after)
            await session.commit()
        count += len(batch.queued)
        incomplete |= batch.skipped
        after = batch.after
        if not batch.found:
            break
    result = {"family": args.family, "queued": count}
    if incomplete:
        result["complete"] = False
    print(json.dumps(result, indent=2))
    if incomplete:
        print("Some files were busy. Run rescan again to finish.", file=sys.stderr)
        raise SystemExit(2)


async def _repair_audit_log(args: argparse.Namespace) -> None:
    total = 0
    cursor = None
    complete = busy = False
    try:
        if args.status:
            async with SessionLocal() as session:
                state = await audit_repair.audit_repair_status(session)
            print(json.dumps(state))
            return
        for _ in range(args.max_batches):
            async with SessionLocal() as session:
                result = await audit_repair.repair_audit_batch(session, batch_size=args.batch_size)
            total += result.processed
            cursor, complete, busy = result.cursor, result.complete, result.busy
            if busy or complete:
                break
    except Exception:
        print(json.dumps({"status": "failed", "processed": total}))
        raise SystemExit(1) from None
    print(
        json.dumps(
            {
                "status": "busy" if busy else "complete" if complete else "progress",
                "processed": total,
                "cursor": str(cursor) if cursor is not None else None,
                "complete": complete,
                "busy": busy,
            }
        )
    )
    if busy:
        raise SystemExit(2)


async def _create_canary(args: argparse.Namespace) -> None:
    """Create a canary unit: a tripwire for bulk key theft. Only the key service
    (DM_KMS_BACKEND=service) can watch for it, because with `local` an attacker holds the
    master key and never needs to ask for an unwrap."""
    from app.services.canary import create_canary_unit

    async with SessionLocal() as session:
        family = await create_canary_unit(session, name=args.name)
        await session.commit()
    print(json.dumps({"canary_family_id": str(family.id)}, indent=2))
    print(
        "Add this id to DM_KMS_CANARY_FAMILIES on the kms component (comma-separated), then "
        "restart it. Keep the list secret: anyone who reads it knows which units to skip.",
        file=sys.stderr,
    )


def _gen_key(_args: argparse.Namespace) -> None:
    print(base64.b64encode(os.urandom(32)).decode())


def _authority_batch_size(value: str) -> int:
    size = int(value)
    if not 1 <= size <= 500:
        raise argparse.ArgumentTypeError("batch size must be between 1 and 500")
    return size


async def _repair_authority(args: argparse.Namespace) -> None:
    from app.services.authority_repair import repair_authority

    result = await repair_authority(phase=args.phase, batch_size=args.batch_size)
    print(
        json.dumps(
            {key: result[key] for key in ("state", "stage", "scanned", "invalidated", "busy")},
            sort_keys=True,
        )
    )
    if result["state"] != "complete" or result["busy"]:
        raise SystemExit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dossiermd")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("gen-key", help="print a new 32-byte KMS master key (base64)")
    sub.add_parser(
        "migrate",
        help="bring the schema to head: the core's migrations, then each loaded extension's",
    )

    repair = sub.add_parser("repair-audit-log", help="resume bounded legacy audit minimization")
    repair.add_argument("--batch-size", type=int, choices=range(1, 501), default=500)
    repair.add_argument("--max-batches", type=int, choices=range(1, 11), default=10)
    repair.add_argument("--status", action="store_true", help="read checkpoint and pending status")

    p_export = sub.add_parser("export", help="readable, decrypted export")
    p_export.add_argument("--family", required=True)
    p_export.add_argument("--format", choices=["json", "fhir"], default="json")
    p_export.add_argument("--out")
    p_export.add_argument(
        "--recovery-code",
        default=None,
        dest="recovery_code",
        help=_RECOVERY_CODE_HELP + " (required for Zero-Standing-Key tno_v3 units)",
    )

    p_backup = sub.add_parser("backup", help="encrypted, restorable archive (.zip)")
    p_backup.add_argument("--family", required=True)
    p_backup.add_argument("--out", help="output .zip path (default: generated name)")

    p_restore = sub.add_parser(
        "restore", help="restore a backup .zip or legacy .json (needs recovery code)"
    )
    p_restore.add_argument("--in", required=True)
    p_restore.add_argument(
        "--recovery-code",
        default=None,
        dest="recovery_code",
        help=_RECOVERY_CODE_HELP + " (asked for when omitted)",
    )

    sub.add_parser(
        "restore-status",
        help="show restore/replay markers and the requests blocking their verification",
    )
    p_reapply = sub.add_parser(
        "reapply-erasures", help="reapply recorded erasures after an older database restore"
    )
    p_reapply.add_argument(
        "--restored-database",
        action="store_true",
        dest="restored_database",
        help="after a raw database/PITR restore: fence and replay EVERY restored family",
    )
    p_regional = sub.add_parser(
        "regional-restore",
        help="restore a regional backup set into an EMPTY database (--verify-only: the drill)",
    )
    p_regional.add_argument(
        "--custody-key", required=True, help="the custody PRIVATE key (PEM file, kept offline)"
    )
    p_regional.add_argument(
        "--set", dest="set_id", default="latest", help="a set id, or latest (the default)"
    )
    p_regional.add_argument(
        "--verify-only",
        action="store_true",
        help="the monthly drill: restore into a scratch database and scratch file directory",
    )
    p_index = sub.add_parser(
        "erasure-ledger-index",
        help="initialize, rebuild or show the indexed erasure ledger",
    )
    index_mode = p_index.add_mutually_exclusive_group(required=True)
    index_mode.add_argument(
        "--initialize", action="store_true", help="create/convert the index and verify it"
    )
    index_mode.add_argument(
        "--rebuild", action="store_true", help="re-sync the cache from every page and verify"
    )
    index_mode.add_argument("--status", action="store_true", help="show verification state")
    p_closed = sub.add_parser(
        "erase-closed-accounts", help="queue erasure of audited legacy account closures"
    )
    p_closed.add_argument(
        "--dry-run", action="store_true", help="print only the eligible count and ids"
    )

    p_erase = sub.add_parser(
        "erase", help="erase a family, person or login through the erasure engine"
    )
    p_erase.add_argument("--scope", required=True, choices=["family", "person", "login"])
    p_erase.add_argument("--family")
    p_erase.add_argument("--member")
    p_erase.add_argument("--email")
    p_erase.add_argument("--new-owner", help="successor login id for person-scope owner departure")
    p_erase.add_argument("--reason", required=True, help="audit justification; no personal data")

    p_purge = sub.add_parser(
        "purge-extension",
        help="drop the tables of an extension this instance no longer loads (cannot be undone)",
    )
    p_purge.add_argument("--name", required=True, help="the module name once in DM_EXTENSIONS")
    p_purge.add_argument("--confirm", help="the phrase 'purge <name>'; asked for when omitted")

    p_archive = sub.add_parser(
        "archive", help="portable, browsable, re-importable .zip (data + raw files + photos)"
    )
    p_archive.add_argument("--family", required=True)
    p_archive.add_argument("--out", help="output .zip path (default: generated name)")
    p_archive.add_argument(
        "--recovery-code",
        default=None,
        dest="recovery_code",
        help=_RECOVERY_CODE_HELP + " (required for Zero-Standing-Key tno_v3 units)",
    )

    p_import = sub.add_parser("import-archive", help="import a portable .zip into a unit")
    p_import.add_argument("--family", required=True)
    p_import.add_argument("--in", required=True)
    p_import.add_argument(
        "--actor-email",
        default=None,
        help="the login the imported people are attributed to (required when the archive "
        "creates people: their daily new-person allowance is spent)",
    )

    p_admin = sub.add_parser("grant-admin", help="grant (or revoke) legacy patient site-admin")
    p_admin.add_argument("--email", required=True)
    p_admin.add_argument("--revoke", action="store_true", help="revoke instead of grant")

    # Operator console realm: create-admin, issue-admin-enrollment, reset-admin-factor.
    operator_cli.add_parsers(sub)
    secops_cli.add_parsers(sub)
    selfhost_cli.add_parsers(sub)

    p_off = sub.add_parser("import-off", help="bulk-import an Open Food Facts CSV/JSONL export")
    p_off.add_argument("--file", required=True, help="path/URL to the .csv[.gz] or .jsonl[.gz]")
    p_off.add_argument("--max", type=int, default=None, help="cap number imported (testing)")
    p_off.add_argument(
        "--allow-no-nutrition", action="store_true", help="keep foods with no calories"
    )
    p_off.set_defaults(source="off")

    p_usda = sub.add_parser("import-usda", help="bulk-import a USDA FoodData Central JSON dump")
    p_usda.add_argument(
        "--file", required=True, help="path/URL to a USDA release .zip, .json[.gz] or .jsonl"
    )
    p_usda.add_argument("--max", type=int, default=None, help="cap number imported (testing)")
    p_usda.add_argument(
        "--allow-no-nutrition", action="store_true", help="keep foods with no calories"
    )
    p_usda.set_defaults(source="usda")

    p_icd = sub.add_parser("import-icd10", help="bulk-import a CMS ICD-10-CM codes .txt[.gz]")
    p_icd.add_argument("--file", required=True, help="path/URL to icd10cm-codes-YYYY.txt[.gz]")
    p_icd.add_argument("--max", type=int, default=None, help="cap number imported (testing)")
    p_icd.set_defaults(system="icd10")

    p_sct = sub.add_parser("import-snomed", help="bulk-import a SNOMED RF2 Description .txt[.gz]")
    p_sct.add_argument("--file", required=True, help="path/URL to sct2_Description_*.txt[.gz]")
    p_sct.add_argument("--max", type=int, default=None, help="cap number imported (testing)")
    p_sct.set_defaults(system="snomed")

    p_loinc = sub.add_parser("import-loinc", help="bulk-import a LOINC release zip (Loinc.csv)")
    p_loinc.add_argument(
        "--file", required=True, help="path/URL to the LOINC release .zip or Loinc.csv"
    )
    p_loinc.add_argument("--max", type=int, default=None, help="cap number imported (testing)")
    p_loinc.set_defaults(system="loinc")

    p_dsld = sub.add_parser(
        "import-dsld", help="bulk-import a NIH DSLD supplement dump (.json/.jsonl[.gz]/.zip)"
    )
    p_dsld.add_argument("--file", required=True, help="path/URL to the DSLD dump (from ODS)")
    p_dsld.add_argument("--max", type=int, default=None, help="cap number imported (testing)")

    p_backfill = sub.add_parser(
        "backfill-shared-parents",
        help="repair full siblings missing shared parent edges (idempotent)",
    )
    p_backfill.add_argument("--family", help="limit to one unit (default: all)")

    p_reindex = sub.add_parser(
        "reindex", help="rebuild a family's RAG vector store (use --full after a model change)"
    )
    p_reindex.add_argument("--family", required=True)
    p_reindex.add_argument(
        "--full", action="store_true", help="re-embed everything (not just changed items)"
    )

    p_compact = sub.add_parser(
        "compact",
        help="pack old device/wearable readings into encrypted day-chunks now (paced "
        "historical backfill; respects DM_MEASUREMENT_COMPACTION unless --mode is given)",
    )
    p_compact.add_argument("--family", help="limit to one unit (default: all with pending rows)")
    p_compact.add_argument(
        "--mode", choices=["shadow", "on"], help="override the configured compaction mode"
    )

    p_sleep = sub.add_parser(
        "backfill-sleep-semantics", help="repair legacy sleep provenance (resumable)"
    )
    p_sleep.add_argument("--family", type=uuid.UUID, help="one family, including a paused retry")
    p_sleep.add_argument("--batch-size", type=_sleep_batch_size, default=500)

    p_rollups = sub.add_parser(
        "backfill-rollups",
        help="rebuild the measurement rollup cache (after a restore/import, or a payload "
        "version bump). Resumable and paced; safe to re-run.",
    )
    p_rollups.add_argument("--family", help="limit to one unit (default: all needing a rebuild)")
    p_rollups.add_argument("--since", help="resume from this date (YYYY-MM-DD)")
    p_rollups.add_argument(
        "--pace-ms", type=int, dest="pace_ms", help="sleep between windows (default from config)"
    )
    p_rollups.add_argument(
        "--max-families", type=int, dest="max_families", help="cap families per run"
    )

    p_canonical = sub.add_parser(
        "backfill-measurement-canonical",
        help="repair canonical measurements and rebuild rollups",
    )
    p_canonical.add_argument(
        "--family", type=uuid.UUID, help="retry one unit, including paused repair"
    )
    p_canonical.add_argument("--batch-size", type=_canonical_batch_size, default=500)

    p_catalog = sub.add_parser(
        "backfill-condition-catalog",
        help="repair exact legacy record coding; retain unresolved records",
    )
    p_catalog.add_argument(
        "--family", type=uuid.UUID, help="retry one unit, including paused repair"
    )
    p_catalog.add_argument("--batch-size", type=_catalog_batch_size, default=200)
    p_catalog.add_argument("--status-only", action="store_true", help="show counts without repair")

    p_rewrap = sub.add_parser(
        "rewrap-master",
        help="rotate the KMS master key: re-wrap every family DEK + TOTP secret (no Tier-1 "
        "re-encryption). Run with the OLD key set, then swap DM_MASTER_KEY to the new one.",
    )
    p_rewrap.add_argument(
        "--new-key",
        required=True,
        dest="new_key",
        help="the NEW 32-byte master key (base64 or hex), or @path to read it from a file",
    )
    p_rewrap.add_argument(
        "--accept-skipped",
        action="store_true",
        help="finish although some credentials open under neither key; they are left as they are",
    )

    p_rotate = sub.add_parser(
        "rotate-dek",
        help="rotate ONE family's DEK: re-encrypt all its Tier-1/2 data under a fresh DEK "
        "(after a co-member departs / suspected leak). Prints a new recovery phrase.",
    )
    p_rotate.add_argument("--family", required=True)

    p_tno_window = sub.add_parser(
        "revoke-active-tno-window",
        help="incident response: for every tno_v3 family with key_unwrap activity in "
        "[--since, --until], revoke its API/AI-assistant tokens, emergency-access key shares "
        "and 72-hour recovery escrow, and write an audit row. Rotates NO key",
    )
    p_tno_window.add_argument(
        "--since",
        required=True,
        help="window start (ISO-8601 UTC timestamp, e.g. 2026-11-30T00:00:00Z)",
    )
    p_tno_window.add_argument(
        "--until",
        default=None,
        help="window end (ISO-8601 UTC timestamp; defaults to now)",
    )

    p_canary = sub.add_parser(
        "create-canary",
        help="create an unused unit whose key the kms component alerts on if anything unwraps it",
    )
    p_canary.add_argument("--name", help="unit name (default: an ordinary random surname)")

    p_rescan = sub.add_parser(
        "rescan",
        help="queue stored files that were never malware-scanned (not_scanned) for a scan",
    )
    rescan_scope = p_rescan.add_mutually_exclusive_group(required=True)
    rescan_scope.add_argument("--family", help="one unit's files")
    rescan_scope.add_argument("--all", action="store_true", help="every unit's files")

    p_mail = sub.add_parser(
        "ingest-mail",
        help="feed one raw email (.eml) into Email in — e.g. from a Postfix pipe transport",
    )
    p_mail.add_argument("--to", required=True, help="the DossierMD address it was sent to")
    p_mail.add_argument("--in", help="path to the .eml (default: read stdin)")

    p_invite_proofs = sub.add_parser(
        "expire-invite-proofs",
        help="expire pending invitation proofs during closed-ingress cutover",
    )
    p_invite_proofs.add_argument("--batch", type=_invite_proof_batch, default=500)

    p_authority = sub.add_parser(
        "repair-authority", help="repair legacy authority with ingress closed"
    )
    p_authority.add_argument("--phase", choices=["actors", "bridges", "assistant"], required=True)
    p_authority.add_argument("--batch-size", type=_authority_batch_size, default=500)
    # Commands of the extensions named in DM_EXTENSIONS (app/extensions.py).
    parser.set_defaults(extension_commands=extension_cli_commands(sub))
    return parser


_RECOVERY_CODE_HELP = (
    "24-word recovery phrase: '-' reads it from standard input, '@FILE' from a file; "
    "a phrase typed here lands in shell history and the process list"
)


def resolve_recovery_code(value: str | None, *, prompt: bool) -> str | None:
    """The recovery phrase from ``-`` (stdin), ``@FILE`` or the argument itself; with no
    argument and ``prompt``, ask without echo on a terminal."""
    if value is None:
        if prompt and sys.stdin.isatty():
            import getpass

            return getpass.getpass("Recovery phrase: ").strip() or None
        return None
    if value == "-":
        return sys.stdin.readline().strip()
    if value.startswith("@"):
        with open(value[1:], encoding="utf-8") as fh:
            return fh.read().strip()
    return value


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command in {"export", "archive", "restore"}:
        args.recovery_code = resolve_recovery_code(
            args.recovery_code, prompt=args.command == "restore"
        )
        if args.command == "restore" and not args.recovery_code:
            print("error: restore needs the recovery phrase (--recovery-code -)", file=sys.stderr)
            raise SystemExit(2)
    # Operator jobs (an extension's commands among them) never pass through create_app:
    # class/frame-only exceptions and no URL/SQL emitters before any command runs.
    install_private_logging()
    from app.security.kms import KMSBusy

    try:
        _dispatch(args)
    except KMSBusy as busy:
        # One fixed diagnostic after the command's own session cleanup (the exception
        # has unwound every ``async with``): never a traceback, never a success or "swap the
        # key now" line after a rolled-back operation.
        print(kms_busy_diagnostic(busy.retry_after_seconds), file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        flusher.sync_flush()


def kms_busy_diagnostic(seconds: int) -> str:
    unit = "second" if seconds == 1 else "seconds"
    return f"error: key service is busy. Try again in {seconds} {unit}."


def _dispatch(args: argparse.Namespace) -> None:
    extension_commands = getattr(args, "extension_commands", {})
    if args.command in extension_commands:
        extension_commands[args.command](args)
    elif args.command == "gen-key":
        _gen_key(args)
    elif args.command == "migrate":
        _migrate()
    elif args.command == "repair-authority":
        asyncio.run(_repair_authority(args))
    elif args.command == "expire-invite-proofs":
        asyncio.run(_expire_invite_proofs(args))
    elif args.command == "create-canary":
        asyncio.run(_create_canary(args))
    elif args.command == "export":
        asyncio.run(_export(args))
    elif args.command == "backup":
        asyncio.run(_backup(args))
    elif args.command == "restore":
        asyncio.run(_restore(args))
    elif args.command == "reapply-erasures":
        asyncio.run(_reapply_erasures(args))
    elif args.command == "regional-restore":
        asyncio.run(_regional_restore(args))
    elif args.command == "restore-status":
        asyncio.run(_restore_status(args))
    elif args.command == "erasure-ledger-index":
        asyncio.run(_erasure_ledger_index(args))
    elif args.command == "purge-extension":
        asyncio.run(_purge_extension(args))
    elif args.command == "erase-closed-accounts":
        asyncio.run(_erase_closed_accounts(args))
    elif args.command == "erase":
        try:
            asyncio.run(_erase(args))
        except Exception as exc:  # noqa: BLE001 — exception text can contain query parameters
            if type(exc).__name__ == "KMSBusy":
                raise  # main's fixed key-service diagnostic
            print(f"error: {type(exc).__name__}: erasure failed", file=sys.stderr)
            raise SystemExit(1) from None
    elif args.command == "archive":
        asyncio.run(_archive(args))
    elif args.command == "import-archive":
        asyncio.run(_import_archive(args))
    elif args.command == "grant-admin":
        asyncio.run(_grant_admin(args))
    elif args.command in operator_cli.COMMANDS:
        try:
            asyncio.run(operator_cli.COMMANDS[args.command](args))
        except operator_cli.OperatorCliError as exc:
            print(f"error: {exc}", file=sys.stderr)
            raise SystemExit(1) from None
    elif args.command in selfhost_cli.COMMANDS:
        try:
            asyncio.run(selfhost_cli.COMMANDS[args.command](args))
        except selfhost_cli.SelfHostCliError as exc:
            print(f"error: {exc}", file=sys.stderr)
            raise SystemExit(1) from None
    elif args.command == "secops":
        try:
            asyncio.run(secops_cli.COMMANDS[args.secops_command](args))
        except Exception as exc:  # noqa: BLE001 — driver errors quote SQL parameters
            print(f"error: {type(exc).__name__}: secops command failed", file=sys.stderr)
            raise SystemExit(1) from None
    elif args.command in ("import-off", "import-usda"):
        asyncio.run(_import_food(args))
    elif args.command in ("import-icd10", "import-snomed", "import-loinc"):
        asyncio.run(_import_code(args))
    elif args.command == "import-dsld":
        asyncio.run(_import_dsld(args))
    elif args.command == "backfill-shared-parents":
        asyncio.run(_backfill_shared_parents(args))
    elif args.command == "reindex":
        asyncio.run(_reindex(args))
    elif args.command == "compact":
        asyncio.run(_compact(args))
    elif args.command == "backfill-sleep-semantics":
        asyncio.run(_backfill_sleep_semantics(args))
    elif args.command == "backfill-rollups":
        asyncio.run(_backfill_rollups(args))
    elif args.command == "backfill-measurement-canonical":
        try:
            asyncio.run(_backfill_measurement_canonical(args))
        except Exception:  # noqa: BLE001 — SQL parameters and exception text can contain PHI
            print("error: measurement canonical backfill failed", file=sys.stderr)
            raise SystemExit(1) from None
    elif args.command == "backfill-condition-catalog":
        try:
            asyncio.run(_backfill_condition_catalog(args))
        except Exception:  # noqa: BLE001 — SQL/exception text may contain clinical data
            print("error: condition catalog repair failed", file=sys.stderr)
            raise SystemExit(1) from None
    elif args.command == "rewrap-master":
        asyncio.run(_rewrap_master(args))
    elif args.command == "rotate-dek":
        asyncio.run(_rotate_dek(args))
    elif args.command == "revoke-active-tno-window":
        asyncio.run(_revoke_active_tno_window(args))
    elif args.command == "ingest-mail":
        asyncio.run(_ingest_mail(args))
    elif args.command == "rescan":
        asyncio.run(_rescan(args))
    elif args.command == "repair-audit-log":
        asyncio.run(_repair_audit_log(args))


if __name__ == "__main__":
    main()
