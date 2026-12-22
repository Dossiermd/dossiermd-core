"""Member profile photos: encrypt at rest, decrypt through the audited boundary.

A profile photo is identifying personal data, so it is treated like any other
Tier-1 content: AES-GCM encrypted under the family DEK (AAD-bound to the member)
and only ever decrypted via ``open_family_cipher``. Tier-0 flags (``has_photo``,
``photo_content_type``) let the UI render an avatar without unwrapping the key.
"""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.config import get_settings
from app.models.audit import AuditAction
from app.models.family import FamilyMember
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.blob_codec import compress_blob
from app.services.blob_mutation import stage_blob
from app.services.blobstore import BACKEND_DB, blob_store_for, get_blob_store, new_ref
from app.services.file_safety import SIGNATURE_BYTES, classify_file
from app.services.quota import admit_quota, lock_family
from app.services.scan_state import initial_scan_status

ALLOWED_CONTENT_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_PHOTO_BYTES = 5 * 1024 * 1024  # 5 MiB


async def set_member_photo(
    session: AsyncSession,
    member: FamilyMember,
    *,
    content_type: str,
    data: bytes,
    principal: Principal,
) -> None:
    safety = classify_file(
        "photo." + content_type.removeprefix("image/"), content_type, data[:SIGNATURE_BYTES]
    )
    if safety.content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(415, "photo must be a PNG, JPEG, WebP, or GIF image")
    with session.no_autoflush:
        await acquire_family_crypto_lock(session, member.family_id, blocking=True)
        # The family row before the person row (the binding lock order).
        await lock_family(session, member.family_id)
        member = (
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.id == member.id, FamilyMember.family_id == member.family_id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
    # Actual accepted bytes against the freshly locked row's stored size: a same-size or
    # smaller replacement fits even above a reduced quota; nothing is written on refusal.
    await admit_quota(
        session,
        member.family_id,
        new_bytes=len(data),
        replaced_bytes=member.photo_size_bytes if member.has_photo else 0,
    )
    store = get_blob_store()
    async with open_family_cipher(
        session, member.family_id, principal, reason="set member photo"
    ) as cipher:
        # Compress before encrypt (ciphertext is incompressible); opportunistic, so an
        # already-compressed JPEG/PNG is stored raw and only costs a discarded pass.
        ciphertext = cipher.encrypt(
            compress_blob(data), context=member.photo_aad("photo_ciphertext")
        )
    from app.services.file_scan import defer_file_blob_delete

    old_ref, old_backend = member.photo_storage_ref, member.photo_storage_backend
    if store.backend != BACKEND_DB:
        ref = await stage_blob(
            session,
            store=store,
            ref=new_ref(member.family_id),
            data=ciphertext,
            family_id=member.family_id,
            column=FamilyMember.photo_storage_ref,
        )
        member.photo_storage_ref = ref
        member.photo_storage_backend = store.backend
        member.photo_ciphertext = None
    else:
        member.photo_ciphertext = ciphertext
        member.photo_storage_backend = store.backend
        member.photo_storage_ref = None
    member.photo_content_type = content_type
    member.photo_size_bytes = len(data)
    member.has_photo = True
    if old_ref:
        defer_file_blob_delete(session, old_backend, old_ref)
    # A new photo has no verdict yet; the caller dispatches the scan when this is pending.
    member.photo_scan_status = initial_scan_status(get_settings())
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.member_photo_set,
        family_id=member.family_id,
        resource=str(member.id),
    )


async def load_photo_ciphertext(session: AsyncSession, member: FamilyMember) -> bytes | None:
    """Backend-aware fetch of a member's (already-encrypted) photo bytes: from the external
    blob store when ``photo_storage_backend == "fs"`` (or a ``photo_storage_ref`` is set), else
    from the deferred DB column. A legacy row (backend "db"/NULL, bytes in the column) reads
    unchanged even when the active backend is "fs" — the row's own recorded backend/ref decides.
    Returns the raw ciphertext (no decrypt — for cold egress paths), or ``None`` when there is no
    photo. Mirrors :func:`app.services.documents.load_document_blob`."""
    if member.photo_storage_backend != BACKEND_DB or member.photo_storage_ref:
        return await blob_store_for(member.photo_storage_backend).get(member.photo_storage_ref)
    return (
        await session.execute(
            select(FamilyMember.photo_ciphertext).where(FamilyMember.id == member.id)
        )
    ).scalar_one_or_none()


async def clear_member_photo(
    session: AsyncSession, member: FamilyMember, principal: Principal
) -> None:
    from app.services.file_scan import defer_file_blob_delete

    with session.no_autoflush:
        await acquire_family_crypto_lock(session, member.family_id, blocking=True)
        member = (
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.id == member.id, FamilyMember.family_id == member.family_id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
    if member.photo_storage_ref:
        defer_file_blob_delete(session, member.photo_storage_backend, member.photo_storage_ref)
    member.photo_ciphertext = None
    member.photo_storage_ref = None
    member.photo_storage_backend = "db"
    member.photo_size_bytes = 0
    member.photo_content_type = None
    member.has_photo = False
    # No photo, no scan: a pending scan job for it then finds nothing to do ("gone").
    member.photo_scan_status = None
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.member_photo_delete,
        family_id=member.family_id,
        resource=str(member.id),
    )
