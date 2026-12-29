# app/api/inbox.py
"""The Inbox: a login's OWN forwarded mail. History remains available with receiving
off; reprocessing uses the exact binding gate. Every write route requires path-family write
access; the four reads (list, counts, item, parts) use ``require_inbox_reader``, which also admits
the read-only demo viewer. All look items up by (family, owner) — see actions.py.
`/counts` never opens the cipher (Tier-0 only), so the nav badge costs no key unwrap."""

from __future__ import annotations

import asyncio
import datetime
import logging
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.uploads import scan_uploads
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    refresh_current_user,
    require_family_access,
    require_family_member,
    require_inbox_reader,
)
from app.models.inbound_mail import OPEN_STATUSES, TERMINAL_STATUSES, InboundMessage, InboundStatus
from app.realtime import publish_change
from app.schemas.inbound_mail import (
    InboundSummary,
    InboxAcceptRequest,
    InboxCountsOut,
    InboxItemDetailOut,
    InboxItemOut,
)
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_read_lock
from app.services.cost_admission import admit_inbox_part, work_busy
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.file_safety import SIGNATURE_BYTES, classify_file
from app.services.inbound_mail.actions import (
    accept_item,
    discard_item,
    owned_item,
    retry_item,
)
from app.services.inbound_mail.constants import PENDING_CAP_PER_FAMILY
from app.services.inbound_mail.filing import record_kinds
from app.services.inbound_mail.process import (
    decrypt_summary,
    load_matched_summary,
    load_summary,
)
from app.services.inbound_mail.split_sandbox import split_isolated
from app.services.malware import MalwareScanner, get_email_in_scanner
from app.services.processing_names import processing_name
from app.services.supplement import account_day

logger = logging.getLogger("mm.inbox")

router = APIRouter(prefix="/families/{family_id}/inbox", tags=["inbox"])

_OPEN = [s for s in InboundStatus if s in OPEN_STATUSES]
_REDIS_TIMEOUT_S = 1
# At most two attachment re-splits per API process; a third is refused, never queued.
_PART_SPLIT_SLOTS = threading.BoundedSemaphore(2)


@contextmanager
def _part_split_slot() -> Iterator[None]:
    """One of the two process slots for an attachment re-split, taken without waiting."""
    if not _PART_SPLIT_SLOTS.acquire(blocking=False):
        raise work_busy()
    try:
        yield
    finally:
        _PART_SPLIT_SLOTS.release()


def _item_out(msg: InboundMessage, summary: InboundSummary | None) -> InboxItemOut:
    return InboxItemOut(
        id=msg.id,
        status=msg.status.value,  # only OPEN statuses reach here
        sender_trust=msg.sender_trust.value if msg.sender_trust else None,
        is_private=msg.is_private,
        received_at=msg.received_at,
        expires_at=msg.expires_at,
        from_address=summary.from_address if summary else None,
        subject=summary.subject if summary else None,
        attachment_count=msg.attachment_count,
        proposal_count=msg.proposal_count,
        lab_hint_count=msg.lab_hint_count,
        suggested_member_id=msg.suggested_member_id,
    )


async def _wake(redis: Any | None) -> None:
    if redis is None:
        return
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            await redis.enqueue_job("ai_queue_wake")
    except Exception:  # noqa: BLE001 — the ai_queue_sweep cron is the backstop
        logger.debug("ai_queue_wake enqueue failed")


@router.get("", response_model=list[InboxItemOut])
async def list_inbox(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_inbox_reader),
    session: AsyncSession = Depends(get_session),
) -> list[InboxItemOut]:
    rows = list(
        (
            await session.execute(
                select(InboundMessage)
                .where(
                    InboundMessage.family_id == family_id,
                    InboundMessage.owner_user_id == current.user.id,
                    InboundMessage.status.in_(_OPEN),
                )
                .order_by(InboundMessage.received_at.desc())
                .limit(PENDING_CAP_PER_FAMILY)
            )
        ).scalars()
    )
    blobs: dict[uuid.UUID, bytes] = {
        mid: blob
        for mid, blob in (
            await session.execute(
                select(InboundMessage.id, InboundMessage.summary_ciphertext).where(
                    InboundMessage.id.in_([m.id for m in rows]),
                    InboundMessage.summary_ciphertext.is_not(None),
                )
            )
        ).all()
        if blob
    }
    summaries: dict[uuid.UUID, InboundSummary] = {}
    if blobs:
        async with open_family_cipher(
            session, family_id, current.principal, reason="list inbox", for_write=False
        ) as cipher:
            summaries = {
                m.id: decrypt_summary(cipher, m, blobs[m.id]) for m in rows if m.id in blobs
            }
    return [_item_out(m, summaries.get(m.id)) for m in rows]


