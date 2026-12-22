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
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import audit_entry_fields, audit_search_sql
from app.db import get_session
from app.deps import OFFSET_MAX, CurrentUser, require_family_access
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.user import User
from app.schemas import AuditEntryOut, AuditErrorOut, AuditValidationErrorOut
from app.schemas.sessions import SessionRefusalOut

router = APIRouter(prefix="/families/{family_id}", tags=["audit"])


@router.get(
    "/audit",
    response_model=list[AuditEntryOut],
    responses={
        200: {
            "model": list[AuditEntryOut],
            "description": "Bounded audit evidence for the authorized family.",
        },
        401: {
            "model": AuditErrorOut | SessionRefusalOut,
            "description": "An active patient session is required.",
        },
        403: {"model": AuditErrorOut, "description": "Access to this family is denied."},
        422: {"model": AuditValidationErrorOut, "description": "Invalid audit query parameters."},
    },
)
async def list_audit(
    family_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=OFFSET_MAX),
    action: str | None = Query(default=None, description="Filter to a single AuditAction value."),
    actor: str | None = Query(
        default=None, description="Filter by actor: 'people' (co-members) or 'system'."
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
    stmt = select(AuditLog).where(AuditLog.family_id == family_id)
    if action:
        try:
            stmt = stmt.where(AuditLog.action == AuditAction(action))
        except ValueError:
            return []  # unknown action filter -> nothing
    if actor == "people":
        stmt = stmt.where(AuditLog.actor_type == ActorType.user)
    elif actor == "system":
        stmt = stmt.where(AuditLog.actor_type != ActorType.user)
    if q:
        stmt = stmt.where(audit_search_sql(q))
    if start is not None:
        stmt = stmt.where(AuditLog.created_at >= start)
    if end is not None:
        stmt = stmt.where(AuditLog.created_at <= end)
    if view == "recent_changes":
        stmt = stmt.where(
            ~AuditLog.action.startswith("key_unwrap", autoescape=True),
            ~AuditLog.action.endswith("_read", autoescape=True),
        )
    stmt = stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit).offset(offset)
    rows = list((await session.execute(stmt)).scalars())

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

    def label(r: AuditLog) -> str:
        if r.actor_type == ActorType.user:
            return names.get(r.actor_id, "Former member")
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
