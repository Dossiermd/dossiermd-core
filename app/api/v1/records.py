"""Medical records (read-only in v1). Deliberately filters
Tier-2 (exclude_from_processing) records, treating third-party API access as an
egress/agent path (the same posture as report_share.py/rag/indexer.py),
UNLIKE the in-app session endpoint (app.api.records.list_records), which shows a
user their own private records. Filtering happens at the SQL layer so a Tier-2
record is never even decrypted for this surface.
"""

from __future__ import annotations

import asyncio
import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.records import _decrypt_concept, _decrypt_details, _to_out
from app.audit.log import record_audit
from app.db import get_session
from app.deps import OFFSET_MAX, ApiCaller, require_scope
from app.models.audit import AuditAction
from app.models.record import MedicalRecord
from app.schemas import RecordOut
from app.security.boundary import open_family_cipher
from app.services.members import get_member
from app.services.private_egress import source_predicate

router = APIRouter(tags=["v1-records"])


@router.get("/records", response_model=list[RecordOut])
async def list_records(
    member_id: uuid.UUID | None = Query(default=None),
    record_type: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=10000),
    offset: int | None = Query(default=None, ge=0, le=OFFSET_MAX),
    caller: ApiCaller = Depends(require_scope("records:read")),
    session: AsyncSession = Depends(get_session),
) -> list[RecordOut]:
    if member_id is not None:
        await get_member(session, caller.family_id, member_id, allow_missing=True)
    stmt = select(MedicalRecord).where(
        MedicalRecord.family_id == caller.family_id,
        source_predicate("medical_records", family_id=caller.family_id),
    )
    if member_id is not None:
        stmt = stmt.where(MedicalRecord.member_id == member_id)
    if record_type is not None:
        stmt = stmt.where(MedicalRecord.record_type == record_type)
    stmt = stmt.order_by(
        MedicalRecord.occurred_on.desc().nulls_last(), MedicalRecord.created_at.desc()
    )
    if offset is not None:
        stmt = stmt.offset(offset)
    stmt = stmt.limit(limit)
    records = list((await session.execute(stmt)).scalars())

    out: list[RecordOut] = []
    if records:
        async with open_family_cipher(
            session, caller.family_id, caller.principal, reason="api: list records"
        ) as cipher:

            def _decrypt_all() -> list[RecordOut]:
                decoded: list[RecordOut] = []
                for r in records:
                    title = cipher.decrypt_str(
                        r.title_ciphertext, context=r.aad_context("title_ciphertext")
                    )
                    body = (
                        cipher.decrypt_str(
                            r.body_ciphertext, context=r.aad_context("body_ciphertext")
                        )
                        if r.body_ciphertext
                        else None
                    )
                    code, code_display = _decrypt_concept(cipher, r)
                    details = _decrypt_details(cipher, r)
                    decoded.append(
                        _to_out(
                            r,
                            title=title,
                            body=body,
                            code=code,
                            code_display=code_display,
                            details=details,
                        )
                    )
                return decoded

            out = await asyncio.to_thread(_decrypt_all)
        await record_audit(
            session,
            actor_type=caller.principal.actor_type,
            actor_id=caller.principal.actor_id,
            action=AuditAction.record_read,
            family_id=caller.family_id,
            reason=f"api: listed {len(out)} records",
        )
    return out
