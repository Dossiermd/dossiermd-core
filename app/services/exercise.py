"""Exercise / workout service — encrypted workout sessions, exercise-catalog search,
weekly goals.

A session's performance numbers (weight/reps/distance/duration/RPE, plus the exercise
name and session title/notes) are Tier-1, encrypted under the family DEK and decrypted
through the audited boundary so the client can compute volume / e1RM / PRs / calories.
The catalog (seeded common exercises + a family's custom ones) is Tier-0 reference data.
Volume / 1RM / PRs are NEVER stored — computed per-client to avoid drift.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import math
import string
import unicodedata
import uuid
from typing import Any

from sqlalchemy import ColumnElement, case, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.exercise import (
    ExerciseCatalogItem,
    WorkoutExercise,
    WorkoutGoal,
    WorkoutPlan,
    WorkoutRoutine,
    WorkoutSession,
    WorkoutSet,
)
from app.security.boundary import family_cipher_scope, open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.blob_codec import compress_blob, decompress_blob
from app.services.blobstore import BACKEND_DB, BlobStore, blob_store_for, get_blob_store, new_ref
from app.services.catalogue_budget import (
    LIKE_ESCAPE,
    catalogue_is_short,
    catalogue_statement_budget,
    literal_catalogue_query,
    suggestion_candidate_ids,
)
from app.services.history_pages import (
    HistoryPage,
    child_cost,
    history_scope,
    read_history_page,
)
from app.services.quota import admit_quota, lock_family
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT
from app.services.route_import import MAX_ROUTE_POINTS, valid_route_points

# Keys carried in a set's encrypted payload (only the relevant ones are populated per
# the exercise's measurement_type).
_SET_FIELDS = ("weight", "reps", "distance_m", "duration_seconds", "rpe", "rir", "note")

# --- GPS route (cardio: running / cycling / walking) ---------------------
# Point keys we persist in the encrypted track (t = epoch seconds; ele metres).
_ROUTE_POINT_KEYS = ("lat", "lng", "ele", "t", "hr", "cad")


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _parse_ts(t: object) -> float | None:
    if t is None:
        return None
    if isinstance(t, (int, float)):
        return float(t)
    try:
        return datetime.datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _route_summary(points: list[dict]) -> dict:
    """Server-computed Tier-0 aggregates over a decrypted track: distance (Haversine),
    elevation gain/loss (hysteresis-thresholded to reject GPS jitter), moving time, and the
    number of stops/breaks (auto-pause: speed under 0.5 m/s for 10s+ = one break). These are
    non-identifying totals — NO coordinates leak into Tier-0."""
    ele_threshold = 2.0
    move_speed = 0.5
    stop_gap = 10.0
    total = gain = loss = moving = 0.0
    breaks = 0
    stopped = 0.0
    in_break = False
    prev_lat = prev_lng = prev_t = prev_ele = None
    for pt in points:
        lat, lng = pt.get("lat"), pt.get("lng")
        if lat is None or lng is None:
            continue
        t = _parse_ts(pt.get("t"))
        ele = pt.get("ele")
        if prev_lat is not None:
            d = _haversine_m(prev_lat, prev_lng, lat, lng)
            total += d
            if prev_t is not None and t is not None and t > prev_t:
                dt = t - prev_t
                if d / dt >= move_speed:
                    moving += dt
                    stopped = 0.0
                    in_break = False
                else:
                    stopped += dt
                    if not in_break and stopped >= stop_gap:
                        breaks += 1
                        in_break = True
        if ele is not None:
            if prev_ele is None:
                prev_ele = ele
            elif ele - prev_ele >= ele_threshold:
                gain += ele - prev_ele
                prev_ele = ele
            elif prev_ele - ele >= ele_threshold:
                loss += prev_ele - ele
                prev_ele = ele
        prev_lat, prev_lng, prev_t = lat, lng, t
    return {
        "total_distance_m": round(total, 1) if total > 0 else None,
        "elevation_gain_m": round(gain, 1) if gain > 0 else None,
        "elevation_loss_m": round(loss, 1) if loss > 0 else None,
        "moving_seconds": int(round(moving)) if moving > 0 else None,
        "break_count": breaks,
    }


@dataclasses.dataclass(frozen=True)
class PreparedRoute:
    """A route accepted for storage, measured before any lock: the bounded, validated
    points, their Tier-0 summary and the EXACT plaintext bytes that are encrypted (the
    storage quota charges ``len(plaintext)``)."""

    points: tuple[dict[str, Any], ...]
    summary: dict[str, Any]
    plaintext: bytes


def prepare_route(route: list[dict] | None) -> PreparedRoute | None:
    """Validate and serialise a route once. ``None`` when nothing survives the bounds — the
    caller then keeps any existing route (editing a non-cardio workout never wipes one).

    Every write path funnels here and not all of them go through pydantic (file import,
    connector sync), so the RoutePoint bounds apply before anything is stored: an
    out-of-range fix would 500 the read (WorkoutRouteOut) and poison the Tier-0 summary,
    which escapes the encryption boundary. Same reason the point COUNT is capped."""
    if not route:
        return None
    points = valid_route_points(
        {k: pt.get(k) for k in _ROUTE_POINT_KEYS if pt.get(k) is not None}
        for pt in route[:MAX_ROUTE_POINTS]
    )
    if not points:
        return None
    return PreparedRoute(
        points=tuple(points),
        summary=_route_summary(points),
        plaintext=_serialise({"points": points}).encode(),
    )


async def _apply_route(
    session: AsyncSession,
    cipher: FamilyCipher,
    ws: WorkoutSession,
    prepared: PreparedRoute | None,
    *,
    store: BlobStore,
) -> None:
    """Encrypt a prepared GPS track onto the session + persist its Tier-0 summary. No-op for
    ``None``. The caller has ALREADY admitted ``len(prepared.plaintext)`` (minus the row's
    old charge) under the family freeze. Under an external blob backend the new track is a
    staged object (deleted again on rollback) and the OLD object is released only by the
    owning commit, so a failed replacement keeps the committed route readable."""
    cipher.assert_usable(for_write=True)
    if cipher.family_id != str(ws.family_id):
        raise PermissionError("cipher belongs to another family")
    if prepared is None:
        return
    from app.services.blob_mutation import defer_blob_delete, stage_blob

    summary = prepared.summary
    # Compress before encrypt (ciphertext is incompressible); GPS-point JSON compresses well.
    # route_size_bytes stays the logical (uncompressed) size for the quota.
    ciphertext = cipher.encrypt(
        compress_blob(prepared.plaintext), context=ws.route_aad_context("route_ciphertext")
    )
    old_backend, old_ref = ws.route_storage_backend, ws.route_storage_ref
    if store.backend != BACKEND_DB:
        ref = await stage_blob(
            session,
            store=store,
            ref=new_ref(ws.family_id),
            data=ciphertext,
            family_id=ws.family_id,
            column=WorkoutSession.route_storage_ref,
        )
        ws.route_storage_ref = ref
        ws.route_storage_backend = store.backend
        ws.route_ciphertext = None
    else:
        ws.route_ciphertext = ciphertext
        ws.route_storage_backend = store.backend
        ws.route_storage_ref = None
    if old_ref and old_backend != BACKEND_DB:
        defer_blob_delete(session, store=blob_store_for(old_backend), ref=old_ref)
    ws.has_route = True
    ws.total_distance_m = summary["total_distance_m"]
    ws.elevation_gain_m = summary["elevation_gain_m"]
    ws.elevation_loss_m = summary["elevation_loss_m"]
    ws.moving_seconds = summary["moving_seconds"]
    ws.break_count = summary["break_count"]
    ws.route_size_bytes = len(prepared.plaintext)  # metered toward the storage quota


async def load_route_ciphertext(session: AsyncSession, ws: WorkoutSession) -> bytes | None:
    """Backend-aware fetch of a session's (already-encrypted) GPS-track bytes: from the external
    blob store when ``route_storage_backend == "fs"`` (or a ``route_storage_ref`` is set), else
    from the deferred DB column. A legacy row (backend "db"/NULL, bytes in the column) reads
    unchanged even when the active backend is "fs" — the row's own recorded backend/ref decides.
    Returns the raw ciphertext (no decrypt — for cold egress paths), or ``None`` when there is no
    route. Mirrors :func:`app.services.documents.load_document_blob`."""
    if ws.route_storage_backend != BACKEND_DB or ws.route_storage_ref:
        return await get_blob_store().get(ws.route_storage_ref)
    return (
        await session.execute(
            select(WorkoutSession.route_ciphertext).where(WorkoutSession.id == ws.id)
        )
    ).scalar_one_or_none()


async def delete_route_blob(ws: WorkoutSession) -> None:
    """Best-effort removal of a session's external route blob (no-op for "db" rows). Call this
    when deleting a session so an ``fs`` route blob doesn't orphan."""
    if ws.route_storage_backend != BACKEND_DB and ws.route_storage_ref:
        await get_blob_store().delete(ws.route_storage_ref)


