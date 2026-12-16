"""Calendar events & reminders. Shared calendar reads/writes
with linked-private-resource filtering before decryption and pagination for PAT egress."""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import schedule as schedule_api
from app.api.v1.state import get_v1_redis
from app.db import get_session
from app.deps import ApiCaller, require_scope
from app.models.schedule import EventStatus
from app.schemas import EventCreate, EventOut

router = APIRouter(tags=["v1-events"])


@router.get("/events", response_model=list[EventOut])
async def list_events(
    member_id: uuid.UUID | None = Query(default=None),
    status_filter: EventStatus | None = Query(default=None, alias="status"),
    start: datetime.date | None = Query(default=None),
    end: datetime.date | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1, le=2000),
    caller: ApiCaller = Depends(require_scope("events:read")),
    session: AsyncSession = Depends(get_session),
) -> list[EventOut]:
    events = await schedule_api._list_calendar_events(
        family_id=caller.family_id,
        member_id=member_id,
        event_status=status_filter,
        start=start,
        end=end,
        limit=limit,
        current=caller.as_current_user(),
        session=session,
        exclude_private=True,
    )
    return [
        event.model_copy(update={"supplement_id": None, "treatment_cycle_id": None})
        for event in events
    ]


@router.post("/events", response_model=EventOut, status_code=status.HTTP_201_CREATED)
async def create_event(
    req: EventCreate,
    request: Request,
    caller: ApiCaller = Depends(require_scope("events:write")),
    session: AsyncSession = Depends(get_session),
) -> EventOut:
    # app.api.schedule.create_calendar_event validates member_id against family_id itself.
    event = await schedule_api._create_calendar_event(
        family_id=caller.family_id,
        req=req,
        request=request,
        current=caller.as_current_user(),
        session=session,
        redis=get_v1_redis(),
        exclude_private=True,
    )
    return event.model_copy(update={"supplement_id": None, "treatment_cycle_id": None})