@router.get("/counts", response_model=InboxCountsOut)
async def inbox_counts(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_inbox_reader),
    session: AsyncSession = Depends(get_session),
) -> InboxCountsOut:
    counts: dict[InboundStatus, int] = {
        item_status: count
        for item_status, count in (
            await session.execute(
                select(InboundMessage.status, func.count())
                .where(
                    InboundMessage.family_id == family_id,
                    InboundMessage.owner_user_id == current.user.id,
                    InboundMessage.status.in_(_OPEN),
                )
                .group_by(InboundMessage.status)
            )
        ).all()
    }
    return InboxCountsOut(
        ready=counts.get(InboundStatus.ready, 0),
        held=counts.get(InboundStatus.held, 0),
        failed=counts.get(InboundStatus.failed, 0),
        paused=counts.get(InboundStatus.policy_paused, 0),
        processing=counts.get(InboundStatus.received, 0) + counts.get(InboundStatus.processing, 0),
    )


@router.get("/{item_id}", response_model=InboxItemDetailOut)
async def inbox_item(
    family_id: uuid.UUID,
    item_id: uuid.UUID,
    current: CurrentUser = Depends(require_inbox_reader),
    session: AsyncSession = Depends(get_session),
) -> InboxItemDetailOut:
    msg = await owned_item(session, family_id=family_id, user_id=current.user.id, item_id=item_id)
    if msg.status in TERMINAL_STATUSES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "item not found")
    summary = await load_matched_summary(
        session,
        msg,
        principal=current.principal,
        reason="read inbox item",
        today=account_day(current.user.timezone, datetime.datetime.now(datetime.UTC)),
    )
    base = _item_out(msg, summary)
    # What filing will accept from this caller; nothing for a private or unready item.
    can_add = (
        []
        if msg.is_private or msg.status != InboundStatus.ready
        else await record_kinds(session, current.user, family_id)
    )
    return InboxItemDetailOut(
        **base.model_dump(),
        original_from=summary.original_from,
        sent_at=summary.sent_at,
        body_text=summary.body_text,
        parts=summary.parts,
        suggestion_reason=summary.suggestion_reason,
        proposals=summary.proposals,
        can_add=can_add,
    )


async def _preview_revision(session: AsyncSession, item_id: uuid.UUID) -> tuple[Any, ...] | None:
    import hashlib

    from app.models.family_key import FamilyKey

    row = (
        await session.execute(
            select(*InboundMessage.__table__.columns).where(InboundMessage.id == item_id)
        )
    ).first()
    if row is None:
        return None
    key = (
        await session.execute(
            select(FamilyKey.id, FamilyKey.key_version).where(FamilyKey.family_id == row.family_id)
        )
    ).first()
    return tuple(
        (name, hashlib.sha256(value).digest() if isinstance(value, bytes) else value)
        for name, value in row._mapping.items()
    ), tuple(key) if key else None


async def _locked_inbox_reader(
    session: AsyncSession, family_id: uuid.UUID, current: CurrentUser
) -> None:
    """Check the reader again under the family lock, shared with the family's other reads."""
    await acquire_family_crypto_read_lock(session, family_id)
    await refresh_current_user(session, current)
    await require_family_access(family_id, current, session)
    await require_inbox_reader(family_id, current, session)


