"""Hubs in the portable archive: canonical rows for data/hubs.json,
tile-id remapping on import, and the viewer's precomputed hub_data."""

from __future__ import annotations

import copy
import datetime
import uuid
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.hub import Hub
from app.schemas.hubs import HubDataOut, HubWindow, SeriesPoint
from app.security.envelope import FamilyCipher
from app.security.principal import Principal
from app.services.hubs.context import DecryptBudget, ResolveContext
from app.services.hubs.display import DisplayPrefs
from app.services.hubs.resolve import resolve_tiles
from app.services.hubs.store import decrypt_payload, list_views
from app.services.journal import readable_journal_member_ids


def hub_archive_row(cipher: FamilyCipher, hub: Hub) -> dict[str, Any]:
    payload = decrypt_payload(cipher, hub)
    return {
        "id": str(hub.id),
        "member_id": str(hub.member_id),
        "record_id": str(hub.record_id) if hub.record_id else None,
        "inherited_private": hub.inherited_private,
        "position": hub.position,
        "hidden": bool(hub.hidden),
        "customized": bool(hub.customized),
        **payload.model_dump(mode="json"),
    }


def _refs(tile: dict[str, Any]) -> list[dict[str, Any]]:
    refs = [tile[k] for k in ("ref", "x", "y") if isinstance(tile.get(k), dict)]
    refs += [
        s["ref"]
        for s in tile.get("series") or []
        if isinstance(s, dict) and isinstance(s.get("ref"), dict)
    ]
    refs += [r for r in tile.get("refs") or [] if isinstance(r, dict)]
    return refs


def remap_tiles(
    tiles: list[dict[str, Any]], supplement_ids: dict[str, uuid.UUID]
) -> list[dict[str, Any]]:
    """Rewrite every supplement id inside the tiles to the importing unit's id. An id the
    import didn't bring becomes a fresh random TOMBSTONE: the tile then resolves
    unavailable/reference_missing, and the source family's id never lands in the target."""

    def swap(old: Any) -> str:
        try:
            key = str(uuid.UUID(str(old)))
        except ValueError:
            key = str(old)
        new = supplement_ids.get(key)
        return str(new) if new is not None else str(uuid.uuid4())

    out = copy.deepcopy(tiles)
    for tile in out:
        if tile.get("supplement_ids"):
            tile["supplement_ids"] = [swap(s) for s in tile["supplement_ids"]]
        if tile.get("supplement_id"):
            tile["supplement_id"] = swap(tile["supplement_id"])
        for ref in _refs(tile):
            if ref.get("domain") == "supplement":
                ref["key"] = swap(ref.get("key"))
    return out


HUB_DATA_KEY = "hub_data"
VIEWER_WINDOWS = ("14d", "30d", "90d", "1y", "all")
MAX_VIEWER_POINTS = 500


def _thin(points: list[SeriesPoint], limit: int) -> list[SeriesPoint]:
    """Keep bucket extrema for the plotted value, paired value and exact range band."""
    n = len(points)
    if n <= limit:
        return points
    fields = [f for f in ("v", "v2", "lo", "hi") if any(getattr(p, f) is not None for p in points)]
    buckets = max(1, (limit - 2) // (2 * max(1, len(fields))))
    keep = {0, n - 1}
    for b in range(buckets):
        start = 1 + (b * (n - 2)) // buckets
        end = 1 + ((b + 1) * (n - 2)) // buckets
        if start >= end:
            continue
        for field in fields:
            span = [
                (getattr(points[j], field), j)
                for j in range(start, end)
                if getattr(points[j], field) is not None
            ]
            if span:
                keep.add(min(span)[1])
                keep.add(max(span)[1])
    return [points[i] for i in sorted(keep)]


def cap_points(data: HubDataOut, limit: int = MAX_VIEWER_POINTS) -> HubDataOut:
    tiles = []
    for t in data.tiles:
        update: dict[str, Any] = {}
        if t.series is not None:
            update["series"] = t.series.model_copy(
                update={
                    "series": [
                        s.model_copy(update={"points": _thin(s.points, limit)})
                        for s in t.series.series
                    ]
                }
            )
        if t.correlation is not None and len(t.correlation.points) > limit:
            update["correlation"] = t.correlation.model_copy(
                update={"points": t.correlation.points[-limit:]}
            )
        tiles.append(t.model_copy(update=update) if update else t)
    return data.model_copy(update={"tiles": tiles})


async def build_hub_data(
    session: AsyncSession,
    cipher: FamilyCipher,
    family_id: uuid.UUID,
    member_ids: list[uuid.UUID],
    principal: Principal,
    *,
    now: datetime.datetime | None = None,
    tz: ZoneInfo | None = None,
    display: DisplayPrefs | None = None,
) -> list[dict[str, Any]]:
    now = now or datetime.datetime.now(tz=datetime.UTC)
    zone = tz or ZoneInfo("UTC")
    readable = set(await readable_journal_member_ids(session, family_id, principal))
    rows: list[dict[str, Any]] = []
    for member_id in member_ids:
        for view in await list_views(session, cipher, family_id, member_id):
            if view.hidden:
                continue
            hub = view.out().model_dump(mode="json")
            for preset in VIEWER_WINDOWS:
                ctx = ResolveContext(
                    session=session,
                    family_id=family_id,
                    member_id=member_id,
                    cipher=cipher,
                    principal=principal,
                    tz=zone,
                    now=now,
                    mode="archive",
                    journal_readable=member_id in readable,
                    budget=DecryptBudget(get_settings().hub_decrypt_budget),
                    record_id=view.record_id,
                    # The exporter's units, as the viewer's Measurements section reads them.
                    display=display,
                )
                data = await resolve_tiles(ctx, view.payload.tiles, HubWindow(preset=preset))
                rows.append(
                    {"hub": hub, "window": preset, "data": cap_points(data).model_dump(mode="json")}
                )
    return rows
