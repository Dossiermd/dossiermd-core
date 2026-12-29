# app/api/inbox_filing.py
"""POST /families/{family_id}/inbox/{item_id}/file — see app/services/inbound_mail/filing.py."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import CurrentUser, get_dispatcher, get_redis, require_family_member
from app.realtime import publish_change
from app.schemas import ParserErrorOut
from app.schemas.inbound_mail import (
    InboxFileConflictResponse,
    InboxFileRequest,
    InboxFileResult,
)
from app.services.inbound_mail.filing import file_item
from app.tasks import TaskDispatcher, commit_and_run_followups

router = APIRouter(prefix="/families/{family_id}/inbox", tags=["inbox"])


@router.post(
    "/{item_id}/file",
    response_model=InboxFileResult,
    responses={
        400: {
            "model": ParserErrorOut,
            "description": (
                "File or archive could not be read safely; includes zip_password_invalid."
            ),
        },
        409: {
            "model": InboxFileConflictResponse,
            "description": "A medication needs its duplicate review, or a record changed.",
        },
        413: {
            "model": ParserErrorOut,
            "description": "Aggregate upload or decoded size limit exceeded.",
        },
        422: {
            "model": ParserErrorOut,
            "description": "Password required, incorrect non-ZIP password, or invalid form.",
        },
        503: {"model": ParserErrorOut, "description": "Retryable document processing refusal."},
    },
)
async def file_inbox_item(
    family_id: uuid.UUID,
    item_id: uuid.UUID,
    req: InboxFileRequest,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
) -> InboxFileResult:
    result = await file_item(
        session, dispatcher, family_id=family_id, current=current, item_id=item_id, req=req
    )
    await commit_and_run_followups(session)
    resources = ["documents", "events", "inbox", "notifications"]
    if result.claim_ids:
        resources.append("insurance-claims")
    if result.expense_ids:
        resources.append("medical-expenses")
    if result.supplement_ids:
        resources.append("supplements")  # its reminder events ride "events" above
    for resource in resources:
        await publish_change(redis, family_id, resource)
    return result
