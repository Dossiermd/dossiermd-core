"""Bodies for ``POST /events/{id}/resolve``, which names the occurrence it resolves."""

import uuid
from typing import Any

from app import db
from app.models.schedule import CalendarEvent


async def resolve_body(event_id: str | uuid.UUID, status: str = "completed") -> dict[str, Any]:
    """What a client that has just loaded the event sends."""
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, uuid.UUID(str(event_id)))
        assert event is not None
        return {"status": status, "scheduled_for": event.scheduled_for.isoformat()}
