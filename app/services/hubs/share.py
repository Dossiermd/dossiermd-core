"""The live hub block of a shared report: resolved at ACCESS over
the link's window, in egress mode, under the report-link principal, in the link creator's
timezone. Nothing is cached; a deleted hub, a hub now linked to a private condition,
or a hub moved to another person serves an explicit "no longer available" block. The block
carries NO list of what was left out — only the owner's share-preview does."""

from __future__ import annotations

import datetime
import uuid
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.report import ProfileShareLink
from app.schemas.hubs import HubShareOut, HubWindow
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.hubs.context import DecryptBudget, ResolveContext
from app.services.hubs.egress import share_plan
from app.services.hubs.resolve import resolve_tiles
from app.services.hubs.store import get_view
from app.services.hubs.zones import user_zone


def window_for(days: int | None, now: datetime.datetime, tz: ZoneInfo) -> HubWindow | None:
    """``window_days`` as whole local days ending today; None → the hub's own window."""
    if not days:
        return None
    today = now.astimezone(tz).date()
    return HubWindow(start=today - datetime.timedelta(days=days - 1), end=today)


def _gone() -> HubShareOut:
    return HubShareOut(title="", tiles=[], data=None, unavailable=True)


async def build_hub_share(
    session: AsyncSession,
    link: ProfileShareLink,
    *,
    principal: Principal,
    now: datetime.datetime | None = None,
) -> HubShareOut:
    from app.services.report_share import current_report_link
    from app.services.share_link import link_unavailable

    current = await current_report_link(session, link)
    if current is None:
        raise link_unavailable()
    link = current
    return await hub_share_block(
        session,
        family_id=link.family_id,
        member_id=link.member_id,
        hub_ref=link.hub_ref or "",
        window_days=link.window_days,
        created_by_user_id=link.created_by_user_id,
        principal=principal,
        now=now,
    )


async def hub_share_block(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    hub_ref: str,
    window_days: int | None,
    created_by_user_id: uuid.UUID | None,
    principal: Principal,
    now: datetime.datetime | None = None,
) -> HubShareOut:
    """The hub block for an already-authorised scope: a live link (above) or a review preview, so
    what the owner reviews is built by the same code the doctor reads."""
    now = now or datetime.datetime.now(tz=datetime.UTC)
    tz = await user_zone(session, created_by_user_id)
    async with open_family_cipher(
        session, family_id, principal, reason="report-link hub"
    ) as cipher:
        try:
            view = await get_view(session, cipher, family_id, hub_ref, exclude_private=True)
        except HTTPException as exc:
            if exc.status_code not in (403, 404):
                raise
            return _gone()
        if view.member_id != member_id:
            return _gone()
        plan = await share_plan(
            session,
            cipher,
            family_id,
            view.member_id,
            view.record_id,
            view.payload.tiles,
            today=now.astimezone(tz).date(),
        )
        if plan.blocked:
            return _gone()
        ctx = ResolveContext(
            session=session,
            family_id=family_id,
            member_id=member_id,
            cipher=cipher,
            principal=principal,
            tz=tz,
            now=now,
            mode="egress",
            journal_readable=False,
            budget=DecryptBudget(get_settings().hub_decrypt_budget),
            record_id=view.record_id,
        )
        data = await resolve_tiles(
            ctx, plan.tiles, window_for(window_days, now, tz) or view.payload.default_window
        )
    return HubShareOut(title=view.payload.title, tiles=plan.tiles, data=data)
