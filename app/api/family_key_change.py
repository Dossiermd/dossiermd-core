"""An owner changes the family's keys, usually after somebody who held them has left.

The device does the key work: it makes the new keys, a new recovery phrase, and a sealed copy for
every member who holds the current keys. The server re-encrypts in a background job
(``app/services/key_change.py``) while it holds both sets of keys in memory.
"""

from __future__ import annotations

import binascii
import datetime
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import (
    admit_authenticated,
    prepare_reauth,
    reauth_passkey,
    recheck_owner_session,
    recheck_reauth,
)
from app.api.family_erase import require_family_owner
from app.api.opaque_auth import _ESCROW_V4_BLOB_LEN, _decode_b64_exact, require_valid_escrow
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_dispatcher,
    get_redis,
    get_redis_degraded,
    require_flag,
)
from app.models.family_key import FamilyKey
from app.models.family_key_change import FamilyKeyChange
from app.schemas.family_key_change import (
    FamilyKeyChangeAttempt,
    FamilyKeyChangeIn,
    FamilyKeyChangeOut,
)
from app.security.boundary import CUSTODY_TNO_V3
from app.security.grant_context import (
    open_new_keys_grant,
    resolve_vault_bundle_for_family,
    vault_locked_exception,
)
from app.security.locks import acquire_family_crypto_lock
from app.security.opaque import b64u_decode
from app.security.rotation import KeyChangeRefused, check_tno_key_change
from app.security.vault_grant import VaultKeyBundle
from app.security.worker_ticket import (
    KEY_CHANGE_NEW,
    KEY_CHANGE_OLD,
    ensure_sealing_key,
    seal_vault_ticket,
)
from app.services import auth_links
from app.services.api_key import lock_credential_user
from app.services.device_hold import require_settled_device
from app.services.key_change import FLAG, pack_payload, start_key_change
from app.services.ratelimit import auth_finish
from app.services.retry_errors import AUTH_RESPONSES
from app.tasks import TaskDispatcher

router = APIRouter(
    prefix="/families/{family_id}/key-change",
    tags=["family-key-change"],
    responses=AUTH_RESPONSES,
    dependencies=[Depends(require_flag(FLAG))],
)

_REFUSED = {
    "members_changed": "The people in your family changed. Please start again.",
    "keys_changed": "Your family's keys have already changed. Please start again.",
    "invalid": "This key change could not be checked. Please start again.",
}
_IN_PROGRESS = {
    "code": "key_change_in_progress",
    "message": "A change of your family's keys is already waiting. Please wait for it to finish.",
}


