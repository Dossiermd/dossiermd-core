# app/services/inbound_mail/storage.py
"""Email in — the raw forwarded email at rest.

Stored exactly like a meal photo (app/services/meal_photo.py): compressed, encrypted under
the family DEK with AAD ``inbound:<id>``, and either in the deferred ``raw_ciphertext`` column
(``DM_BLOB_BACKEND=db``, the default) or in the blob store under ``raw_storage_ref``. The
column names are what the DEK-rotation registry (app/security/rotation.py) re-encrypts.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inbound_mail import InboundMessage
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.blob_codec import decompress_blob
from app.services.blob_mutation import defer_blob_delete, stage_blob
from app.services.blobstore import BACKEND_DB, BlobNotFound, get_blob_store, new_ref
from app.services.inbound_mail.constants import INBOUND_PRINCIPAL

logger = logging.getLogger("mm.inbound_mail")


async def put_raw(msg: InboundMessage, ciphertext: bytes) -> None:
    """Place already-encrypted bytes. The caller flushed ``msg`` (its id is the AAD)."""
    store = get_blob_store()
    if store.backend != BACKEND_DB:
        ref = new_ref(msg.family_id)
        # Track the new ref before I/O so a write-then-failure can be cleaned up.
        msg.raw_storage_ref = ref
        # Cancelling a to_thread-backed store doesn't stop its physical write. Drain
        # it before receive rolls back/deletes the ref, or it can recreate the blob.
        write = asyncio.create_task(store.put(ref, ciphertext))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            await write
            raise
        msg.raw_storage_backend = store.backend
        msg.raw_ciphertext = None
    else:
        msg.raw_ciphertext = ciphertext
        msg.raw_storage_backend = store.backend
        msg.raw_storage_ref = None


async def replace_raw(session: AsyncSession, msg: InboundMessage, ciphertext: bytes) -> None:
    """Store a re-encrypted original in place of the old one. The row changes only once the new
    file is written, and the old file is queued for deletion."""
    store = get_blob_store()
    old_backend, old_ref = msg.raw_storage_backend, msg.raw_storage_ref
    if store.backend != BACKEND_DB:
        msg.raw_storage_ref = await stage_blob(
            session,
            store=store,
            ref=new_ref(msg.family_id),
            data=ciphertext,
            family_id=msg.family_id,
            column=InboundMessage.raw_storage_ref,
        )
        msg.raw_ciphertext = None
    else:
        msg.raw_ciphertext = ciphertext
        msg.raw_storage_ref = None
    msg.raw_storage_backend = store.backend
    defer_blob_delete(session, backend=old_backend, ref=old_ref)


async def load_raw_ciphertext(session: AsyncSession, msg: InboundMessage) -> bytes | None:
    """Backend-aware fetch of the still-encrypted bytes; None once purged."""
    if msg.raw_storage_backend != BACKEND_DB or msg.raw_storage_ref:
        if not msg.raw_storage_ref:
            return None
        try:
            return await get_blob_store().get(msg.raw_storage_ref)
        except BlobNotFound:
            return None
    return (
        await session.execute(
            select(InboundMessage.raw_ciphertext).where(InboundMessage.id == msg.id)
        )
    ).scalar_one_or_none()


async def decrypt_raw(
    session: AsyncSession,
    msg: InboundMessage,
    *,
    reason: str,
    principal: Principal = INBOUND_PRINCIPAL,
) -> bytes:
    """The original RFC 822 bytes, through the audited boundary. LookupError when purged.
    User-triggered reads (part preview, filing) pass the user's principal."""
    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3
    from app.security.grant_context import peek_vault_bundle_for_family

    custody = await session.scalar(
        select(FamilyKey.custody_mode).where(FamilyKey.family_id == msg.family_id)
    )
    unlocked = peek_vault_bundle_for_family(msg.family_id)
    if unlocked is not None:
        unlocked.zeroize()
    if custody == CUSTODY_TNO_V3 and unlocked is None:
        staging = await session.scalar(
            select(InboundMessage.worker_staging_envelope).where(InboundMessage.id == msg.id)
        )
        if staging:
            from app.security.worker_ticket import (
                WorkerTicketError,
                ensure_opening_key,
                open_worker_staging_blob,
            )

            await ensure_opening_key(staging)
            try:
                return await asyncio.to_thread(
                    lambda: decompress_blob(
                        open_worker_staging_blob(
                            staging, expected_family_id=msg.family_id, expected_message_id=msg.id
                        )
                    )
                )
            except WorkerTicketError as exc:
                # Expired, or sealed to a worker epoch key that is gone: an explicit outcome.
                # The caller's job ends "ticket_unusable" and the item shows as failed; the
                # durable copy stays for a signed-in "Try again".
                logger.warning(
                    "inbound staging envelope unusable family=%s message=%s reason=%s",
                    msg.family_id,
                    msg.id,
                    exc,
                )
                raise
    blob = await load_raw_ciphertext(session, msg)
    if not blob:
        raise LookupError("the raw email has already been purged")
    async with open_family_cipher(session, msg.family_id, principal, reason=reason) as cipher:
        return await asyncio.to_thread(
            lambda: decompress_blob(cipher.decrypt(blob, context=msg.aad_context("raw_ciphertext")))
        )


async def delete_blob_ref(ref: str | None) -> None:
    """Best-effort cleanup of a new ref whose row never committed."""
    if not ref:
        return
    try:
        await get_blob_store().delete(ref)
    except Exception:  # noqa: BLE001 - never fail a purge on the object store
        logger.warning("could not delete an inbound-mail blob")


async def delete_raw(msg: InboundMessage) -> None:
    """Clear raw DB pointers only; the caller queues the old ref for deletion.

    On rollback the existing ciphertext remains readable. This helper never deletes
    blob-store bytes because it cannot know whether the caller will commit.
    """
    msg.raw_ciphertext = None
    msg.raw_storage_ref = None
    msg.worker_staging_envelope = None
