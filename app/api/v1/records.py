"""Medical records (read-only in v1). Deliberately filters
Tier-2 (exclude_from_processing) records, treating third-party API access as an
egress/agent path (the same posture as report_share.py/rag/indexer.py),
UNLIKE the in-app session endpoint (app.api.records.list_records), which shows a
user their own private records. The filter lives in ``read_records_for_egress``, which
the AI-assistant connector reads through too.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import OFFSET_MAX, ApiCaller, require_scope
from app.schemas import RecordOut
from app.services.members import get_member
from app.services.records import decrypted_record_out, read_records_for_egress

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
    records, _ = await read_records_for_egress(
        session,
        caller.family_id,
        caller.principal,
        reason="api: list records",
        decode=decrypted_record_out,
        limit=limit,
        offset=offset,
        member_id=member_id,
        record_type=record_type,
    )
    return records
