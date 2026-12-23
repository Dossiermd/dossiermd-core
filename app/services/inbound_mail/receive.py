# app/services/inbound_mail/receive.py
"""Email in — the one receiving core. The Postmark webhook, the IMAP poller and the CLI all
hand it raw RFC 822 bytes plus the envelope recipients; it does exactly this and nothing more:

1. size cap (DM_INBOUND_MAX_MB);
2. resolve our addresses (token hash → enabled InboundAddress; the owner must still have
   Email in enabled). Nothing matching → drop;
3. dedup (Message-ID + address, else the raw bytes) — a retry is a duplicate, not an item;
4. per-address daily rate limit (Redis, fail-open) and the per-family pending cap;
5. encrypt the raw email under the family key (worker ``inbound-mail``), insert the
   InboundMessage (``received``) and the durable AI-queue job in ONE transaction, commit —
   only then is the delivery acknowledged. After the last commit the queue is woken.

Drops are silent (never a bounce — no backscatter to a forged sender) and logged as counts
only: never an address, a subject or a filename.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from email import policy
from email.parser import BytesHeaderParser
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.config import get_settings
from app.models.audit import AuditAction
from app.models.family_key import FamilyKey
from app.models.inbound_mail import OPEN_STATUSES, InboundMessage, InboundStatus, InboundVia
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.services.blob_codec import compress_blob
from app.services.inbound_mail.addresses import owner_accepts, parse_recipient, resolve_token
from app.services.inbound_mail.constants import (
    EXPIRY_DAYS,
    INBOUND_PRINCIPAL,
    KIND_INBOUND_MAIL,
    MESSAGES_PER_ADDRESS_PER_DAY,
    PENDING_CAP_PER_ADDRESS,
    PENDING_CAP_PER_FAMILY,
)
from app.services.inbound_mail.health import note_drops
from app.services.inbound_mail.storage import delete_blob_ref, put_raw
from app.services.ratelimit import rate_limit

logger = logging.getLogger("mm.inbound_mail")

# Match ratelimit/realtime: durable work must not wait forever for a Redis wake.
_REDIS_TIMEOUT_S = 1
_COMMIT_CHECK_TIMEOUT_S = 4


@dataclass(frozen=True)
class ReceiveResult:
    accepted: int = 0
    duplicates: int = 0
    dropped: int = 0


@dataclass(frozen=True)
class _Target:
    address_id: uuid.UUID
    family_id: uuid.UUID
    user_id: uuid.UUID


def message_id_of(raw: bytes) -> str | None:
    try:
        values = BytesHeaderParser(policy=policy.compat32).parsebytes(raw).get_all("Message-ID", [])
        if len(values) != 1:
            return None
        cleaned = str(values[0]).strip().strip("<>").strip()
    except Exception:  # noqa: BLE001 - hostile headers: no id, dedup on bytes instead
        return None
    # Unusable/ambiguous IDs use exact raw bytes instead. Never truncate a usable ID:
    # distinct long IDs must not collapse to the same dedup key.
    if (
        cleaned.count("@") != 1
        or cleaned.startswith("@")
        or cleaned.endswith("@")
        or any(ord(c) < 33 or ord(c) > 126 or c in "<>" for c in cleaned)
    ):
        return None
    return cleaned


def dedup_hash(raw: bytes, message_id: str | None, address_id: uuid.UUID) -> str:
    # The sender chooses the Message-ID, so it never dedups on its own: a forged message
    # must not suppress a later real one with the same ID. Provider retries and
    # re-reads are byte-identical and still collapse.
    if message_id:
        basis = f"{address_id}|mid:{message_id}|raw:".encode() + hashlib.sha256(raw).digest()
    else:
        basis = f"{address_id}|raw:".encode() + hashlib.sha256(raw).digest()
    return hashlib.sha256(basis).hexdigest()


async def _targets(session: AsyncSession, recipients: Sequence[str]) -> list[_Target]:
    settings = get_settings()
    found: dict[uuid.UUID, _Target] = {}
    for recipient in recipients:
        token = parse_recipient(recipient, settings)
        if token is None:
            continue
        row = await resolve_token(session, token)
        if row is not None and row.id not in found:
            found[row.id] = _Target(row.id, row.family_id, row.user_id)
    return list(found.values())


async def _owner_accepts(session: AsyncSession, target: _Target, via: InboundVia) -> bool:
    return await owner_accepts(
        session,
        user_id=target.user_id,
        family_id=target.family_id,
        address_id=target.address_id,
        via=via,
    )


async def _cleanup_uncertain_commit(ref: str | None) -> None:
    """Delete only after an independent read proves no committed row references the blob."""
    if not ref:
        return
    import app.db as _db

    try:
        async with asyncio.timeout(_COMMIT_CHECK_TIMEOUT_S):
            async with _db.SessionLocal() as fresh:
                referenced = await fresh.scalar(
                    select(InboundMessage.id).where(InboundMessage.raw_storage_ref == ref).limit(1)
                )
    except (Exception, asyncio.CancelledError):
        # A lost acknowledgement is not proof of rollback. Keep ciphertext on an
        # unavailable/uncertain outcome rather than break a committed Inbox item.
        logger.warning("could not establish inbound-mail commit outcome; blob kept")
        return
    if referenced is None:
        await delete_blob_ref(ref)


def _subject_indicates_private(raw: bytes) -> bool:
    """Conservatively detect ``#private`` or undecodable RFC2047 subjects at keyless receive."""
    from email.header import decode_header
    from email.parser import BytesHeaderParser

    from app.services.inbound_mail.constants import PRIVATE_TAG

    try:
        headers = BytesHeaderParser().parsebytes(raw)
        raw_subj = headers.get("Subject")
        if raw_subj is None:
            return False
        parts = decode_header(str(raw_subj))
        decoded: list[str] = []
        for chunk, enc in parts:
            if isinstance(chunk, bytes):
                if enc == "unknown-8bit":
                    return True
                decoded.append(chunk.decode(enc or "utf-8", errors="strict"))
            else:
                decoded.append(str(chunk))
        return PRIVATE_TAG in "".join(decoded).lower()
    except Exception:  # noqa: BLE001 — fail closed into private slot on malformed encoding
        return True


