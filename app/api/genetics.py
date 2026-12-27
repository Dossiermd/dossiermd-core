"""Structured genetics endpoints — variant records (gene, classification, …).

Variant data is Tier-2 by default (the most identifying data class); everything
clinical is Tier-1 and decrypted only through the audited boundary. This surface
is deliberately isolated: genetics never feeds report_share / hereditary / rag /
sharing / global search — it rides only the owner's portable archive.
"""

from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_flag,
    require_locked_family_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.genetics import GeneticVariant
from app.realtime import publish_change
from app.schemas import GeneticVariantCreate, GeneticVariantOut, GeneticVariantUpdate
from app.schemas.read_budgets import HISTORY_RESPONSES
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.security.locks import acquire_family_crypto_lock
from app.services.feature_flags import PolicyAction
from app.services.genetics import create_variant, variant_payload
from app.services.history_pages import (
    CURSOR_MAX_CHARS,
    history_scope,
    read_history_page,
    set_next_cursor,
)
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT

router = APIRouter(
    prefix="/families/{family_id}",
    tags=["genetics"],
    # Held back from launch (see KNOWN_FLAGS). Router-level, so every route in this
    # module is gated — a new endpoint here cannot forget it.
    dependencies=[Depends(require_flag("genetics"))],
)


def _out(v: GeneticVariant, data: dict) -> GeneticVariantOut:
    return GeneticVariantOut(
        id=v.id,
        member_id=v.member_id,
        tested_on=v.tested_on,
        exclude_from_processing=v.exclude_from_processing,
        gene=data.get("gene", ""),
        variant=data.get("variant"),
        zygosity=data.get("zygosity"),
        classification=data.get("classification"),
        condition=data.get("condition"),
        lab=data.get("lab"),
        notes=data.get("notes"),
        created_at=v.created_at,
    )


def _decrypt(cipher: FamilyCipher, v: GeneticVariant) -> dict:
    return json.loads(
        cipher.decrypt_str(v.payload_ciphertext, context=v.aad_context("payload_ciphertext"))
    )


@router.get(
    "/genetic-variants", response_model=list[GeneticVariantOut], responses=HISTORY_RESPONSES
)
async def list_variants(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[GeneticVariantOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id, allow_missing=True)
    where = [GeneticVariant.family_id == family_id]
    if member_id is not None:
        where.append(GeneticVariant.member_id == member_id)
    page = await read_history_page(
        session,
        model=GeneticVariant,
        where=where,
        date_key=GeneticVariant.created_at,
        date_kind="datetime",
        scope=history_scope("genetic-variants", family_id, member=member_id),
        limit=limit,
        cursor=cursor,
        ciphertext=[GeneticVariant.payload_ciphertext],
    )
    set_next_cursor(response, page)
    rows = page.items
    if not rows:
        return []
    out: list[GeneticVariantOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read genetic variants", for_write=False
    ) as cipher:
        for v in rows:
            try:
                out.append(_out(v, _decrypt(cipher, v)))
            except PrivateSlotUnavailableError:
                if cipher._dk_private is None:
                    continue
                raise
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.genetic_variant_read,
        family_id=family_id,
        resource=str(member_id) if member_id else "all",
    )
    await session.commit()
    return out


@router.post(
    "/genetic-variants",
    response_description="Original create result or previously committed acknowledgement",
    response_model=GeneticVariantOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_genetic_variant(
    family_id: uuid.UUID,
    request: Request,
    req: GeneticVariantCreate,
    _flag: CurrentUser = Depends(require_flag("genetics", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_locked_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> GeneticVariantOut:
    await get_member(session, family_id, req.member_id)
    principal = current.principal
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("genetic_variant", family_id),
        resource=GeneticVariant,
        subject={GeneticVariant.member_id: req.member_id},
    )
    if isinstance(reservation, Replayed):
        row = await session.get(GeneticVariant, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "genetic variant not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        async with open_family_cipher(
            session, family_id, principal, reason="read genetic variants"
        ) as cipher:
            result = _out(row, _decrypt(cipher, row))
        await session.commit()
        return result
    variant = await create_variant(
        session,
        family_id=family_id,
        member_id=req.member_id,
        tested_on=req.tested_on,
        exclude_from_processing=req.exclude_from_processing,
        principal=current.principal,
        gene=req.gene,
        variant=req.variant,
        zygosity=req.zygosity,
        classification=req.classification,
        condition=req.condition,
        lab=req.lab,
        notes=req.notes,
    )
    if reservation is not None:
        reservation.resource_id = variant.id
    await session.commit()
    await publish_change(redis, family_id, "genetics")
    return _out(
        variant,
        variant_payload(
            gene=req.gene,
            variant=req.variant,
            zygosity=req.zygosity,
            classification=req.classification,
            condition=req.condition,
            lab=req.lab,
            notes=req.notes,
        ),
    )


@router.patch("/genetic-variants/{variant_id}", response_model=GeneticVariantOut)
async def update_genetic_variant(
    family_id: uuid.UUID,
    variant_id: uuid.UUID,
    req: GeneticVariantUpdate,
    _flag: CurrentUser = Depends(require_flag("genetics", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> GeneticVariantOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    variant = await session.get(GeneticVariant, variant_id, populate_existing=True)
    if variant is None or variant.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "genetic variant not found")
    changes = req.model_dump(exclude_unset=True)
    if "tested_on" in changes:
        variant.tested_on = changes["tested_on"]
    if "exclude_from_processing" in changes and changes["exclude_from_processing"] is not None:
        variant.exclude_from_processing = changes["exclude_from_processing"]
    async with open_family_cipher(
        session, family_id, current.principal, reason="update genetic variant"
    ) as cipher:
        data = _decrypt(cipher, variant)
        if "gene" in changes and changes["gene"]:
            data["gene"] = changes["gene"]
        for key in ("variant", "zygosity", "classification", "condition", "lab", "notes"):
            if key in changes:
                if changes[key]:
                    data[key] = changes[key]
                else:
                    data.pop(key, None)
        variant.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data),
            context=variant.aad_context("payload_ciphertext"),
            private=bool(variant.exclude_from_processing),
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.genetic_variant_update,
        family_id=family_id,
        resource=str(variant.id),
    )
    await session.commit()
    await publish_change(redis, family_id, "genetics")
    return _out(variant, data)


@router.delete("/genetic-variants/{variant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_genetic_variant(
    family_id: uuid.UUID,
    variant_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("genetics", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    variant = await session.get(GeneticVariant, variant_id)
    if variant is None or variant.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "genetic variant not found")
    await session.delete(variant)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.genetic_variant_delete,
        family_id=family_id,
        resource=str(variant_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "genetics")
