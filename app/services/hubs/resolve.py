"""Hub tile resolution: re-validate references, open the crypto
boundary ONCE, dispatch each tile inside its own try, charge one decrypt budget.

Logging names the tile KIND and the exception CLASS only — a tile config, series key,
title or value can name a condition or a medication.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.schemas.hubs import RICH_KINDS, HubDataOut, HubWindow, TileResult
from app.security.boundary import open_family_cipher
from app.security.envelope import PRIVATE_UNREADABLE
from app.security.principal import Principal
from app.services.hubs import adapters, analysis, glance, labs
from app.services.hubs.context import DecryptBudget, Mode, ResolveContext, TileError, envelope
from app.services.hubs.display import DisplayPrefs, result_for_display
from app.services.hubs.egress import PRIVATE_CONDITION_MESSAGE, share_plan
from app.services.hubs.store import get_view, member_in_family
from app.services.hubs.validate import tile_ref_errors
from app.services.hubs.windows import Win, resolve_window
from app.services.journal import readable_journal_member_ids, require_journal_access
from app.services.measurement import MeasurementDataUnreadable

logger = logging.getLogger("dossiermd.hubs")

Resolver = Callable[[ResolveContext, Any, Win], Awaitable[TileResult]]

RESOLVERS: dict[str, Resolver] = {**glance.RESOLVERS, **labs.RESOLVERS, **analysis.RESOLVERS}
# Rich panels resolve in egress/archive mode; glucose resolves in every mode.
ADAPTERS: dict[str, Resolver] = dict(adapters.ADAPTERS)

DEFAULT_WINDOW = HubWindow(preset="90d")


async def resolve_tile(
    ctx: ResolveContext, tile: Any, default_window: HubWindow, ref_errors: dict[str, str]
) -> TileResult:
    win = resolve_window(tile.window or default_window, ctx.tz, ctx.now)
    if tile.id in ref_errors and tile.kind not in ("overlay", "compare"):
        # Analysis tiles validate each series and can retain the ones still readable.
        return envelope(tile, win, "unavailable", "reference_missing")
    if tile.kind in RICH_KINDS and tile.kind != "glucose" and ctx.mode == "app":
        return envelope(tile, win, "client")
    fn = (ADAPTERS if tile.kind in RICH_KINDS else RESOLVERS).get(tile.kind)
    if fn is None:
        return envelope(tile, win, "unavailable")
    try:
        # A DBAPI error aborts a PostgreSQL transaction. Roll back only this tile,
        # preserving later resolvers and the boundary's outer key_unwrap audit row.
        async with ctx.session.begin_nested():
            result = await fn(ctx, tile, win)
        if ctx.display is not None and ctx.mode != "egress":
            result = result_for_display(result, tile, ctx.display)
        return result
    except TileError as e:
        return envelope(tile, win, e.status, e.reason, e.detail)
    except PRIVATE_UNREADABLE:
        return envelope(tile, win, "forbidden", "private_item")
    except MeasurementDataUnreadable:
        # The decoder already logged only the chunk id. Discard this tile's whole result.
        return envelope(tile, win, "unavailable", "internal_error")
    except Exception as exc:  # isolation: one tile's failure never fails the hub
        if isinstance(exc, HTTPException) and exc.status_code == 428:
            raise  # The request lacks a key: the client sends it again with the key it asks for.
        logger.warning("hub tile failed: kind=%s error=%s", tile.kind, type(exc).__name__)
        return envelope(tile, win, "unavailable", "internal_error")


async def resolve_tiles(
    ctx: ResolveContext, tiles: list[Any], default_window: HubWindow
) -> HubDataOut:
    ref_errors = await tile_ref_errors(ctx.session, ctx.family_id, ctx.member_id, tiles, ctx.cipher)
    results = [await resolve_tile(ctx, t, default_window, ref_errors) for t in tiles]
    top = resolve_window(default_window, ctx.tz, ctx.now)
    return HubDataOut(window=top.resolved(), tz=ctx.tz.key, generated_at=ctx.now, tiles=results)


async def journal_readable_for(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    *,
    mode: Mode,
    reader_user_id: uuid.UUID | None,
    principal: Principal,
) -> bool:
    """journal-derived values only for the journal's authorised reader, in-app; the
    archive follows readable_journal_member_ids; egress never."""
    if mode == "egress":
        return False
    if mode == "archive":
        return member_id in await readable_journal_member_ids(session, family_id, principal)
    if reader_user_id is None:
        return False
    try:
        await require_journal_access(session, family_id, member_id, reader_user_id, write=False)
    except HTTPException:
        return False
    return True


async def resolve_request(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    principal: Principal,
    reader_user_id: uuid.UUID | None,
    hub_id: str | None,
    tiles: list[Any] | None,
    window: HubWindow | None,
    tz: ZoneInfo,
    mode: Mode = "app",
    now: datetime.datetime | None = None,
    display: DisplayPrefs | None = None,
) -> HubDataOut:
    now = now or datetime.datetime.now(tz=datetime.UTC)
    await member_in_family(session, family_id, member_id)
    journal = await journal_readable_for(
        session, family_id, member_id, mode=mode, reader_user_id=reader_user_id, principal=principal
    )
    if mode == "egress" and hub_id is not None:
        from app.services.hubs.egress import hub_blocked, private_hub_refusal

        if await hub_blocked(session, family_id=family_id, hub_id=hub_id, member_id=member_id):
            raise private_hub_refusal()
    async with open_family_cipher(
        session, family_id, principal, reason="resolve hub tiles", for_write=False
    ) as cipher:
        record_id = None
        if hub_id is not None:
            try:
                view = await get_view(
                    session, cipher, family_id, hub_id, exclude_private=mode == "egress"
                )
            except HTTPException as exc:
                if mode == "egress" and exc.status_code == status.HTTP_403_FORBIDDEN:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT,
                        detail={
                            "code": "private_source",
                            "message": PRIVATE_CONDITION_MESSAGE,
                        },
                    ) from None
                raise
            if view.member_id != member_id:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "hub not found")
            tiles = view.payload.tiles
            default = window or view.payload.default_window
            record_id = view.record_id
        else:
            default = window or DEFAULT_WINDOW
        if mode == "egress":
            # Print (and any egress caller) gets exactly what a share carries.
            plan = await share_plan(
                session,
                cipher,
                family_id,
                member_id,
                record_id,
                list(tiles or []),
                today=now.astimezone(tz).date(),
            )
            if plan.blocked:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    detail={"code": "private_source", "message": PRIVATE_CONDITION_MESSAGE},
                )
            tiles = plan.tiles
        ctx = ResolveContext(
            session=session,
            family_id=family_id,
            member_id=member_id,
            cipher=cipher,
            principal=principal,
            tz=tz,
            now=now,
            mode=mode,
            journal_readable=journal,
            budget=DecryptBudget(get_settings().hub_decrypt_budget),
            record_id=record_id,
            display=display,
        )
        return await resolve_tiles(ctx, tiles or [], default)
