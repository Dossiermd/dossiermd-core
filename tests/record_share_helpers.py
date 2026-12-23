"""Share a record with a connected family, and read it back, through the sharing service.

Hereditary propagation is the only caller of ``share_record`` in the app, so a test that
needs one plain share (or the recipient's read of it) uses these instead of a route. Both
answer as ``httpx.Response`` with the status a service refusal carries.
"""

import uuid

import httpx
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select

from app import db
from app.models.family import Membership, Role
from app.models.record import MedicalRecord
from app.models.share import SharedRecord, ShareStatus
from app.security.principal import Principal
from app.services import sharing


async def _owner(session, family_id: uuid.UUID) -> uuid.UUID:
    return await session.scalar(
        select(Membership.user_id).where(
            Membership.family_id == family_id, Membership.role == Role.owner
        )
    )


async def share_with(record_id, recipient_family_id) -> httpx.Response:
    async with db.SessionLocal() as session:
        record = await session.get(MedicalRecord, uuid.UUID(str(record_id)))
        user_id = await _owner(session, record.family_id)
        try:
            shared = await sharing.share_record(
                session,
                record=record,
                recipient_family_id=uuid.UUID(str(recipient_family_id)),
                principal=Principal.user(str(user_id)),
                shared_by_user_id=user_id,
            )
        except HTTPException as exc:
            return httpx.Response(exc.status_code, json={"detail": exc.detail})
        shared_id = str(shared.id)
        await session.commit()
    return httpx.Response(201, json={"id": shared_id})


async def read_share(recipient_family_id, shared_id) -> httpx.Response:
    recipient = uuid.UUID(str(recipient_family_id))
    async with db.SessionLocal() as session:
        shared = await session.get(SharedRecord, uuid.UUID(str(shared_id)))
        if shared is None or shared.recipient_family_id != recipient:
            return httpx.Response(404, json={"detail": "shared record not found"})
        user_id = await _owner(session, recipient)
        try:
            payload = await sharing.read_shared(session, shared, Principal.user(str(user_id)))
        except PermissionError:
            return httpx.Response(404, json={"detail": "shared record not available"})
        await session.commit()
    return httpx.Response(200, json=payload)


async def incoming_shares(recipient_family_id) -> list[dict]:
    """The active shares the recipient family's owner may read now."""
    recipient = uuid.UUID(str(recipient_family_id))
    async with db.SessionLocal() as session:
        user_id = await _owner(session, recipient)
        rows = await session.scalars(
            select(SharedRecord).where(
                SharedRecord.recipient_family_id == recipient,
                SharedRecord.status == ShareStatus.active,
            )
        )
        return [
            jsonable_encoder({"id": shared.id, "owner_family_id": shared.owner_family_id})
            for shared in list(rows)
            if await sharing.current_shared(session, shared, recipient_user_id=user_id) is not None
        ]
