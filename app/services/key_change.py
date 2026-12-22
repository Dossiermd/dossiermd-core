"""Change a ``tno_v3`` family's keys when an owner asks: the request, the job, the clean-up.

An owner's device makes the new keys and seals them for every member who holds the current ones
(``app/api/family_key_change.py`` checks and stores that). The job then re-encrypts everything in
one transaction, holding both sets of keys only in memory. Until it commits nothing has changed,
so whatever goes wrong leaves the family on its old keys and the owner starts again.

    pending --claim--> running --one commit--> done --clean-up--> done, no stale_refs
       \\------------------\\--------------> failed (``error`` is one of ERRORS)

Nothing is retried by itself except waiting for a backup capture to finish: the new recovery
phrase is on the owner's screen, and a second run could not show it again.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.models.breakglass import BreakGlassGrant
from app.models.connection import UnitConnection
from app.models.family import FamilyMember, Membership, Role
from app.models.family_key_change import FamilyKeyChange
from app.models.schedule import Notification
from app.models.user import User
from app.realtime import publish_change
from app.security.grant_context import with_vault_bundle
from app.security.locks import acquire_family_crypto_lock, backup_capture_lock
from app.security.opaque import b64u_decode, b64u_encode
from app.security.rotation import (
    KeyChangeRefused,
    delete_blob_refs,
    rotate_tno_family_keys,
    take_new_blob_refs,
    take_stale_blob_refs,
)
from app.security.vault_grant import VaultKeyBundle
from app.security.worker_ticket import (
    KEY_CHANGE_NEW,
    KEY_CHANGE_OLD,
    VAULT_TICKET_TTL_SECONDS,
    WorkerTicketError,
    clear_job_ticket,
    ensure_sealing_key,
    fetch_job_ticket,
    seal_vault_ticket,
    stash_job_ticket,
    stash_reindex_ticket,
    take_vault_ticket,
)

logger = logging.getLogger("mm.key_change")

FLAG = "family_key_change"
#: ``busy``: a backup capture, or other work on the family, was in the way. ``expired``: the job
#: never got the keys in time. ``owner_changed`` / ``members_changed`` / ``keys_changed``: the
#: family is not as it was when the owner asked. ``entries_unreadable``: incoming entries that
#: no key opens would have been lost.
ERRORS = (
    "busy",
    "expired",
    "owner_changed",
    "members_changed",
    "keys_changed",
    "entries_unreadable",
    "failed",
)
#: How often the job waits for a backup capture (a minute apart).
TRIES = 3
#: A running attempt that has not taken the family lock after this long has no process.
_STARTED_GRACE = datetime.timedelta(minutes=2)


class KeyChangeBusy(Exception):
    """A backup capture is running: try again shortly. Nothing was claimed."""


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def pack_payload(
    *,
    member_wraps: dict[uuid.UUID, tuple[bytes, bytes, bytes]],
    new_pub_vault_sig: bytes,
    new_pub_vault_private_sig: bytes,
    recovery_wrapped: bytes,
    recovery_escrow: bytes | None,
) -> dict[str, Any]:
    return {
        "member_wraps": {
            str(user_id): [b64u_encode(part) for part in copy]
            for user_id, copy in member_wraps.items()
        },
        "new_pub_vault_sig": b64u_encode(new_pub_vault_sig),
        "new_pub_vault_private_sig": b64u_encode(new_pub_vault_private_sig),
        "recovery_wrapped": b64u_encode(recovery_wrapped),
        "recovery_escrow": b64u_encode(recovery_escrow) if recovery_escrow is not None else None,
    }


def _unpack_payload(payload: dict[str, Any]) -> dict[str, Any]:
    escrow = payload["recovery_escrow"]
    return {
        "member_wraps": {
            uuid.UUID(user_id): tuple(b64u_decode(part) for part in copy)
            for user_id, copy in payload["member_wraps"].items()
        },
        "new_pub_vault_sig": b64u_decode(payload["new_pub_vault_sig"]),
        "new_pub_vault_private_sig": b64u_decode(payload["new_pub_vault_private_sig"]),
        "recovery_wrapped": b64u_decode(payload["recovery_wrapped"]),
        "recovery_escrow": b64u_decode(escrow) if escrow is not None else None,
    }


async def start_key_change(
    pool: Any | None, family_id: uuid.UUID, attempt_id: uuid.UUID, old_ticket: str, new_ticket: str
) -> None:
    """Hand a committed request to the worker, or run it here when there is none."""
    if pool is not None:
        try:
            await stash_job_ticket(pool, KEY_CHANGE_OLD, attempt_id, old_ticket)
            await stash_job_ticket(pool, KEY_CHANGE_NEW, attempt_id, new_ticket)
            await pool.enqueue_job("change_family_keys", str(family_id), str(attempt_id))
        except Exception:  # noqa: BLE001 — the owner is told; nothing has changed
            logger.warning("key change could not be queued family=%s", family_id)
            await _fail(family_id, attempt_id, "busy")
            await _clear_tickets(pool, attempt_id)
        return
    try:
        await run_key_change(
            family_id, attempt_id, old_ticket=old_ticket, new_ticket=new_ticket, redis=None
        )
    except KeyChangeBusy:
        await _fail(family_id, attempt_id, "busy")


async def run_key_change_job(
    family_id: uuid.UUID, attempt_id: uuid.UUID, *, redis: Any, last_try: bool
) -> None:
    """The worker's half of :func:`start_key_change`. Raises :class:`KeyChangeBusy` to be run
    again, except on the last try."""
    try:
        await run_key_change(
            family_id,
            attempt_id,
            old_ticket=await fetch_job_ticket(redis, KEY_CHANGE_OLD, attempt_id),
            new_ticket=await fetch_job_ticket(redis, KEY_CHANGE_NEW, attempt_id),
            redis=redis,
        )
    except KeyChangeBusy:
        if not last_try:
            raise
        await _fail(family_id, attempt_id, "busy")
    await _clear_tickets(redis, attempt_id)


async def run_key_change(
    family_id: uuid.UUID,
    attempt_id: uuid.UUID,
    *,
    old_ticket: str | None,
    new_ticket: str | None,
    redis: Any | None,
) -> None:
    """Claim a pending attempt and carry it out. Every failure but a running backup ends it."""
    # A capture lists the files this deletes afterwards, so the lock covers the clean-up too.
    async with backup_capture_lock(db.SessionLocal.kw["bind"], shared=True) as held:
        if not held:
            raise KeyChangeBusy()
        if not await _claim(family_id, attempt_id):
            return
        error: str | None = "failed"
        try:
            if old_ticket is None or new_ticket is None:
                raise WorkerTicketError("the keys are no longer available")
            other_families, reindex_ticket = await _change(
                family_id, attempt_id, old_ticket=old_ticket, new_ticket=new_ticket, redis=redis
            )
            error = None
        except KeyChangeRefused as exc:
            error = exc.code if exc.code in ERRORS else "failed"
        except WorkerTicketError:
            error = "expired"
        except DBAPIError as exc:
            # lock_timeout: work that began before the claim still holds the family.
            if getattr(exc.orig, "sqlstate", None) == "55P03":
                error = "busy"
        except Exception as exc:  # noqa: BLE001 — recorded on the row; never exception text
            logger.warning("key change failed family=%s error=%s", family_id, type(exc).__name__)
        finally:
            # Also when the process is told to stop: the family must not stay locked out.
            if error is not None:
                await _fail(family_id, attempt_id, error)
        if error is None:
            if reindex_ticket is not None:
                await _queue_reindex(redis, family_id, reindex_ticket)
            await _clean_up(family_id, attempt_id)
            for fid in (family_id, *other_families):
                await publish_change(redis, fid, "notifications")


async def _claim(family_id: uuid.UUID, attempt_id: uuid.UUID) -> bool:
    async with db.SessionLocal() as session:
        claimed = await session.scalar(
            update(FamilyKeyChange)
            .where(
                FamilyKeyChange.family_id == family_id,
                FamilyKeyChange.attempt_id == attempt_id,
                FamilyKeyChange.status == "pending",
            )
            .values(status="running", status_at=_now())
            .returning(FamilyKeyChange.family_id)
        )
        await session.commit()
    return claimed is not None


async def _change(
    family_id: uuid.UUID,
    attempt_id: uuid.UUID,
    *,
    old_ticket: str,
    new_ticket: str,
    redis: Any | None,
) -> tuple[list[uuid.UUID], str | None]:
    """The one transaction. Returns the other families it notified, and a ticket with the new
    standard key for a reindex: the change dropped the family's search chunks."""

    async def take(ticket: str, purpose: str) -> Any:
        return await take_vault_ticket(
            ticket,
            purpose=purpose,
            family_id=family_id,
            resource_id=attempt_id,
            redis=redis,
            in_process=redis is None,
        )

    new_keys = await take(new_ticket, KEY_CHANGE_NEW)
    try:
        with with_vault_bundle(await take(old_ticket, KEY_CHANGE_OLD)):
            async with db.SessionLocal() as session:
                written: list[str] = []
                try:
                    await acquire_family_crypto_lock(
                        session, family_id, blocking=True, for_key_change=True
                    )
                    row = await session.scalar(
                        select(FamilyKeyChange).where(
                            FamilyKeyChange.family_id == family_id,
                            FamilyKeyChange.attempt_id == attempt_id,
                            FamilyKeyChange.status == "running",
                        )
                    )
                    if row is None or row.payload is None:
                        raise KeyChangeRefused("failed", "the attempt has ended")
                    actor_id = await _require_same_owner(session, row)
                    await rotate_tno_family_keys(
                        session,
                        family_id,
                        new_keys=new_keys,
                        actor_id=actor_id,
                        **_unpack_payload(row.payload),
                    )
                    written = take_new_blob_refs(session)
                    others = await _notify(session, family_id, attempt_id)
                    row.status, row.status_at, row.payload = "done", _now(), None
                    # With the change itself: a crash after this commit still leaves the list.
                    row.stale_refs = take_stale_blob_refs(session)
                    await session.commit()
                except BaseException:
                    await session.rollback()
                    await _discard_files(family_id, attempt_id, written)
                    raise
        return others, await _reindex_ticket(new_keys) if redis is not None else None
    finally:
        new_keys.zeroize()