# --- catalog -------------------------------------------------------------


def _unaccented(ch: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", ch) if not unicodedata.combining(c))


# The option-search twins' folding (web/src/lib/optionSearch.ts), as character tables that
# Python and SQL ``translate`` apply identically: accented Latin letters lose their accent,
# combining marks are dropped, and (for ranking only) punctuation separates words.
_ACCENTED = "".join(c for c in map(chr, range(0xC0, 0x180)) if _unaccented(c) != c)
_UNACCENTED = "".join(_unaccented(c).lower() for c in _ACCENTED)
_MARKS = "".join(map(chr, range(0x300, 0x370)))
_SEPARATORS = string.punctuation + "‘’–—"
_FOLD_TABLE = str.maketrans(_ACCENTED, _UNACCENTED, _MARKS)
_WORD_TABLE = str.maketrans(_SEPARATORS, " " * len(_SEPARATORS))


def _match_rank(folded_name: ColumnElement[str], folded_query: str) -> ColumnElement[int]:
    """0 the whole name, 1 whole words, 2 the start of a word, 3 letters inside a word."""
    q = folded_query.translate(_WORD_TABLE).strip()
    if not q:
        return literal(0)
    name = func.trim(func.translate(folded_name, _SEPARATORS, " " * len(_SEPARATORS)))
    # No escaping needed: every LIKE wildcard is a separator, so ``q`` holds none.
    padded = literal(" ").concat(name).concat(" ")
    return case(
        (name == q, 0),
        (padded.like(f"% {q} %", escape=LIKE_ESCAPE), 1),
        (padded.like(f"% {q}%", escape=LIKE_ESCAPE), 2),
        else_=3,
    )


async def search_catalog(
    session: AsyncSession,
    family_id: uuid.UUID,
    query: str,
    *,
    category: str | None = None,
    equipment: str | None = None,
    limit: int = 40,
) -> list[tuple[ExerciseCatalogItem, bool]]:
    """Search global (seeded) + this family's custom exercises. Returns (item, is_custom).

    Below three characters only bounded suggestions (family + curated ``seed``) are
    searched; imported library rows need a full query. The best name match comes first
    (``_match_rank``), then the family's own, then verified."""
    q, body = literal_catalogue_query(query.lower().translate(_FOLD_TABLE))
    name = func.translate(func.lower(ExerciseCatalogItem.name), _ACCENTED + _MARKS, _UNACCENTED)
    filters = [
        name.like(f"%{body}%", escape=LIKE_ESCAPE) if q else None,
        ExerciseCatalogItem.category == category if category else None,
        ExerciseCatalogItem.equipment == equipment if equipment else None,
    ]
    if catalogue_is_short(query):
        candidates = suggestion_candidate_ids(ExerciseCatalogItem, family_id, *filters)
        stmt = select(ExerciseCatalogItem).where(ExerciseCatalogItem.id.in_(candidates))
    else:
        stmt = select(ExerciseCatalogItem).where(
            or_(ExerciseCatalogItem.family_id.is_(None), ExerciseCatalogItem.family_id == family_id)
        )
        for clause in filters:
            if clause is not None:
                stmt = stmt.where(clause)
    stmt = stmt.order_by(
        _match_rank(name, q),
        ExerciseCatalogItem.family_id.is_(None),  # family-custom first (False sorts first)
        ExerciseCatalogItem.verified.desc(),
        ExerciseCatalogItem.name,
        ExerciseCatalogItem.id,
    ).limit(limit)
    async with catalogue_statement_budget(session):
        rows = list((await session.execute(stmt)).scalars())
    return [(item, item.family_id is not None) for item in rows]


async def create_catalog_item(
    session: AsyncSession, family_id: uuid.UUID, fields: dict
) -> ExerciseCatalogItem:
    item = ExerciseCatalogItem(family_id=family_id, source="custom", verified=False, **fields)
    session.add(item)
    await session.flush()
    return item


# --- workout sessions (encrypted diary) ----------------------------------


def _serialise(payload: dict) -> str:
    return json.dumps(payload)


# Tier-1 session payload keys. `class_name`/`studio`/`instructor` let a logged *class* carry
# where + with whom (only meaningful for classes-family sessions, harmless/null elsewhere).
# `duration_min` is a retrospective log's session duration (live sessions carry
# started_at/ended_at instead; clients' sessionDurationMinutes twin prefers those).
_SESSION_PAYLOAD_KEYS = (
    "title",
    "notes",
    "class_name",
    "studio",
    "instructor",
    "duration_min",
    "elapsed_seconds",
    "avg_hr",
    "max_hr",
    "calories",
    "tz_offset_min",
    "vendor_sha256",
)
# Server-owned keys: only connector code writes them, and an ordinary PUT (which never
# sends them) keeps the stored values. vendor_sha256 is internal and never in the API.
_VENDOR_PAYLOAD_KEYS = (
    "elapsed_seconds",
    "avg_hr",
    "max_hr",
    "calories",
    "tz_offset_min",
    "vendor_sha256",
)
_VENDOR_TOTALS = ("total_distance_m", "elevation_gain_m", "moving_seconds")


_INTERNAL_SESSION_KEYS = ("vendor_sha256",)  # never in the API, archive or viewer shards


def _apply_vendor_summary(ws: WorkoutSession, summary: dict[str, Any]) -> None:
    """Connector totals over the route-derived estimate; call AFTER ``_apply_route``.

    A finite, non-negative vendor total wins. Otherwise the route estimate stays — unless the
    route was capped (``route_truncated``: its totals cover only a prefix) or there is no
    route, when the value is cleared rather than guessed. A capped route has no vendor
    elevation loss or break count, so those are cleared too."""
    truncated = bool(summary.get("route_truncated"))
    for name in _VENDOR_TOTALS:
        value = summary.get(name)
        try:
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
            ):
                value = None
            else:
                value = int(value) if name == "moving_seconds" else float(value)
                if name == "moving_seconds" and value > 2_147_483_647:  # PostgreSQL INTEGER
                    value = None
        except (OverflowError, ValueError, TypeError):
            value = None
        if value is None:
            if truncated or not ws.has_route:
                setattr(ws, name, None)
            continue
        setattr(ws, name, value)
    if truncated:
        ws.elevation_loss_m = None
        ws.break_count = None


