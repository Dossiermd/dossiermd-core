# app/services/inbound_mail/actions.py
"""Owner-only Inbox item actions. Every lookup is keyed on the path family
AND the owning login — a co-member (even an admin) gets 404, never another login's mail."""

from __future__ import annotations

import asyncio
import datetime
import uuid
from collections.abc import Awaitable, Callable

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.family_key import FamilyKey
from app.models.inbound_mail import OPEN_STATUSES, InboundMessage, InboundStatus
from app.models.schedule import Notification
from app.models.user import User
from app.security.boundary import CUSTODY_TNO_V3
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.worker_ticket import ensure_sealing_key, seal_worker_staging_blob
from app.services.ai_queue import enqueue_ai_job
from app.services.blob_codec import compress_blob
from app.services.blob_mutation import defer_blob_delete
from app.services.inbound_mail.constants import KIND_INBOUND_MAIL, MAX_TRUSTED_SENDERS
from app.services.inbound_mail.gate import inbound_eligibility, require_eligibility
from app.services.inbound_mail.process import NOTIFY_HELD, NOTIFY_READY
from app.services.inbound_mail.senders import SenderConflict, SenderLimit, add_accepted_sender
from app.services.inbound_mail.storage import decrypt_raw, delete_raw
from app.services.inbound_mail.trust import from_address

INBOX_NOTIFICATION_KINDS = (NOTIFY_READY, NOTIFY_HELD)


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


async def owned_item(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    item_id: uuid.UUID,
    lock: bool = False,
) -> InboundMessage:
    if lock:
        # Same family → item order as processing/DEK rotation. Hold through commit.
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    stmt = select(InboundMessage).where(
        InboundMessage.id == item_id,
        InboundMessage.family_id == family_id,
        InboundMessage.owner_user_id == user_id,
    )
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    msg = (await session.execute(stmt)).scalar_one_or_none()
    if msg is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "item not found")
    return msg


async def purge_payload(
    session: AsyncSession,
    msg: InboundMessage,
    new_status: InboundStatus,
    *,
    now: datetime.datetime | None = None,
    blob_receipt: Callable[[str, str], Awaitable[None]] | None = None,
) -> None:
    """Clear payload pointers, keep a dedup tombstone, and drop its bell rows.

    The stored file is queued for deletion in this transaction, by blob_receipt when given.
    Physical bytes remain intact if this transaction rolls back.
    """
    if blob_receipt is None:
        defer_blob_delete(session, backend=msg.raw_storage_backend, ref=msg.raw_storage_ref)
    elif msg.raw_storage_ref:
        await blob_receipt(msg.raw_storage_backend, msg.raw_storage_ref)
    await delete_raw(msg)
    msg.raw_ciphertext = None
    msg.summary_ciphertext = None
    msg.status = new_status
    msg.terminal_at = now or _now()
    await session.execute(
        delete(Notification).where(
            Notification.kind.in_(INBOX_NOTIFICATION_KINDS),
            Notification.source_record_id == msg.id,
        )
    )


async def _raw_email(
    session: AsyncSession, msg: InboundMessage, principal: Principal, reason: str
) -> bytes:
    try:
        return await decrypt_raw(session, msg, principal=principal, reason=reason)
    except LookupError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This email's file is missing, so it can't be read"
        ) from exc


async def _enqueue(
    session: AsyncSession, msg: InboundMessage, principal: Principal, raw: bytes | None = None
) -> None:
    """Queue the email to be read again. The worker gets no family key: as on delivery, it reads
    a copy sealed to it alone, so a private email can be read as well."""
    custody = await session.scalar(
        select(FamilyKey.custody_mode).where(FamilyKey.family_id == msg.family_id)
    )
    if custody == CUSTODY_TNO_V3:
        email = raw or await _raw_email(session, msg, principal, "read forwarded email again")
        await ensure_sealing_key()
        msg.worker_staging_envelope = await asyncio.to_thread(
            lambda: seal_worker_staging_blob(
                family_id=msg.family_id, message_id=msg.id, data=compress_blob(email)
            )
        )
    await enqueue_ai_job(
        session,
        family_id=msg.family_id,
        kind=KIND_INBOUND_MAIL,
        payload={"message_id": str(msg.id)},
    )


async def accept_item(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    item_id: uuid.UUID,
    always_trust: bool,
    principal: Principal,
) -> InboundMessage:
    if always_trust:
        # Family FIRST, then user, then item; sender insertion reuses this lock.
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        await session.execute(select(User.id).where(User.id == user_id).with_for_update())
    msg = await owned_item(
        session, family_id=family_id, user_id=user_id, item_id=item_id, lock=True
    )
    require_eligibility(
        await inbound_eligibility(
            session,
            user_id=msg.owner_user_id,
            family_id=msg.family_id,
            address_id=msg.address_id,
            via=msg.via,
        )
    )
    if msg.status != InboundStatus.held:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Only an email from an unknown sender can be accepted"
        )
    raw: bytes | None = None
    if always_trust:
        raw = await _raw_email(session, msg, principal, "trust forwarded email sender")
        sender = from_address(raw)
        if not sender:
            raise HTTPException(422, "This email has no sender address to trust")
        try:
            await add_accepted_sender(session, user_id=user_id, address=sender, principal=principal)
        except SenderLimit as exc:  # The sender cap — same answer as POST /me/trusted-senders
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                f"You can add up to {MAX_TRUSTED_SENDERS} trusted senders.",
            ) from exc
        except SenderConflict as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "That address is already on your list."
            ) from exc
    msg.accepted_at = _now()
    msg.status = InboundStatus.received
    await _enqueue(session, msg, principal, raw)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.inbound_accepted,
        family_id=family_id,
        resource=str(msg.id),
    )
    return msg


async def discard_item(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    item_id: uuid.UUID,
    principal: Principal,
) -> None:
    msg = await owned_item(
        session, family_id=family_id, user_id=user_id, item_id=item_id, lock=True
    )
    if msg.status not in OPEN_STATUSES:
        raise HTTPException(status.HTTP_409_CONFLICT, "This email is no longer in your Inbox")
    await purge_payload(session, msg, InboundStatus.discarded)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.inbound_discarded,
        family_id=family_id,
        resource=str(msg.id),
    )


async def retry_item(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    item_id: uuid.UUID,
    principal: Principal,
) -> InboundMessage:
    msg = await owned_item(
        session, family_id=family_id, user_id=user_id, item_id=item_id, lock=True
    )
    require_eligibility(
        await inbound_eligibility(
            session,
            user_id=msg.owner_user_id,
            family_id=msg.family_id,
            address_id=msg.address_id,
            via=msg.via,
        )
    )
    if msg.status != InboundStatus.failed:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Only an email we couldn't read can be retried"
        )
    msg.status = InboundStatus.received
    await _enqueue(session, msg, principal)
    return msg