async def _discard_files(family_id: uuid.UUID, attempt_id: uuid.UUID, written: list[str]) -> None:
    """Delete the files of a change that did not commit. A commit whose answer was lost may still
    have worked, so its row decides, read under the lock the commit released. Any doubt keeps
    the files."""
    if not written:
        return
    try:
        async with db.SessionLocal() as session:
            await acquire_family_crypto_lock(session, family_id, blocking=True, for_key_change=True)
            row = await session.get(FamilyKeyChange, family_id)
        if row is not None and row.attempt_id == attempt_id and row.status == "running":
            await delete_blob_refs(written)
    except Exception as exc:  # noqa: BLE001 — unused ciphertext is harmless, a lost file is not
        logger.warning(
            "key change left unused files family=%s error=%s", family_id, type(exc).__name__
        )


async def _reindex_ticket(new_keys: VaultKeyBundle) -> str | None:
    try:
        await ensure_sealing_key()
        return seal_vault_ticket(new_keys, purpose="reindex", allow_private=False)
    except Exception as exc:  # noqa: BLE001 — the change stands; search fills up with later edits
        logger.warning("key change reindex not queued error=%s", type(exc).__name__)
        return None


async def _queue_reindex(redis: Any, family_id: uuid.UUID, ticket: str) -> None:
    try:
        await stash_reindex_ticket(redis, family_id, ticket)
        await redis.enqueue_job(
            "reindex_family_job", str(family_id), _job_id=f"reindex:{family_id}"
        )
    except Exception as exc:  # noqa: BLE001 — as above
        logger.warning(
            "key change reindex not queued family=%s error=%s", family_id, type(exc).__name__
        )


