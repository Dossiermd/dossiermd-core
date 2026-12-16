"""Lab panels & results, read-only in v1."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import lab as lab_api
from app.db import get_session
from app.deps import ApiCaller, require_scope
from app.schemas import LabPanelOut
from app.schemas.read_budgets import HISTORY_RESPONSES
from app.services.history_pages import (
    CURSOR_MAX_CHARS,
    set_next_cursor,
)
from app.services.lab import list_panels_page
from app.services.members import get_member
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT

router = APIRouter(tags=["v1-labs"])


@router.get("/labs", response_model=list[LabPanelOut], responses=HISTORY_RESPONSES)
async def list_labs(
    response: Response,
    member_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    caller: ApiCaller = Depends(require_scope("labs:read")),
    session: AsyncSession = Depends(get_session),
) -> list[LabPanelOut]:
    if member_id is not None:
        await get_member(session, caller.family_id, member_id, allow_missing=True)
    # Private sources are filtered in SQL BEFORE the page limit.
    page = await list_panels_page(
        session,
        caller.family_id,
        member_id,
        caller.principal,
        route="v1-labs",
        limit=limit,
        cursor=cursor,
        exclude_private=True,
    )
    set_next_cursor(response, page)
    return [lab_api._panel_out(p, c, r) for p, c, r in page.items]
