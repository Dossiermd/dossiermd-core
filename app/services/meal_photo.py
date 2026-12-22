"""Meal photos: sanitise, encrypt at rest, decrypt through the audited boundary.

A photograph of someone's food is Tier-1 medical content — and can incidentally carry faces,
a home interior, medication packaging or (via EXIF) the restaurant's GPS coordinates. So it is
AES-GCM encrypted under the family DEK, AAD-bound to its row, and only ever read through
``open_family_cipher``. Mirrors ``app/services/photo.py`` (member profile photos), with three
differences that matter:

* **The bytes are sanitised before they are stored.** The stored artefact is always the
  sandbox's output — EXIF-stripped, downscaled, re-encoded JPEG — never the upload. The
  sanitiser fails closed; :func:`prepare_meal_photo` raises rather than storing an original.
* **One photo, many diary rows.** ``FoodEntry.meal_photo_id`` is ``SET NULL``, so deleting a
  photo never deletes the diary; :func:`delete_meal_photo_if_orphaned` is what reclaims a
  photo once its last entry is gone.
* **Encryption happens off the event loop** (``asyncio.to_thread``, the documents precedent),
  because a 1024px JPEG is meaningfully more work than an avatar.
"""

from __future__ import annotations

import asyncio
import datetime
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.nutrition import FoodEntry, Meal, MealPhoto
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.blob_codec import compress_blob, decompress_blob
from app.services.blobstore import BACKEND_DB, blob_store_for, get_blob_store, new_ref
from app.services.image_sanitize import SanitizedImage

#: Uploads we accept. Narrower than the member-photo set on purpose: an animated GIF of a meal
#: is not a use case, and every client transcodes to JPEG before upload anyway (which is also
#: what keeps HEIC working without adding a HEIF decoder to the parser surface).
ALLOWED_CONTENT_TYPES = {"image/png", "image/jpeg", "image/webp"}
MAX_MEAL_PHOTO_BYTES = 5 * 1024 * 1024  # 5 MiB


class ImageRejected(Exception):
    """The image could not be sanitised — undecodable, a pixel bomb, or a dead sandbox."""


async def prepare_meal_photo(data: bytes, *, family_id: uuid.UUID) -> SanitizedImage:
    """Sanitise already-scanned original bytes before any write or quota locks."""
    from app.services.image_sanitize import sanitize_image_sandboxed_async

    sanitized = await sanitize_image_sandboxed_async(data, family_id=family_id)
    if sanitized is None:
        raise ImageRejected("image could not be read")
    return sanitized


async def create_meal_photo(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    logged_on: datetime.date,
    meal: Meal,
    data: bytes,
    principal: Principal,
    uploaded_by_user_id: uuid.UUID | None = None,
) -> MealPhoto:
    """Compatibility wrapper for callers with no transaction or pending mutations.

    The caller has already size-capped the upload, checked the declared content type and
    malware-scanned the ORIGINAL bytes (scan first, then decode — a re-encode would launder a
    polyglot past the scanner).
    """
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise RuntimeError("prepare meal photo before locks or mutations")
    prepared = await prepare_meal_photo(data, family_id=family_id)
    return await apply_prepared_meal_photo(
        session,
        family_id=family_id,
        member_id=member_id,
        logged_on=logged_on,
        meal=meal,
        prepared=prepared,
        principal=principal,
        uploaded_by_user_id=uploaded_by_user_id,
    )


async def apply_prepared_meal_photo(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    logged_on: datetime.date,
    meal: Meal,
    prepared: SanitizedImage,
    principal: Principal,
    uploaded_by_user_id: uuid.UUID | None = None,
) -> MealPhoto:
    """Encrypt prepared JPEG bytes with a fresh key; never decode in the write phase.

    Storage admission is HERE, on the sanitized JPEG actually stored (never the
    original upload size), before the row or any blob is written."""
    from app.services.quota import admit_quota

    await admit_quota(session, family_id, new_bytes=len(prepared.jpeg))
    photo = MealPhoto(
        id=uuid.uuid4(),
        family_id=family_id,
        member_id=member_id,
        logged_on=logged_on,
        meal=meal,
        image_content_type=prepared.content_type,
        uploaded_by_user_id=uploaded_by_user_id,
    )
    store = get_blob_store()
    async with open_family_cipher(
        session, family_id, principal, reason="store meal photo", for_write=True
    ) as cipher:
        # Compress before encrypt (ciphertext is incompressible); a JPEG is already
        # compressed, so this costs one discarded pass and stores the bytes raw.
        ciphertext = await asyncio.to_thread(
            lambda: cipher.encrypt(
                compress_blob(prepared.jpeg), context=photo.aad_context("image_ciphertext")
            )
        )
    session.add(photo)
    if store.backend != BACKEND_DB:
        from app.services.blob_mutation import stage_blob

        ref = await stage_blob(
            session,
            store=store,
            ref=new_ref(family_id),
            data=ciphertext,
            family_id=family_id,
            column=MealPhoto.image_storage_ref,
        )
        photo.image_storage_ref = ref
        photo.image_storage_backend = store.backend
        photo.image_ciphertext = None
    else:
        photo.image_ciphertext = ciphertext
        photo.image_storage_backend = store.backend
        photo.image_storage_ref = None
    # The STORED size, not the upload size: the quota must meter what we keep, or it
    # over-charges by the downscale ratio and disagrees with the archive.
    photo.image_size_bytes = len(prepared.jpeg)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.meal_photo_set,
        family_id=family_id,
        resource=str(photo.id),
    )
    return photo