async def _require_same_owner(session: AsyncSession, row: FamilyKeyChange) -> uuid.UUID:
    """The owner who asked is still an owner, with the sign-in state that approved it."""
    owner = await session.scalar(
        select(User.id)
        .join(Membership, Membership.user_id == User.id)
        .where(
            User.id == row.requested_by,
            User.is_active.is_(True),
            User.token_version == row.requested_token_version,
            Membership.family_id == row.family_id,
            Membership.role == Role.owner,
        )
    )
    if owner is None:
        raise KeyChangeRefused("owner_changed", "the requesting owner changed")
    return owner


async def _notify(
    session: AsyncSession, family_id: uuid.UUID, attempt_id: uuid.UUID
) -> list[uuid.UUID]:
    """One notice for the family, and one for each family that gave it emergency access: theirs
    waits until they confirm this family's new safety code."""
    givers = await session.scalars(
        select(BreakGlassGrant.family_id)
        .join(UnitConnection, UnitConnection.id == BreakGlassGrant.connection_id)
        .where(
            BreakGlassGrant.active.is_(True),
            BreakGlassGrant.epoch_released.is_(True),
            BreakGlassGrant.family_id != family_id,
            (UnitConnection.requester_family_id == family_id)
            | (UnitConnection.addressee_family_id == family_id),
        )
        .distinct()
    )
    others = list(givers)
    for fid in (family_id, *others):
        member_id = await session.scalar(
            select(FamilyMember.id)
            .where(FamilyMember.family_id == fid)
            .order_by(FamilyMember.is_self.desc(), FamilyMember.id)
            .limit(1)
        )
        if member_id is not None:
            session.add(
                Notification(
                    family_id=fid,
                    member_id=member_id,
                    kind="key_change" if fid == family_id else "emergency_key_change",
                    source_record_id=attempt_id,
                    due_on=_now().date(),
                )
            )
    return others