@router.get("", response_model=FamilyKeyChangeOut)
async def get_family_key_change(
    family_id: uuid.UUID,
    request: Request,
    current: CurrentUser = Depends(require_family_owner),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> FamilyKeyChangeOut:
    """Whether a key change is recommended, and how the latest one is going. Owner only."""
    reservation = await admit_authenticated(redis, current, request, "security_read")
    try:
        return await _status(session, family_id)
    finally:
        await auth_finish(redis, reservation, outcome="passed")


@router.post("", response_model=FamilyKeyChangeOut, status_code=status.HTTP_202_ACCEPTED)
async def request_family_key_change(
    request: Request,
    family_id: uuid.UUID,
    req: FamilyKeyChangeIn,
    current: CurrentUser = Depends(require_family_owner),
    session: AsyncSession = Depends(get_session),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> FamilyKeyChangeOut:
    """Ask for the family's keys to be changed to the ones this device made. Owner only, with
    the current password and second factor, under a full `X-Vault-Grant` for the current keys.

    The work runs in the background and is all or nothing: poll the GET. Show the new recovery
    phrase only once the attempt is `done`; until then the old one is still the family's."""
    earlier = await _status(session, family_id)
    if earlier.attempt is not None and earlier.attempt.attempt_id == req.attempt_id:
        return earlier
    await require_settled_device(session, current)
    sent: dict[str, Any] = {
        "new_pub_vault_sig": _decode(req.new_pub_vault_sig),
        "new_pub_vault_private_sig": _decode(req.new_pub_vault_private_sig),
        "member_wraps": {
            copy.user_id: (
                _decode(copy.sealed_to),
                _decode(copy.wrapped_vk),
                _decode(copy.signature),
            )
            for copy in req.member_copies
        },
        "recovery_wrapped": _decode(req.recovery_wrapped),
        "recovery_escrow": (
            _decode_b64_exact(req.recovery_hsm_wrapped, _ESCROW_V4_BLOB_LEN, "recovery_hsm_wrapped")
            if req.recovery_hsm_wrapped is not None
            else None
        ),
    }
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "recovery_reissue",
        req.password,
        req.totp_code,
        family_id=family_id,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )
    if sent["recovery_escrow"] is not None:
        await require_valid_escrow(current.user, family_id, sent["recovery_escrow"])
    await ensure_sealing_key()
    await session.rollback()  # the family lock comes first in the transaction that writes

    old_keys = resolve_vault_bundle_for_family(family_id)
    try:
        new_keys = open_new_keys_grant(req.new_keys, family_id=family_id)
        try:
            await acquire_family_crypto_lock(session, family_id, blocking=True)
            current.user = await lock_credential_user(
                session, current.user_id, token_version=current.token_version
            )
            await require_family_owner(family_id, current, session)
            await recheck_owner_session(session, current, proof)
            link_epoch = auth_links.auth_credential_epoch(current.user)
            await recheck_reauth(session, current.user, proof)
            key_row = await session.scalar(
                select(FamilyKey)
                .where(FamilyKey.family_id == family_id)
                .execution_options(populate_existing=True)
            )
            if key_row is None or key_row.custody_mode != CUSTODY_TNO_V3:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "family key not found")
            _require_replacement(old_keys, new_keys, key_row)
            try:
                await check_tno_key_change(
                    session,
                    key_row,
                    new_keys=new_keys,
                    actor_id=current.user_id,
                    **sent,
                )
            except KeyChangeRefused as exc:
                raise _refusal(exc.code) from None
            row = await session.get(FamilyKeyChange, family_id, populate_existing=True)
            if row is None:
                row = FamilyKeyChange(family_id=family_id)
                session.add(row)
            elif row.status in ("pending", "running") or row.stale_refs is not None:
                # Also while the last change's old files are still being deleted.
                raise HTTPException(status.HTTP_409_CONFLICT, _IN_PROGRESS)
            row.attempt_id = req.attempt_id
            row.requested_by = current.user_id
            row.requested_token_version = current.user.token_version
            row.status, row.error = "pending", None
            row.status_at = datetime.datetime.now(datetime.UTC)
            row.target_epoch = new_keys.key_epoch
            row.payload = pack_payload(**sent)
            old_ticket = seal_vault_ticket(
                old_keys, purpose=KEY_CHANGE_OLD, resource_id=req.attempt_id, allow_private=True
            )
            new_ticket = seal_vault_ticket(
                new_keys, purpose=KEY_CHANGE_NEW, resource_id=req.attempt_id, allow_private=True
            )
            await session.commit()
        finally:
            new_keys.zeroize()
    finally:
        old_keys.zeroize()
    # Straight after the commit: these tickets are the only copies.
    await start_key_change(
        getattr(dispatcher, "_pool", None), family_id, req.attempt_id, old_ticket, new_ticket
    )
    await auth_links.invalidate_changed_auth_links(redis, current.user, link_epoch)
    return await _status(session, family_id)


def _refusal(code: str) -> HTTPException:
    detail = {"code": f"key_change_{code}", "message": _REFUSED[code]}
    if code == "invalid":
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)
    return HTTPException(status.HTTP_409_CONFLICT, detail)


def _decode(value: str) -> bytes:
    try:
        return b64u_decode(value)
    except (binascii.Error, ValueError):
        raise _refusal("invalid") from None


def _require_replacement(old: VaultKeyBundle, new: VaultKeyBundle, row: FamilyKey) -> None:
    """Both sets are whole, the old one is the family's, and no key is used again."""
    if old.key_epoch != row.key_epoch:
        raise _refusal("keys_changed")
    old_values, new_values = (
        [k.dk_standard, k.dk_private, k.priv_vault_seed, k.priv_vault_private_seed]
        for k in (old, new)
    )
    if None in old_values:
        raise vault_locked_exception(
            family_id=row.family_id, message="Full vault unlock required to change the keys."
        )
    if None in new_values or any(value in old_values for value in new_values):
        raise _refusal("invalid")


async def _status(session: AsyncSession, family_id: uuid.UUID) -> FamilyKeyChangeOut:
    recommended_at = await session.scalar(
        select(FamilyKey.rotation_recommended_at).where(FamilyKey.family_id == family_id)
    )
    row = await session.get(FamilyKeyChange, family_id, populate_existing=True)
    return FamilyKeyChangeOut(
        recommended=recommended_at is not None,
        attempt=FamilyKeyChangeAttempt.model_validate(row, from_attributes=True) if row else None,
    )
