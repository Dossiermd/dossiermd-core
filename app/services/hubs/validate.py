"""Per-tile reference checks — the hub payload IDOR guard.

Every id or key inside a tile must exist AND belong to the path member/family. Run on
WRITE (any failure → 422 naming the tiles) and again on RESOLVE (a failing tile answers
``unavailable/reference_missing`` — a restored archive or a moved/deleted supplement can
never make a tile read someone else's data).
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.hub import Hub
from app.models.lab import LabResult
from app.models.nutrition import NUTRIENTS
from app.models.record import MedicalRecord, RecordType
from app.models.supplement import Supplement
from app.schemas.hubs import MAX_HUBS_PER_MEMBER, MAX_PAYLOAD_BYTES, HubPayload, SeriesRef
from app.security.envelope import FamilyCipher
from app.security.tno_metadata import index_lookup_values, index_values_with_cipher
from app.services import condition_pack_catalog, lab_catalog, questionnaire_catalog
from app.services.hubs.templates import CONDITION_HUBS
from app.services.triggers import _measurement_spec

_KEY = re.compile(r"^[a-z0-9_]{1,40}$")
DOSE_KINDS = frozenset({"insulin", "medication", "other"})
# Template analytes are always offerable (a template's own layout must survive a save even
# before the person has a result for, e.g., "haemoglobin").
TEMPLATE_ANALYTES = frozenset(a for t in CONDITION_HUBS for a in t.analytes)


def series_refs(tile: Any) -> list[SeriesRef]:
    kind = tile.kind
    if kind in ("stat", "chart"):
        return [tile.ref]
    if kind == "overlay":
        return [s.ref for s in tile.series]
    if kind == "correlation":
        return [tile.x, tile.y]
    if kind == "compare":
        return list(tile.refs)
    return []


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _supplement_ids(tile: Any) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []
    if tile.kind in ("adherence", "medications"):
        ids.extend(tile.supplement_ids)
    if tile.kind == "compare" and tile.supplement_id is not None:
        ids.append(tile.supplement_id)
    for ref in series_refs(tile):
        if ref.domain == "supplement" and (u := _uuid(ref.key)) is not None:
            ids.append(u)
    return ids


def _ref_error(ref: SeriesRef, owned: set[uuid.UUID], analytes: set[str]) -> str | None:
    d, key = ref.domain, ref.key
    if d == "measurement":
        try:
            metric, custom = _measurement_spec(key)
        except ValueError:
            return "unknown measurement series"
        if metric.value == "other" and not custom:
            return "unknown measurement series"
        return None
    if d == "lab":
        ok = key in lab_catalog.CATALOG or key in analytes or key in TEMPLATE_ANALYTES
        return None if ok else "unknown analyte"
    if d == "supplement":
        u = _uuid(key)
        return None if u is not None and u in owned else "supplement not found"
    if d == "dose":
        return None if key in DOSE_KINDS else "unknown dose kind"
    if d == "sleep":
        return None if key == "night" else "unknown sleep series"
    if d == "mood":
        return None if key == "journal" else "unknown mood series"
    if d == "nutrition":
        return None if key in NUTRIENTS else "unknown nutrient"
    if d == "exercise":
        return None if key == "activity" else "unknown exercise series"
    if d in ("episode", "checkin"):
        return None if _KEY.match(key) else "invalid key"
    if d == "assessment":
        return None if key in questionnaire_catalog.CATALOG else "unknown questionnaire"
    return "unknown domain"


def _tile_error(tile: Any, owned: set[uuid.UUID], analytes: set[str]) -> str | None:
    kind = tile.kind
    if kind == "chart" and tile.ref.domain != "measurement":
        return "chart tiles plot measurement series"
    for ref in series_refs(tile):
        if (err := _ref_error(ref, owned, analytes)) is not None:
            return err
    for sid in _supplement_ids(tile):
        if sid not in owned:
            return "supplement not found"
    if kind == "lab_trend":
        a = tile.analyte
        if not (a in lab_catalog.CATALOG or a in analytes or a in TEMPLATE_ANALYTES):
            return "unknown analyte"
    if kind == "assessment" and tile.questionnaire_key not in questionnaire_catalog.CATALOG:
        return "unknown questionnaire"
    if kind == "triggers" and tile.pack not in condition_pack_catalog.CATALOG:
        return "unknown condition pack"
    if kind == "episodes" and not all(_KEY.match(k) for k in tile.kinds):
        return "invalid episode kind"
    if kind == "screening" and not all(_KEY.match(k) for k in tile.keys):
        return "invalid screening key"
    return None


def _uncatalogued_analytes(tile: Any) -> set[str]:
    keys = {ref.key for ref in series_refs(tile) if ref.domain == "lab"}
    if tile.kind == "lab_trend":
        keys.add(tile.analyte)
    return {k for k in keys if k not in lab_catalog.CATALOG and k not in TEMPLATE_ANALYTES}


async def tile_ref_errors(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    tiles: list[Any],
    cipher: FamilyCipher | None = None,
) -> dict[str, str]:
    """``cipher``: the family's, for a caller that already holds it."""
    wanted = {sid for t in tiles for sid in _supplement_ids(t)}
    owned: set[uuid.UUID] = set()
    if wanted:
        owned = set(
            (
                await session.execute(
                    select(Supplement.id).where(
                        Supplement.family_id == family_id,
                        Supplement.member_id == member_id,
                        Supplement.id.in_(wanted),
                    )
                )
            ).scalars()
        )
    analytes: set[str] = set()
    for key in {k for t in tiles for k in _uncatalogued_analytes(t)}:
        # The column holds a blind index of the name.
        stored = (
            index_values_with_cipher(cipher, "analyte", key)
            if cipher is not None
            else await index_lookup_values(session, family_id, "analyte", key)
        )
        if await session.scalar(
            select(LabResult.id)
            .where(
                LabResult.family_id == family_id,
                LabResult.member_id == member_id,
                LabResult.analyte.in_(stored),
            )
            .limit(1)
        ):
            analytes.add(key)
    errors: dict[str, str] = {}
    for tile in tiles:
        if (err := _tile_error(tile, owned, analytes)) is not None:
            errors[tile.id] = err
    return errors