async def _fail(family_id: uuid.UUID, attempt_id: uuid.UUID, error: str) -> None:
    """End an attempt that has not finished; a finished one keeps its result."""
    async with db.SessionLocal() as session:
        await session.execute(_failed(FamilyKeyChange.attempt_id == attempt_id, family_id, error))
        await session.commit()


def _failed(which: Any, family_id: uuid.UUID, error: str) -> Any:
    return (
        update(FamilyKeyChange)
        .where(
            which,
            FamilyKeyChange.family_id == family_id,
            FamilyKeyChange.status.in_(("pending", "running")),
        )
        .values(status="failed", status_at=_now(), error=error, payload=None)
    )


async def _clean_up(family_id: uuid.UUID, attempt_id: uuid.UUID) -> None:
    """Delete what the old keys still open outside the database. Repeatable: the sweep runs it
    again until it has worked. The caller holds the backup lock."""
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    async with db.SessionLocal() as session:
        refs = await session.scalar(
            select(FamilyKeyChange.stale_refs).where(
                FamilyKeyChange.family_id == family_id,
                FamilyKeyChange.attempt_id == attempt_id,
                FamilyKeyChange.status == "done",
            )
        )
        if refs is None:
            return
        await session.commit()
        try:
            left = await delete_blob_refs(refs)
            # A 72-hour hold started before the change carries the old keys.
            await get_recovery_hsm_client().purge_family_holds(family_id)
        except Exception as exc:  # noqa: BLE001 — the change itself stands; the sweep retries
            logger.warning(
                "key change clean-up deferred family=%s error=%s", family_id, type(exc).__name__
            )
            return
        await session.execute(
            update(FamilyKeyChange)
            .where(FamilyKeyChange.family_id == family_id, FamilyKeyChange.attempt_id == attempt_id)
            .values(stale_refs=left or None)
        )
        await session.commit()


async def _clear_tickets(redis: Any | None, attempt_id: uuid.UUID) -> None:
    for purpose in (KEY_CHANGE_OLD, KEY_CHANGE_NEW):
        await clear_job_ticket(redis, purpose, attempt_id)


async def sweep_key_changes() -> int:
    """End what a stopped process left behind, and finish clean-ups. Returns how many rows it
    looked at."""
    now = _now()
    expired = now - datetime.timedelta(seconds=VAULT_TICKET_TTL_SECONDS)
    async with db.SessionLocal() as session:
        rows = (
            await session.execute(
                select(
                    FamilyKeyChange.family_id, FamilyKeyChange.attempt_id, FamilyKeyChange.status
                ).where(
                    ((FamilyKeyChange.status == "pending") & (FamilyKeyChange.status_at < expired))
                    | (
                        (FamilyKeyChange.status == "running")
                        & (FamilyKeyChange.status_at < now - _STARTED_GRACE)
                    )
                    | ((FamilyKeyChange.status == "done") & FamilyKeyChange.stale_refs.is_not(None))
                )
            )
        ).all()
    for family_id, attempt_id, status in rows:
        if status == "done":
            async with backup_capture_lock(db.SessionLocal.kw["bind"], shared=True) as held:
                if held:
                    await _clean_up(family_id, attempt_id)
            continue
        async with db.SessionLocal() as session:
            # The job holds the family lock until its commit, so a free lock on a running
            # attempt means nobody is working on it.
            if await acquire_family_crypto_lock(session, family_id):
                error = "expired" if status == "pending" else "failed"
                await session.execute(
                    _failed(FamilyKeyChange.attempt_id == attempt_id, family_id, error)
                )
                await session.commit()
    return len(rows)