def _session_payload(data: dict) -> str:
    return _serialise({k: data.get(k) for k in _SESSION_PAYLOAD_KEYS})


def _set_payload(s: dict) -> dict:
    return {k: s.get(k) for k in _SET_FIELDS}


async def _next_position(
    session: AsyncSession, member_id: uuid.UUID, performed_on: datetime.date
) -> int:
    return (
        await session.execute(
            select(func.coalesce(func.max(WorkoutSession.position), -1) + 1).where(
                WorkoutSession.member_id == member_id,
                WorkoutSession.performed_on == performed_on,
            )
        )
    ).scalar_one()


async def _build_children(
    session: AsyncSession,
    cipher: FamilyCipher,
    ws: WorkoutSession,
    exercises: list[dict],
) -> None:
    """Create + encrypt the exercise/set rows for a session (cipher already open)."""
    from app.security.boundary import validate_family_cipher

    validate_family_cipher(session, ws.family_id, cipher)
    for ei, ex in enumerate(exercises):
        we = WorkoutExercise(
            session_id=ws.id,
            catalog_item_id=ex.get("catalog_item_id"),
            measurement_type=ex.get("measurement_type") or "weight_reps",
            position=ei,
            superset_group=ex.get("superset_group"),
            rest_seconds=ex.get("rest_seconds"),
            payload_ciphertext=b"",
        )
        session.add(we)
        await session.flush()
        we.payload_ciphertext = cipher.encrypt_str(
            _serialise({"name": ex.get("name", "Exercise"), "note": ex.get("note")}),
            context=we.aad_context("payload_ciphertext"),
        )
        for si, st in enumerate(ex.get("sets", [])):
            wset = WorkoutSet(
                exercise_id=we.id,
                position=si,
                set_type=st.get("set_type") or "working",
                completed=bool(st.get("completed", True)),
                payload_ciphertext=b"",
            )
            session.add(wset)
            await session.flush()
            wset.payload_ciphertext = cipher.encrypt_str(
                _serialise(_set_payload(st)), context=wset.aad_context("payload_ciphertext")
            )