async def load_meal_photo_ciphertext(session: AsyncSession, photo: MealPhoto) -> bytes | None:
    """Backend-aware fetch of the (still-encrypted) bytes — for cold egress paths (backup,
    archive). Mirrors :func:`app.services.photo.load_photo_ciphertext`: a legacy "db" row reads
    unchanged even when the active backend is an object store."""
    if photo.image_storage_backend != BACKEND_DB or photo.image_storage_ref:
        ref = photo.image_storage_ref
        if not ref:  # offloaded row with no ref = nothing to read
            return None
        return await get_blob_store().get(ref)
    return (
        await session.execute(select(MealPhoto.image_ciphertext).where(MealPhoto.id == photo.id))
    ).scalar_one_or_none()


async def read_meal_photo(
    session: AsyncSession, photo: MealPhoto, principal: Principal, *, audit: bool = True
) -> bytes:
    """Decrypt a meal photo through the audited boundary."""
    blob = await load_meal_photo_ciphertext(session, photo)
    if blob is None:
        raise ImageRejected("photo bytes are missing")
    async with open_family_cipher(
        session, photo.family_id, principal, reason="read meal photo"
    ) as cipher:
        plaintext = decompress_blob(
            cipher.decrypt(blob, context=photo.aad_context("image_ciphertext"))
        )
    from app.services.file_safety import SIGNATURE_BYTES, classify_file

    if (
        classify_file("photo.jpg", "image/jpeg", plaintext[:SIGNATURE_BYTES]).preview_kind
        != "image"
    ):
        raise ImageRejected("photo bytes are unavailable")
    if audit:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.meal_photo_read,
            family_id=photo.family_id,
            resource=str(photo.id),
        )
    return plaintext


def _delete_photo_blob(session: AsyncSession, photo: MealPhoto) -> None:
    """Delete the stored object once the transaction deleting its row commits."""
    if photo.image_storage_backend != BACKEND_DB and photo.image_storage_ref:
        from app.services.blob_mutation import defer_blob_delete

        defer_blob_delete(
            session,
            store=blob_store_for(photo.image_storage_backend),
            ref=photo.image_storage_ref,
        )


async def delete_meal_photo(session: AsyncSession, photo: MealPhoto, principal: Principal) -> None:
    """Delete a photo row AND its blob. Referencing diary rows keep their data (SET NULL)."""
    _delete_photo_blob(session, photo)
    family_id, photo_id = photo.family_id, photo.id
    await session.delete(photo)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.meal_photo_delete,
        family_id=family_id,
        resource=str(photo_id),
    )


async def is_meal_photo_confirmed(session: AsyncSession, photo_id: uuid.UUID) -> bool:
    """True once at least one diary row references this photo — i.e. a confirm card saved it.

    An UNCONFIRMED photo is a scratch upload: it exists only to back the rows the user is
    about to save, and nothing else in the product reads its ``logged_on``/``meal``.
    """
    return bool(
        (
            await session.execute(
                select(func.count())
                .select_from(FoodEntry)
                .where(FoodEntry.meal_photo_id == photo_id)
            )
        ).scalar_one()
    )


async def delete_meal_photo_if_orphaned(
    session: AsyncSession, photo_id: uuid.UUID, principal: Principal
) -> None:
    """Reclaim a photo once nothing references it — called when a diary row is deleted.

    The FK is ``SET NULL``, so without this a confirmed photo would outlive its last entry
    forever, holding storage quota for data the user believes they deleted.
    """
    photo = await session.get(MealPhoto, photo_id)
    if photo is None:
        return
    if not await is_meal_photo_confirmed(session, photo_id):
        await delete_meal_photo(session, photo, principal)


async def prune_orphan_meal_photos(session: AsyncSession, *, older_than_hours: int = 24) -> int:
    """Sweep photos that were uploaded but never confirmed (the user abandoned the card).

    Deletes the stored object too — for an object-store backend a row delete alone leaks the
    blob forever. Returns how many were reclaimed.
    """
    cutoff = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=older_than_hours)
    referenced = select(FoodEntry.meal_photo_id).where(FoodEntry.meal_photo_id.is_not(None))
    orphans = list(
        (
            await session.execute(
                select(MealPhoto).where(
                    MealPhoto.created_at < cutoff, MealPhoto.id.not_in(referenced)
                )
            )
        ).scalars()
    )
    for photo in orphans:
        _delete_photo_blob(session, photo)
        await session.delete(photo)
    return len(orphans)