def _unprocessable(code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": code, "message": message, **extra}
    )


async def validate_for_write(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    payload: HubPayload,
    record_id: uuid.UUID | None,
) -> None:
    errors = await tile_ref_errors(session, family_id, member_id, payload.tiles)
    if errors:
        raise _unprocessable(
            "hub_invalid_reference", "Some tiles refer to data that doesn't exist.", tiles=errors
        )
    if len(payload.model_dump_json().encode()) > MAX_PAYLOAD_BYTES:
        raise _unprocessable("hub_payload_too_large", "This hub is too large to save.")
    if record_id is not None:
        rec = await session.get(MedicalRecord, record_id)
        if (
            rec is None
            or rec.family_id != family_id
            or rec.member_id != member_id
            or rec.record_type != RecordType.condition
        ):
            raise _unprocessable("hub_invalid_record", "That condition wasn't found.")


async def check_hub_quota(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> None:
    n = (
        await session.execute(
            select(func.count())
            .select_from(Hub)
            .where(Hub.family_id == family_id, Hub.member_id == member_id)
        )
    ).scalar_one()
    if n >= MAX_HUBS_PER_MEMBER:
        raise _unprocessable("hub_limit", f"A person can have at most {MAX_HUBS_PER_MEMBER} hubs.")


async def next_position(session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID) -> int:
    top = (
        await session.execute(
            select(func.max(Hub.position)).where(
                Hub.family_id == family_id, Hub.member_id == member_id
            )
        )
    ).scalar_one()
    return 0 if top is None else top + 1