async def create_workout_session(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    data: dict[str, Any],
    principal: Principal,
    cipher: FamilyCipher | None = None,
) -> dict[str, Any]:
    from app.security.boundary import validate_family_cipher

    if cipher is not None:
        validate_family_cipher(session, family_id, cipher)
    prepared = prepare_route(data.get("route"))
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    # The exact route bytes, admitted before the session row or any blob exists.
    await admit_quota(
        session, family_id, new_bytes=len(prepared.plaintext) if prepared is not None else 0
    )
    pos = await _next_position(session, data["member_id"], data["performed_on"])
    ws = WorkoutSession(
        family_id=family_id,
        member_id=data["member_id"],
        performed_on=data["performed_on"],
        activity_type=data.get("activity_type") or "strength_training",
        status=data.get("status") or "completed",
        started_at=data.get("started_at"),
        ended_at=data.get("ended_at"),
        source=data.get("source") or "manual",
        source_app=data.get("source_app"),
        external_id=data.get("external_id"),
        position=pos,
        payload_ciphertext=b"",
    )
    session.add(ws)
    await session.flush()
    store = get_blob_store()
    async with family_cipher_scope(
        session, family_id, principal, reason="log workout", cipher=cipher
    ) as boundary:
        ws.payload_ciphertext = boundary.encrypt_str(
            _session_payload(data),
            context=ws.aad_context("payload_ciphertext"),
        )
        await _build_children(session, boundary, ws, data.get("exercises", []))
        await _apply_route(session, boundary, ws, prepared, store=store)
        if (pulled := data.get("_pulled_summary")) is not None:
            _apply_vendor_summary(ws, pulled)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.workout_create,
        family_id=family_id,
        resource=str(ws.id),
    )
    return await _decrypt_session(
        session, family_id, ws, principal, reuse_audit=True, cipher=cipher
    )


