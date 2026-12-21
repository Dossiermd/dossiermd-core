"""Care team directory endpoints.

Everything identifying (name, specialty, contact) is Tier-1 — the server can't
(and shouldn't) filter or group by specialty; clients do it over the decrypted
list. See app/models/care_provider.py.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import AUDIT_FIXED_REASON, record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_locked_family_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.care_provider import CareProvider, CareProviderRecordLink
from app.models.record import MedicalRecord
from app.realtime import publish_change
from app.schemas import (
    CareProviderCreate,
    CareProviderOut,
    CareProviderUpdate,
    CareProviderValidationErrorOut,
)
from app.schemas.read_budgets import HISTORY_RESPONSES
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.services.care_team import (
    InvalidEmergencyContact,
    InvalidProviderName,
    create_provider,
    provider_payload,
    provider_record_ids,
    provider_roles,
    set_provider_records,
    validate_emergency_contact,
)
from app.services.history_pages import (
    CURSOR_MAX_CHARS,
    child_cost,
    history_scope,
    read_history_page,
    set_next_cursor,
)
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT

router = APIRouter(prefix="/families/{family_id}", tags=["care-team"])

_WRITE_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"description": "Care provider, member or linked record not found"},
    422: {
        "model": CareProviderValidationErrorOut,
        "description": "Invalid provider fields or incomplete emergency contact",
    },
}


def _out(p: CareProvider, data: dict, record_ids: list[uuid.UUID] | None = None) -> CareProviderOut:
    return CareProviderOut(
        id=p.id,
        member_id=p.member_id,
        name=data.get("name", ""),
        specialty=data.get("specialty"),
        phone=data.get("phone"),
        email=data.get("email"),
        address=data.get("address"),
        notes=data.get("notes"),
        record_ids=record_ids or [],
        roles=provider_roles(data),
        contact_relationship=data.get("contact_relationship"),
        created_at=p.created_at,
    )


def _decrypt(cipher: FamilyCipher, p: CareProvider) -> dict:
    return json.loads(
        cipher.decrypt_str(p.payload_ciphertext, context=p.aad_context("payload_ciphertext"))
    )


async def _check_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID | None
) -> None:
    if member_id is None:
        return
    await get_member(session, family_id, member_id)


async def _check_records(
    session: AsyncSession, family_id: uuid.UUID, record_ids: list[uuid.UUID]
) -> None:
    """Every linked record must belong to the path family (uniform 404 — IDOR rule)."""
    if not record_ids:
        return
    wanted = set(record_ids)
    owned = set(
        (
            await session.execute(
                select(MedicalRecord.id).where(
                    MedicalRecord.id.in_(wanted), MedicalRecord.family_id == family_id
                )
            )
        ).scalars()
    )
    if wanted - owned:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "record not found")


@router.get(
    "/care-providers",
    response_model=list[CareProviderOut],
    responses={404: {"description": "Family member not found"}, **HISTORY_RESPONSES},
)
async def list_providers(
    family_id: uuid.UUID,
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[CareProviderOut]:
    if member_id is not None:
        await get_member(session, family_id, member_id)
    where = [CareProvider.family_id == family_id]
    if member_id is not None:
        where.append(CareProvider.member_id == member_id)
    page = await read_history_page(
        session,
        model=CareProvider,
        where=where,
        date_key=CareProvider.created_at,
        date_kind="datetime",
        scope=history_scope("care-providers", family_id, member=member_id),
        limit=limit,
        cursor=cursor,
        ciphertext=[CareProvider.payload_ciphertext],
        # Links load for the retained page only, counted before any is loaded.
        children=[child_cost(CareProviderRecordLink.provider_id, CareProviderRecordLink.id)],
    )
    set_next_cursor(response, page)
    rows = page.items
    if not rows:
        return []
    linked = await provider_record_ids(session, [p.id for p in rows])
    out: list[CareProviderOut] = []
    async with open_family_cipher(
        session, family_id, current.principal, reason="read care providers", for_write=False
    ) as cipher:
        for p in rows:
            out.append(_out(p, _decrypt(cipher, p), linked.get(p.id)))
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.care_provider_read,
        family_id=family_id,
        resource=str(member_id) if member_id else "all",
    )
    await session.commit()
    return out


@router.post(
    "/care-providers",
    response_description="Original create result or previously committed acknowledgement",
    response_model=CareProviderOut,
    status_code=status.HTTP_201_CREATED,
    responses=_WRITE_RESPONSES,
)
async def create_care_provider(
    family_id: uuid.UUID,
    request: Request,
    req: CareProviderCreate,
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
) -> CareProviderOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await _check_member(session, family_id, req.member_id)
    await _check_records(session, family_id, req.record_ids)
    principal = current.principal
    reservation = await reserve(
        session,
        request,
        current.user_id,
        form_endpoint("care_provider", family_id),
        resource=CareProvider,
    )
    if isinstance(reservation, Replayed):
        row = await session.get(CareProvider, reservation.resource_id, populate_existing=True)
        if row is None or row.family_id != family_id:
            raise HTTPException(404, "care provider not found")
        if row.member_id is not None:
            await get_member(session, family_id, row.member_id)
        linked = await provider_record_ids(session, [row.id])
        async with open_family_cipher(
            session, family_id, principal, reason="read care providers"
        ) as cipher:
            result = _out(row, _decrypt(cipher, row), linked.get(row.id))
        await session.commit()
        return result
    try:
        provider = await create_provider(
            session,
            family_id=family_id,
            member_id=req.member_id,
            name=req.name,
            specialty=req.specialty,
            phone=req.phone,
            email=req.email,
            address=req.address,
            notes=req.notes,
            record_ids=req.record_ids,
            roles=req.roles,
            contact_relationship=req.contact_relationship,
            principal=current.principal,
        )
    except InvalidEmergencyContact as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
    except InvalidProviderName:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "a name is required") from None
    if reservation is not None:
        reservation.resource_id = provider.id
    linked = await provider_record_ids(session, [provider.id])
    await session.commit()
    await publish_change(redis, family_id, "care-providers")
    return _out(
        provider,
        provider_payload(
            req.name,
            req.specialty,
            req.phone,
            req.email,
            req.address,
            req.notes,
            roles=req.roles,
            contact_relationship=req.contact_relationship,
        ),
        linked.get(provider.id),
    )


@router.patch(
    "/care-providers/{provider_id}",
    response_model=CareProviderOut,
    responses=_WRITE_RESPONSES,
)
async def update_care_provider(
    family_id: uuid.UUID,
    provider_id: uuid.UUID,
    req: CareProviderUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> CareProviderOut:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    provider = await session.scalar(
        select(CareProvider)
        .where(CareProvider.id == provider_id, CareProvider.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if provider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "care provider not found")
    changes = req.model_dump(exclude_unset=True)
    member_id = changes.get("member_id", provider.member_id)
    await _check_member(session, family_id, member_id)
    if changes.get("record_ids") is not None:
        await _check_records(session, family_id, changes["record_ids"])
    async with open_family_cipher(
        session, family_id, current.principal, reason=AUDIT_FIXED_REASON
    ) as cipher:
        data = _decrypt(cipher, provider)
        if "name" in changes:
            data["name"] = changes["name"]
        if "roles" in changes:
            data["roles"] = provider_roles(changes)
        for key in ("specialty", "phone", "email", "address", "notes", "contact_relationship"):
            if key in changes:
                if changes[key]:
                    data[key] = changes[key]
                else:
                    data.pop(key, None)
        try:
            validate_emergency_contact(member_id, data)
        except InvalidEmergencyContact as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
        except InvalidProviderName:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "a name is required"
            ) from None
        provider.member_id = member_id
        if changes.get("record_ids") is not None:
            await set_provider_records(session, provider, changes["record_ids"])
        provider.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data), context=provider.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.care_provider_update,
        family_id=family_id,
        resource=str(provider.id),
    )
    await session.commit()
    await publish_change(redis, family_id, "care-providers")
    linked = await provider_record_ids(session, [provider.id])
    return _out(provider, data, linked.get(provider.id))


@router.delete("/care-providers/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_care_provider(
    family_id: uuid.UUID,
    provider_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    provider = await session.get(CareProvider, provider_id)
    if provider is None or provider.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "care provider not found")
    await session.delete(provider)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.care_provider_delete,
        family_id=family_id,
        resource=str(provider_id),
    )
    await session.commit()
    await publish_change(redis, family_id, "care-providers")
