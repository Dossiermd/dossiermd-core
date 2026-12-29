"""Read access to the append-only audit log.

Every privileged action — user, worker (RAG/cron/parser), or system — writes an
`AuditLog` row (see `app/audit/log.py`). This endpoint surfaces a family unit's
own activity for transparency. Reads here are intentionally *not* audited (no
recursion / log spam). User actors are resolved to a display name; worker/system
actors show their service name.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import audit_entry_fields, audit_search_sql
from app.db import get_session
from app.deps import CurrentUser, require_family_access
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family import Family
from app.models.user import User
from app.schemas import AuditEntryOut, AuditErrorOut, AuditValidationErrorOut
from app.schemas.read_budgets import HistoryReadErrorOut
from app.schemas.sessions import SessionRefusalOut
from app.services.history_pages import (
    CURSOR_MAX_CHARS,
    history_scope,
    read_history_page,
    set_next_cursor,
)
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT

router = APIRouter(prefix="/families/{family_id}", tags=["audit"])


@router.get(
    "/audit",
    response_model=list[AuditEntryOut],
    responses={
        200: {
            "model": list[AuditEntryOut],
            "description": (
                "One page of the authorized family's activity, newest first. X-Next-Cursor is "
                "present only when there is an older page; send it back as cursor= with the "
                "same filters."
            ),
        },
        401: {
            "model": AuditErrorOut | SessionRefusalOut,
            "description": "An active patient session is required.",
        },
        403: {"model": AuditErrorOut, "description": "Access to this family is denied."},
        422: {
            "model": AuditValidationErrorOut | HistoryReadErrorOut,
            "description": (
                "Invalid audit query parameters, or a cursor that is malformed or belongs to "
                "another list (invalid_history_cursor)."
            ),
        },
    },
)
async def list_audit(
    family_id: uuid.UUID,
    response: Response,
    limit: int = Query(default=HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    cursor: str | None = Query(default=None, max_length=CURSOR_MAX_CHARS),
    action: str | None = Query(default=None, description="Filter to a single AuditAction value."),
    actor: str | None = Query(
        default=None,
        description="Filter by actor: 'people' (members and connected families) or 'system'.",
    ),
    q: str | None = Query(
        default=None,
        description=(
            "Substring match (case-insensitive) on action, projected resource UUID or fixed reason."
        ),
    ),
    start: datetime.datetime | None = Query(
        default=None, description="Entries at/after this time."
    ),
    end: datetime.datetime | None = Query(default=None, description="Entries at/before this time."),
    view: Literal["all", "recent_changes"] = Query(default="all"),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[AuditEntryOut]:
    """This unit's activity, newest first. Includes user, worker, and system
    actions scoped to the family. Optional filters (action / actor / free-text / date
    range) power the dedicated Activity log page."""
    where: list[Any] = [AuditLog.family_id == family_id]
    if action:
        try:
            where.append(AuditLog.action == AuditAction(action))
        except ValueError:
            return []  # unknown action filter -> nothing
    if actor == "people":
        where.append(AuditLog.actor_type == ActorType.user)
    elif actor == "system":
        where.append(AuditLog.actor_type != ActorType.user)
    if q:
        where.append(audit_search_sql(q))
    if start is not None:
        where.append(AuditLog.created_at >= start)
    if end is not None:
        where.append(AuditLog.created_at <= end)
    if view == "recent_changes":
        where += [
            ~AuditLog.action.startswith("key_unwrap", autoescape=True),
            ~AuditLog.action.endswith("_read", autoescape=True),
        ]
    page = await read_history_page(
        session,
        model=AuditLog,
        where=where,
        date_key=AuditLog.created_at,
        date_kind="datetime",
        scope=history_scope(
            "audit", family_id, action=action, actor=actor, q=q, start=start, end=end, view=view
        ),
        limit=limit,
        cursor=cursor,
    )
    set_next_cursor(response, page)
    rows = page.items

    # Resolve user actors to display names in one query.
    user_ids: set[uuid.UUID] = set()
    for r in rows:
        if r.actor_type == ActorType.user:
            try:
                user_ids.add(uuid.UUID(r.actor_id))
            except ValueError:
                pass
    names: dict[str, str] = {}
    if user_ids:
        for u in (await session.execute(select(User).where(User.id.in_(user_ids)))).scalars():
            names[str(u.id)] = u.display_name

    # People who acted for another family. Its name shows only while the two are connected.
    outside = {r.actor_family_id for r in rows if r.actor_family_id is not None}
    connected: dict[uuid.UUID, str] = {}
    if outside:
        pairs = await session.execute(
            select(Family.id, Family.name)
            .join(
                UnitConnection,
                or_(
                    and_(
                        UnitConnection.requester_family_id == family_id,
                        UnitConnection.addressee_family_id == Family.id,
                    ),
                    and_(
                        UnitConnection.addressee_family_id == family_id,
                        UnitConnection.requester_family_id == Family.id,
                    ),
                ),
            )
            .where(Family.id.in_(outside), UnitConnection.status == ConnectionStatus.accepted)
        )
        connected = {other_id: name for other_id, name in pairs}

    def label(r: AuditLog) -> str:
        if r.actor_type == ActorType.user:
            if r.actor_family_id is None:
                return names.get(r.actor_id, "Former member")
            # The fixed words come first, so neither a chosen name nor a cut-off line hides them.
            name = connected.get(r.actor_family_id)
            family = f"Connected family: {name}" if name else "Another family"
            person = names.get(r.actor_id)
            return f"{family} · {person}" if person else family
        if r.actor_type == ActorType.worker:
            return f"System · {r.actor_id}"
        return "System"

    result = []
    for row in rows:
        fields = audit_entry_fields(row)
        result.append(
            AuditEntryOut(
                id=row.id,
                created_at=row.created_at,
                actor_type=row.actor_type.value,
                actor_label=label(row),
                action=row.action.value,
                resource=fields.resource,
                reason=fields.reason,
            )
        )
    return result