async def import_route_session(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    parsed: dict,
    principal: Principal,
) -> dict:
    """Build a cardio ``WorkoutSession`` (no exercises, just a GPS track) from a parsed
    GPX/TCX/FIT route dict (``services.route_import.parse_route_file``)."""
    # Cap the point count — the file-import path doesn't go through the pydantic
    # WorkoutSessionCreate.route (max_length) cap, so bound it here to avoid a giant blob.
    points = parsed["points"][:MAX_ROUTE_POINTS]
    data = {
        "member_id": member_id,
        "performed_on": datetime.date.fromisoformat(parsed["performed_on"]),
        "activity_type": parsed.get("activity_type") or "cardio",
        "status": "completed",
        "started_at": (
            datetime.datetime.fromisoformat(parsed["started_at"])
            if parsed.get("started_at")
            else None
        ),
        "ended_at": (
            datetime.datetime.fromisoformat(parsed["ended_at"]) if parsed.get("ended_at") else None
        ),
        "source": "device",
        "title": parsed.get("title"),
        "notes": None,
        "exercises": [],
        "route": points,
    }
    return await create_workout_session(
        session, family_id=family_id, data=data, principal=principal
    )


async def replace_workout_session(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    ws: WorkoutSession,
    data: dict[str, Any],
    principal: Principal,
    cipher: FamilyCipher | None = None,
) -> dict[str, Any]:
    """Full-replace edit: update the session's Tier-0 fields + re-encrypt its payload, and
    rebuild its exercises/sets from the request (a workout is edited as one unit)."""
    from app.security.boundary import validate_family_cipher

    if cipher is not None:
        validate_family_cipher(session, family_id, cipher)
    prepared = prepare_route(data.get("route"))
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    # Family row before the session row; the old charge is the freshly read row's.
    await lock_family(session, family_id)
    await session.flush([ws])
    await session.refresh(ws)
    if prepared is not None:
        await admit_quota(
            session,
            family_id,
            new_bytes=len(prepared.plaintext),
            replaced_bytes=ws.route_size_bytes if ws.has_route else 0,
        )
    ws.performed_on = data.get("performed_on", ws.performed_on)
    if data.get("activity_type"):
        ws.activity_type = data["activity_type"]
    if data.get("status"):
        ws.status = data["status"]
    ws.started_at = data.get("started_at", ws.started_at)
    ws.ended_at = data.get("ended_at", ws.ended_at)
    # Provenance: a connector replay restates it; an ordinary PUT (no source_app) keeps it.
    if data.get("source_app") is not None:
        ws.source_app = data["source_app"]
    if "external_id" in data:
        ws.external_id = data["external_id"]
    # Drop existing children (FK cascade removes their sets) and rebuild.
    existing = list(
        (
            await session.execute(
                select(WorkoutExercise).where(WorkoutExercise.session_id == ws.id)
            )
        ).scalars()
    )
    for e in existing:
        await session.delete(e)
    await session.flush()
    store = get_blob_store()
    async with family_cipher_scope(
        session, family_id, principal, reason="edit workout", cipher=cipher
    ) as boundary:
        # Server-owned keys: an ordinary PUT never sends them, so it keeps the stored values.
        old_meta = (
            json.loads(
                boundary.decrypt_str(
                    ws.payload_ciphertext, context=ws.aad_context("payload_ciphertext")
                )
            )
            if ws.payload_ciphertext
            else {}
        )
        data = {**{key: old_meta.get(key) for key in _VENDOR_PAYLOAD_KEYS}, **data}
        ws.payload_ciphertext = boundary.encrypt_str(
            _session_payload(data),
            context=ws.aad_context("payload_ciphertext"),
        )
        await _build_children(session, boundary, ws, data.get("exercises", []))
        await _apply_route(session, boundary, ws, prepared, store=store)
        if (pulled := data.get("_pulled_summary")) is not None:
            _apply_vendor_summary(ws, pulled)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.workout_update,
        family_id=family_id,
        resource=str(ws.id),
    )
    return await _decrypt_session(
        session, family_id, ws, principal, reuse_audit=True, cipher=cipher
    )