@router.get("/{item_id}/parts/{part_id}")
async def inbox_part(
    family_id: uuid.UUID,
    item_id: uuid.UUID,
    part_id: str,
    current: CurrentUser = Depends(require_inbox_reader),
    session: AsyncSession = Depends(get_session),
    scanner: MalwareScanner = Depends(get_email_in_scanner),
    redis: Any = Depends(get_redis),
) -> Response:
    from app.services.blob_codec import decompress_blob
    from app.services.inbound_mail.storage import load_raw_ciphertext

    # Every download decrypts and re-splits the whole email: closed budgets first. The
    # reader dependency above has already checked membership; the budget waits on Redis, so it
    # runs before the family crypto lock is taken, never while it is held.
    await admit_inbox_part(redis, family_id, current.user_id)
    await _locked_inbox_reader(session, family_id, current)
    # No row lock: the revision check before the answer catches a change made meanwhile.
    msg = await owned_item(session, family_id=family_id, user_id=current.user_id, item_id=item_id)
    if msg.status in TERMINAL_STATUSES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "item not found")
    if msg.status != InboundStatus.ready:
        # A held item has not been virus-scanned; nothing of it is served before Accept.
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Accept this email before opening its attachments"
        )
    summary = await load_summary(
        session, msg, principal=current.principal, reason="preview inbox part"
    )
    wanted = next(
        (
            p
            for p in summary.parts
            if p.part_id == part_id
            and p.kind == "attachment"
            and not p.infected
            and not p.drop_reason
        ),
        None,
    )
    if wanted is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "attachment not found")
    revision = await _preview_revision(session, item_id)
    private = msg.is_private
    blob = await load_raw_ciphertext(session, msg)
    if not blob:
        raise HTTPException(404, "attachment not found")
    async with open_family_cipher(
        session, family_id, current.principal, reason="preview inbox part", for_write=False
    ) as cipher:
        compressed = cipher.decrypt(blob, context=msg.aad_context("raw_ciphertext"))
    await session.commit()
    with _part_split_slot():
        raw = await asyncio.to_thread(decompress_blob, compressed)
        split = await split_isolated(raw, include_data=True)
    part = next((p for p in split.parts if p.part_id == part_id and p.data is not None), None)
    if part is None or part.data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "attachment not found")
    if private:
        # Private processing is structural only. Scan now, before returning bytes;
        # opaque extension-preserving names keep scanner logs free of mail metadata.
        await scan_uploads(
            scanner,
            [(processing_name(part.filename, part.content_type), part.data)],
            session,
            family_id,
            current.user_id,
        )
    await _locked_inbox_reader(session, family_id, current)
    if await _preview_revision(session, item_id) != revision:
        raise HTTPException(409, "This email changed. Please open it again.")
    from app.services.file_safety import file_response_headers

    safety = classify_file(part.filename, part.content_type, part.data[:SIGNATURE_BYTES])
    # MIME part IDs are positional strings, not UUIDs. Derive one opaque stable identity
    # within this server-owned message identity; never use an attachment name in a path.
    file_id = uuid.uuid5(item_id, part_id)
    return Response(
        content=part.data,
        media_type=safety.content_type,
        headers=file_response_headers(file_id, safety, download=True),
    )


@router.post("/{item_id}/accept", response_model=InboxItemOut)
async def accept_inbox_item(
    family_id: uuid.UUID,
    item_id: uuid.UUID,
    req: InboxAcceptRequest,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> InboxItemOut:
    msg = await accept_item(
        session,
        family_id=family_id,
        user_id=current.user.id,
        item_id=item_id,
        always_trust=req.always_trust,
        principal=current.principal,
    )
    await session.commit()
    await _wake(redis)
    await publish_change(redis, family_id, "inbox")
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    await require_target_policy(
        session, PolicyActor(current.user_id), family_id, None, PolicyAction("write", "family")
    )
    msg = await owned_item(
        session, family_id=family_id, user_id=current.user_id, item_id=item_id, lock=True
    )
    summary = await load_summary(
        session, msg, principal=current.principal, reason="read inbox item"
    )
    return _item_out(msg, summary)


@router.post("/{item_id}/discard", status_code=status.HTTP_204_NO_CONTENT)
async def discard_inbox_item(
    family_id: uuid.UUID,
    item_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> Response:
    await discard_item(
        session,
        family_id=family_id,
        user_id=current.user.id,
        item_id=item_id,
        principal=current.principal,
    )
    await session.commit()
    await publish_change(redis, family_id, "inbox")
    await publish_change(redis, family_id, "notifications")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{item_id}/retry", response_model=InboxItemOut)
async def retry_inbox_item(
    family_id: uuid.UUID,
    item_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> InboxItemOut:
    # Sealing a fresh copy for the worker decrypts the whole email, as an attachment does.
    await admit_inbox_part(redis, family_id, current.user_id)
    msg = await retry_item(
        session,
        family_id=family_id,
        user_id=current.user.id,
        item_id=item_id,
        principal=current.principal,
    )
    await session.commit()
    await _wake(redis)
    await publish_change(redis, family_id, "inbox")
    return _item_out(msg, None)