async def _store(
    session: AsyncSession,
    raw: bytes,
    target: _Target,
    via: InboundVia,
    digest: str,
    now: datetime.datetime,
) -> bool:
    """Encrypt + insert + queue + commit while caller holds the family crypto lock.

    False when a concurrent delivery won the dedup race.
    """
    from app.services import ai_queue  # late: ai_queue imports the whole document pipeline

    msg = InboundMessage(
        id=uuid.uuid4(),
        family_id=target.family_id,
        address_id=target.address_id,
        owner_user_id=target.user_id,
        received_at=now,
        via=via,
        dedup_hash=digest,
        status=InboundStatus.received,
        expires_at=now + datetime.timedelta(days=EXPIRY_DAYS),
    )
    session.add(msg)
    stored_ref = None
    commit_started = False
    try:
        await session.flush()  # the unique constraint arbitrates concurrent deliveries
        principal = INBOUND_PRINCIPAL
        # A session may have cached the previous key before waiting for rotation.
        # Refresh under the lock before the boundary reads the live DEK.
        fk = (
            await session.execute(
                select(FamilyKey)
                .where(FamilyKey.family_id == target.family_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        from app.security.boundary import CUSTODY_TNO_V3, open_public_family_cipher

        if fk is not None and fk.custody_mode == CUSTODY_TNO_V3:
            from app.security.worker_ticket import ensure_sealing_key, seal_worker_staging_blob

            # Before anything is stored: with no worker epoch key the staged copy could be
            # opened by no worker, so the delivery fails here and the sender retries.
            await ensure_sealing_key()
            private_hint = _subject_indicates_private(raw)
            msg.is_private = private_hint
            compressed = await asyncio.to_thread(lambda: compress_blob(raw))
            # Forwarded mail is written by an outsider: its own small pending-batch allowance
            # (``outsider``); a refusal raises, so the sending MTA keeps the mail and retries.
            async with open_public_family_cipher(
                session, target.family_id, private=private_hint, outsider=True
            ) as pub_cipher:
                ciphertext = await asyncio.to_thread(
                    lambda: pub_cipher.encrypt(
                        compressed, context=msg.aad_context("raw_ciphertext")
                    )
                )
            msg.worker_staging_envelope = await asyncio.to_thread(
                lambda: seal_worker_staging_blob(
                    family_id=target.family_id, message_id=msg.id, data=compressed
                )
            )
        else:
            async with open_family_cipher(
                session, target.family_id, principal, reason="store forwarded email"
            ) as cipher:
                ciphertext = await asyncio.to_thread(
                    lambda: cipher.encrypt(
                        compress_blob(raw), context=msg.aad_context("raw_ciphertext")
                    )
                )
        await put_raw(msg, ciphertext)
        stored_ref = msg.raw_storage_ref
        await ai_queue.enqueue_ai_job(
            session,
            family_id=target.family_id,
            kind=KIND_INBOUND_MAIL,
            payload={"message_id": str(msg.id)},
        )
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.inbound_received,
            family_id=target.family_id,
            resource=str(msg.id),
            reason=via.value,
        )
        commit_started = True
        commit = asyncio.create_task(session.commit())
        try:
            await asyncio.shield(commit)
        except asyncio.CancelledError:
            # Resolve the in-flight commit before checking for persisted references.
            await commit
            raise
    except BaseException as exc:
        # Capture before rollback expires ORM state; includes put/queue/audit/commit
        # failures and cancellation, not just a duplicate IntegrityError.
        if not commit_started:
            stored_ref = msg.raw_storage_ref
        try:
            await session.rollback()
        finally:
            if commit_started:
                await _cleanup_uncertain_commit(stored_ref)
            else:
                await delete_blob_ref(stored_ref)
        if isinstance(exc, IntegrityError):
            # Only a real winning delivery is a duplicate; other constraint failures
            # must reach the adapter so it can retry instead of acknowledging a loss.
            winner = await session.scalar(
                select(InboundMessage.id).where(
                    InboundMessage.family_id == target.family_id,
                    InboundMessage.dedup_hash == digest,
                )
            )
            if winner is not None:
                return False
        raise
    return True


async def receive_message(
    session: AsyncSession,
    redis: Any,
    raw: bytes,
    recipients: Sequence[str],
    via: InboundVia,
    *,
    now: datetime.datetime | None = None,
) -> ReceiveResult:
    now = now or datetime.datetime.now(datetime.UTC)
    if not raw or len(raw) > get_settings().inbound_max_mb * 1024 * 1024:
        logger.info("inbound mail: %d recipient(s) dropped", 1)
        await note_drops(redis, ["too_large" if raw else None])
        return ReceiveResult(dropped=1)
    targets = await _targets(session, recipients)
    if not targets:
        logger.info("inbound mail: %d recipient(s) dropped", 1)
        await note_drops(redis, ["unknown_address"])
        return ReceiveResult(dropped=1)

    message_id = message_id_of(raw)
    accepted = duplicates = 0
    drops: list[str] = []
    for target in targets:
        try:
            # Rotation and other receipts use this SAME transaction-scoped lock.
            # The count and insertion remain serialised until _store commits.
            await acquire_family_crypto_lock(session, target.family_id, blocking=True)
            if not await _owner_accepts(session, target, via):
                drops.append("not_accepted")
                continue
            digest = dedup_hash(raw, message_id, target.address_id)
            exists = (
                await session.execute(
                    select(InboundMessage.id).where(
                        InboundMessage.family_id == target.family_id,
                        InboundMessage.dedup_hash == digest,
                    )
                )
            ).first()
            if exists is not None:
                duplicates += 1
                continue
            try:
                # rate_limit bounds every Redis await and fails open on a stalled store.
                await rate_limit(
                    redis,
                    f"inbound:addr:{target.address_id}",
                    limit=MESSAGES_PER_ADDRESS_PER_DAY,
                    window_seconds=86_400,
                )
            except HTTPException:
                drops.append("rate_limited")
                continue
            open_items, address_items = (
                await session.execute(
                    select(
                        func.count(),
                        func.count().filter(InboundMessage.address_id == target.address_id),
                    )
                    .select_from(InboundMessage)
                    .where(
                        InboundMessage.family_id == target.family_id,
                        InboundMessage.status.in_(OPEN_STATUSES),
                    )
                )
            ).one()
            if open_items >= PENDING_CAP_PER_FAMILY or address_items >= PENDING_CAP_PER_ADDRESS:
                drops.append("inbox_full")
                continue
            if await _store(session, raw, target, via, digest, now):
                accepted += 1
            else:
                duplicates += 1
        finally:
            # Release read-only/drop/duplicate transactions before another family,
            # avoiding cross-family lock ordering and leaving no locks on return.
            if session.in_transaction():
                await session.rollback()
    if drops:
        logger.info("inbound mail: %d recipient(s) dropped", len(drops))
        await note_drops(redis, drops)
    if accepted and redis is not None:
        try:
            async with asyncio.timeout(_REDIS_TIMEOUT_S):
                await redis.enqueue_job("ai_queue_wake")
        except Exception:  # noqa: BLE001 - the 5-minute ai_queue_sweep is the backstop
            logger.warning("could not wake the AI queue after an inbound delivery")
    return ReceiveResult(accepted=accepted, duplicates=duplicates, dropped=len(drops))