def _decrypt_with(cipher: FamilyCipher, ws: WorkoutSession, exercises, sets_by_ex) -> dict:
    meta = (
        json.loads(
            cipher.decrypt_str(ws.payload_ciphertext, context=ws.aad_context("payload_ciphertext"))
        )
        if ws.payload_ciphertext
        else {}
    )
    ex_out = []
    for we in exercises:
        epayload = (
            json.loads(
                cipher.decrypt_str(
                    we.payload_ciphertext, context=we.aad_context("payload_ciphertext")
                )
            )
            if we.payload_ciphertext
            else {}
        )
        sets_out = []
        for wset in sets_by_ex.get(we.id, []):
            sp = (
                json.loads(
                    cipher.decrypt_str(
                        wset.payload_ciphertext, context=wset.aad_context("payload_ciphertext")
                    )
                )
                if wset.payload_ciphertext
                else {}
            )
            sets_out.append(
                {
                    "id": wset.id,
                    "set_type": wset.set_type,
                    "completed": wset.completed,
                    **{k: sp.get(k) for k in _SET_FIELDS},
                }
            )
        ex_out.append(
            {
                "id": we.id,
                "catalog_item_id": we.catalog_item_id,
                "name": epayload.get("name", "Exercise"),
                "measurement_type": we.measurement_type,
                "superset_group": we.superset_group,
                "rest_seconds": we.rest_seconds,
                "note": epayload.get("note"),
                "sets": sets_out,
            }
        )
    return {
        "id": ws.id,
        "member_id": ws.member_id,
        "performed_on": ws.performed_on,
        "activity_type": ws.activity_type,
        "status": ws.status,
        "started_at": ws.started_at,
        "ended_at": ws.ended_at,
        "source": ws.source,
        "source_app": ws.source_app,
        "external_id": ws.external_id,
        "elapsed_seconds": meta.get("elapsed_seconds"),
        "avg_hr": meta.get("avg_hr"),
        "max_hr": meta.get("max_hr"),
        "calories": meta.get("calories"),
        "tz_offset_min": meta.get("tz_offset_min"),
        "position": ws.position,
        "title": meta.get("title"),
        "notes": meta.get("notes"),
        "class_name": meta.get("class_name"),
        "studio": meta.get("studio"),
        "instructor": meta.get("instructor"),
        "duration_min": meta.get("duration_min"),
        "exercises": ex_out,
        "has_route": ws.has_route,
        "total_distance_m": ws.total_distance_m,
        "elevation_gain_m": ws.elevation_gain_m,
        "elevation_loss_m": ws.elevation_loss_m,
        "moving_seconds": ws.moving_seconds,
        "break_count": ws.break_count,
    }


async def _load_children(
    session: AsyncSession, session_ids: list[uuid.UUID]
) -> tuple[dict[uuid.UUID, list[WorkoutExercise]], dict[uuid.UUID, list[WorkoutSet]]]:
    ex_by_session: dict[uuid.UUID, list[WorkoutExercise]] = {}
    sets_by_ex: dict[uuid.UUID, list[WorkoutSet]] = {}
    if not session_ids:
        return ex_by_session, sets_by_ex
    exercises = list(
        (
            await session.execute(
                select(WorkoutExercise)
                .where(WorkoutExercise.session_id.in_(session_ids))
                .order_by(WorkoutExercise.position)
            )
        ).scalars()
    )
    for e in exercises:
        ex_by_session.setdefault(e.session_id, []).append(e)
    ex_ids = [e.id for e in exercises]
    if ex_ids:
        sets = list(
            (
                await session.execute(
                    select(WorkoutSet)
                    .where(WorkoutSet.exercise_id.in_(ex_ids))
                    .order_by(WorkoutSet.position)
                )
            ).scalars()
        )
        for s in sets:
            sets_by_ex.setdefault(s.exercise_id, []).append(s)
    return ex_by_session, sets_by_ex


async def _decrypt_session(
    session: AsyncSession,
    family_id: uuid.UUID,
    ws: WorkoutSession,
    principal: Principal,
    *,
    reuse_audit: bool = False,
    cipher: FamilyCipher | None = None,
) -> dict:
    ex_by_session, sets_by_ex = await _load_children(session, [ws.id])
    async with family_cipher_scope(
        session, family_id, principal, reason="read workout", cipher=cipher
    ) as boundary:
        out = _decrypt_with(boundary, ws, ex_by_session.get(ws.id, []), sets_by_ex)
    if not reuse_audit:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.workout_read,
            family_id=family_id,
            resource=str(ws.id),
        )
    return out


# Patient-owned session fields a connector replay must carry into replace_workout_session,
# which rewrites the payload and rebuilds the exercises (the exercises are carried too).
_PATIENT_SESSION_KEYS = ("notes", "class_name", "studio", "instructor")


async def pulled_replay_state(
    session: AsyncSession,
    family_id: uuid.UUID,
    ws: WorkoutSession,
    principal: Principal,
    *,
    cipher: FamilyCipher | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """For a connector replay, in one boundary (the sync's own, when it passes ``cipher``):
    the stored ``vendor_sha256`` and the current session values in
    ``create/replace_workout_session``'s input shape. The boundary open is the audit record
    of this read (its ``key_unwrap`` row); no ``workout_read`` row, because a sync replays
    every overlapping workout every pull."""
    ex_by_session, sets_by_ex = await _load_children(session, [ws.id])
    async with family_cipher_scope(
        session, family_id, principal, reason="compare pulled workout", cipher=cipher
    ) as boundary:
        meta = (
            json.loads(
                boundary.decrypt_str(
                    ws.payload_ciphertext, context=ws.aad_context("payload_ciphertext")
                )
            )
            if ws.payload_ciphertext
            else {}
        )
        current = _decrypt_with(boundary, ws, ex_by_session.get(ws.id, []), sets_by_ex)
    return meta.get("vendor_sha256"), current


async def list_workout_sessions(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    start: datetime.date | None,
    end: datetime.date | None,
    principal: Principal,
    *,
    limit: int = HISTORY_DEFAULT_LIMIT,
    cursor: str | None = None,
    exclude_private: bool = False,
) -> HistoryPage[dict]:
    """One keyset page of decrypted sessions (with children), newest ``(performed_on, id)``
    first. No default window: the "previous set" auto-fill pages back as far as it
    needs. Children are counted (≤ 10,000, ≤ 8 MiB) before any of them is loaded.
    ``exclude_private`` applies the egress source predicate in SQL before the page limit
    (egress readers: the family and the person must be live, not pending erasure)."""
    where = [WorkoutSession.family_id == family_id]
    filters: dict[str, object] = {"member": member_id, "start": start, "end": end}
    if exclude_private:
        from app.services.private_egress import source_predicate

        where.append(source_predicate("workout_sessions", family_id=family_id))
        filters["private"] = True
    if member_id is not None:
        where.append(WorkoutSession.member_id == member_id)
    if start is not None:
        where.append(WorkoutSession.performed_on >= start)
    if end is not None:
        where.append(WorkoutSession.performed_on <= end)
    page = await read_history_page(
        session,
        model=WorkoutSession,
        where=where,
        date_key=WorkoutSession.performed_on,
        date_kind="date",
        scope=history_scope("workout-sessions", family_id, **filters),
        limit=limit,
        cursor=cursor,
        ciphertext=[WorkoutSession.payload_ciphertext],
        # Exercises and their sets load with each session: the page ends at the last
        # session whose children fit (≤ 10,000 rows, ≤ 8 MiB), before any is loaded.
        children=[
            child_cost(
                WorkoutExercise.session_id,
                WorkoutExercise.id,
                [WorkoutExercise.payload_ciphertext],
            ),
            child_cost(
                WorkoutExercise.session_id,
                WorkoutSet.id,
                [WorkoutSet.payload_ciphertext],
                join=WorkoutExercise,
            ),
        ],
    )
    rows = page.items
    if not rows:
        return HistoryPage([], page.next_cursor)
    ex_by_session, sets_by_ex = await _load_children(session, [r.id for r in rows])
    async with open_family_cipher(
        session, family_id, principal, reason="read workouts", for_write=False
    ) as cipher:
        # AES-GCM releases the GIL — decrypt the whole batch off the event loop.
        out = await asyncio.to_thread(
            lambda: [
                _decrypt_with(cipher, ws, ex_by_session.get(ws.id, []), sets_by_ex) for ws in rows
            ]
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.workout_read,
        family_id=family_id,
    )
    return HistoryPage(out, page.next_cursor)


async def get_workout_session(
    session: AsyncSession, family_id: uuid.UUID, session_id: uuid.UUID
) -> WorkoutSession | None:
    ws = await session.get(WorkoutSession, session_id)
    if ws is None or ws.family_id != family_id:
        return None
    return ws


async def read_workout_session(
    session: AsyncSession, family_id: uuid.UUID, ws: WorkoutSession, principal: Principal
) -> dict:
    """One decrypted session with its children, audited — the full create result a keyed
    route import replays after a lost answer."""
    return await _decrypt_session(session, family_id, ws, principal)


async def get_workout_route(
    session: AsyncSession,
    family_id: uuid.UUID,
    ws: WorkoutSession,
    principal: Principal,
) -> dict:
    """Lazy-load + decrypt a session's GPS track. Backend-aware: from the external blob store
    when the route lives on the "fs" backend, else from the `deferred` DB column (queried
    explicitly — never touch ws.route_ciphertext directly, which would trigger an implicit
    async lazy-load and fail). A legacy "db" route reads unchanged. Audited; returns
    {"points": [...]}."""
    if ws.route_storage_backend != BACKEND_DB or ws.route_storage_ref:
        ct: bytes | None = await get_blob_store().get(ws.route_storage_ref)
    else:
        ct = (
            await session.execute(
                select(WorkoutSession.route_ciphertext).where(WorkoutSession.id == ws.id)
            )
        ).scalar_one_or_none()
    if not ct:
        return {"points": []}
    async with open_family_cipher(
        session, family_id, principal, reason="read workout route", for_write=False
    ) as cipher:
        data = json.loads(
            decompress_blob(
                cipher.decrypt(ct, context=ws.route_aad_context("route_ciphertext"))
            ).decode()
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.workout_read,
        family_id=family_id,
        resource=str(ws.id),
    )
    # Rows written before ingest validated the bounds can hold out-of-range fixes; drop those
    # rather than let WorkoutRouteOut turn the whole track into a permanent 500.
    return {"points": valid_route_points(data.get("points") or [])}


# --- goal ----------------------------------------------------------------


async def get_or_create_goal(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> WorkoutGoal:
    goal = (
        await session.execute(
            select(WorkoutGoal).where(
                WorkoutGoal.member_id == member_id, WorkoutGoal.family_id == family_id
            )
        )
    ).scalar_one_or_none()
    if goal is None:
        goal = WorkoutGoal(family_id=family_id, member_id=member_id)
        session.add(goal)
        await session.flush()
    return goal


# --- routines (Tier-0 templates) -----------------------------------------


async def create_routine(session: AsyncSession, family_id: uuid.UUID, data: dict) -> WorkoutRoutine:
    routine = WorkoutRoutine(
        family_id=family_id,
        member_id=data.get("member_id"),
        name=data["name"],
        activity_type=data.get("activity_type") or "strength_training",
        notes=data.get("notes"),
        exercises=data.get("exercises", []),
        shared=bool(data.get("shared", False)),
    )
    session.add(routine)
    await session.flush()
    return routine


async def list_routines(session: AsyncSession, family_id: uuid.UUID) -> list[WorkoutRoutine]:
    return list(
        (
            await session.execute(
                select(WorkoutRoutine)
                .where(WorkoutRoutine.family_id == family_id)
                .order_by(WorkoutRoutine.name)
            )
        ).scalars()
    )


async def get_routine(
    session: AsyncSession, family_id: uuid.UUID, routine_id: uuid.UUID
) -> WorkoutRoutine | None:
    routine = await session.get(WorkoutRoutine, routine_id)
    if routine is None or routine.family_id != family_id:
        return None
    return routine


async def create_workout_plan(
    session: AsyncSession, family_id: uuid.UUID, data: dict
) -> WorkoutPlan:
    plan = WorkoutPlan(
        family_id=family_id,
        member_id=data.get("member_id"),
        name=data["name"],
        notes=data.get("notes"),
        days=data.get("days", []),
    )
    session.add(plan)
    await session.flush()
    return plan


async def list_workout_plans(session: AsyncSession, family_id: uuid.UUID) -> list[WorkoutPlan]:
    return list(
        (
            await session.execute(
                select(WorkoutPlan)
                .where(WorkoutPlan.family_id == family_id)
                .order_by(WorkoutPlan.name)
            )
        ).scalars()
    )


async def get_workout_plan(
    session: AsyncSession, family_id: uuid.UUID, plan_id: uuid.UUID
) -> WorkoutPlan | None:
    plan = await session.get(WorkoutPlan, plan_id)
    if plan is None or plan.family_id != family_id:
        return None
    return plan


__all__ = [
    "search_catalog",
    "create_catalog_item",
    "create_workout_session",
    "replace_workout_session",
    "list_workout_sessions",
    "get_workout_session",
    "get_workout_route",
    "load_route_ciphertext",
    "delete_route_blob",
    "get_or_create_goal",
    "create_routine",
    "list_routines",
    "get_routine",
    "create_workout_plan",
    "list_workout_plans",
    "get_workout_plan",
]
