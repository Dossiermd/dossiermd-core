"""Global search across a unit's people, documents, records, and other named entities.

Tier-0 names (people, collection names, lab panel types, meal presets, workout routines) match
cheaply in SQL. Tier-1 names live in encrypted payloads (record titles,
supplement/food/workout/exercise names, event titles, care-provider names, file and
custom-metric names) — those are served from a per-family **transient
in-process index** built once through the audited crypto boundary and cached behind a short TTL,
so repeat searches are instant and the WHOLE corpus stays findable. Document texts are read per
query, in batches within a budget. Tier-2 (`exclude_from_processing`) rows are excluded from both.
Reference catalogs (global food/exercise/supplement libraries) are intentionally NOT searched —
they'd flood results with rows the user doesn't own.
"""

from __future__ import annotations

import asyncio
import datetime
import uuid
from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import CurrentUser, refresh_current_user, require_family_access
from app.models.audit import AuditAction
from app.models.document import DocumentCollection
from app.models.exercise import WorkoutRoutine
from app.models.family import FamilyMember, Membership
from app.models.lab import LabPanel
from app.models.measurement import Measurement, MeasurementChunk
from app.models.nutrition import MealPreset
from app.models.supplement import Supplement
from app.schemas import SearchHit, SearchResults
from app.security.boundary import open_family_cipher
from app.security.envelope import PRIVATE_UNREADABLE
from app.security.locks import acquire_family_crypto_read_lock
from app.security.tno_metadata import hydrate_member_display_names
from app.services.members import family_names
from app.services.private_egress import PROCESSING_SOURCES, source_predicate
from app.services.search_index import (
    FamilySearchIndex,
    SearchEntry,
    _score,
    _within_edit1,
    current_search_entries,
    get_family_index,
    live_search_members,
    search_document_text,
)
from app.services.supplement import decrypt_payload

router = APIRouter(prefix="/families/{family_id}", tags=["search"])

_TIER0_LIMIT = 25
_TIER1_LIMIT = 50  # ranked matches drawn from the warm index
_PRIVATE_SCAN_LIMIT = 500
_PRIVATE_HIT_LIMIT = 50
_PRIVATE_BATCH_SIZE = 100


async def _tier2_ids(
    session: AsyncSession, family_id: uuid.UUID, matches: Sequence[SearchEntry | SearchHit]
) -> set[tuple[str, uuid.UUID]]:
    # Final event revalidation passes DTOs; the cache policy uses string identities.
    entries = [
        SearchEntry(
            entry.kind,
            str(entry.id),
            str(entry.member_id) if entry.member_id else None,
            entry.title,
            entry.subtitle or "",
            "",
            entry.regimen_kind,
        )
        for entry in matches
    ]
    allowed = {
        (entry.kind, entry.id)
        for entry in await current_search_entries(session, family_id, entries, lock=True)
    }
    return {
        (entry.kind, uuid.UUID(str(entry.id)))
        for entry in matches
        if (entry.kind, str(entry.id)) not in allowed
    }


async def _search_self_id(
    session: AsyncSession, family_id: uuid.UUID, current: CurrentUser
) -> uuid.UUID | None:
    await refresh_current_user(session, current)
    membership = await session.scalar(
        select(Membership.id).where(
            Membership.family_id == family_id, Membership.user_id == current.user_id
        )
    )
    if membership is None:
        raise HTTPException(403, "not a member of this family")
    return await session.scalar(
        select(FamilyMember.id).where(
            FamilyMember.family_id == family_id, FamilyMember.user_id == current.user_id
        )
    )


async def _own_private_regimen_hits(
    session: AsyncSession, family_id: uuid.UUID, current: CurrentUser, needle: str
) -> tuple[list[SearchHit], bool]:
    """Bounded human read; none of this plaintext enters the shared family index."""
    self_id = await _search_self_id(session, family_id, current)
    if self_id is None:
        return [], False
    base = select(Supplement).where(
        Supplement.family_id == family_id,
        Supplement.member_id == self_id,
        Supplement.exclude_from_processing.is_(True),
    )
    cursor: tuple[datetime.datetime, uuid.UUID] | None = None
    scanned = 0
    matched = 0
    scored: list[tuple[int, SearchHit]] = []
    try:
        async with open_family_cipher(
            session,
            family_id,
            current.principal,
            reason="own private regimen search",
            for_write=False,
        ) as cipher:
            while scanned < _PRIVATE_SCAN_LIMIT:
                if await _search_self_id(session, family_id, current) != self_id:
                    return [], False
                statement = base
                if cursor is not None:
                    statement = statement.where(
                        tuple_(Supplement.created_at, Supplement.id) < cursor
                    )
                rows = list(
                    (
                        await session.scalars(
                            statement.order_by(Supplement.created_at.desc(), Supplement.id.desc())
                            .limit(min(_PRIVATE_BATCH_SIZE, _PRIVATE_SCAN_LIMIT - scanned))
                            .execution_options(populate_existing=True)
                        )
                    ).all()
                )
                if not rows:
                    break
                for row in rows:
                    scanned += 1
                    # Old/imported custom kinds are valid storage, not a search discriminator.
                    if row.kind not in {"medication", "supplement"}:
                        continue
                    try:
                        payload = decrypt_payload(cipher, row)
                    except PRIVATE_UNREADABLE:
                        continue
                    title = str(
                        payload.get("name")
                        or ("Medication" if row.kind == "medication" else "Supplement")
                    )
                    haystack = f"{title} {payload.get('brand') or ''}".lower()
                    score = _score(needle, title.lower(), haystack)
                    if (
                        score is None
                        and len(needle) >= 4
                        and any(_within_edit1(needle, token) for token in title.lower().split())
                    ):
                        score = 5
                    if score is not None:
                        matched += 1
                        scored.append(
                            (
                                score,
                                SearchHit(
                                    kind="supplement",
                                    id=row.id,
                                    member_id=row.member_id,
                                    title=title,
                                    regimen_kind="medication"
                                    if row.kind == "medication"
                                    else "supplement",
                                ),
                            )
                        )
                        # Stable SQL recency/id order breaks ties; retain only the best 50.
                        scored.sort(key=lambda pair: pair[0])
                        del scored[_PRIVATE_HIT_LIMIT:]
                cursor = (rows[-1].created_at, rows[-1].id)
            extra = False
            if scanned == _PRIVATE_SCAN_LIMIT:
                extra = (
                    await session.scalar(
                        select(Supplement.id)
                        .where(
                            Supplement.family_id == family_id,
                            Supplement.member_id == self_id,
                            Supplement.exclude_from_processing.is_(True),
                            tuple_(Supplement.created_at, Supplement.id) < cursor,
                        )
                        .limit(1)
                    )
                    is not None
                )
    except HTTPException:
        raise
    except Exception:
        # No exception, query or payload in the response/log.
        raise HTTPException(503, "Private regimen search is unavailable. Try again.") from None
    return [hit for _, hit in scored], extra or matched > _PRIVATE_HIT_LIMIT


async def _revalidate_regimen_hits(
    session: AsyncSession,
    family_id: uuid.UUID,
    current: CurrentUser,
    public_hits: list[SearchHit],
    private_hits: list[SearchHit],
) -> list[SearchHit]:
    self_id = await _search_self_id(session, family_id, current)
    ids = {hit.id for hit in public_hits + private_hits if hit.kind == "supplement"}
    rows = (
        (
            await session.execute(
                select(
                    Supplement.id,
                    Supplement.member_id,
                    Supplement.kind,
                    Supplement.exclude_from_processing,
                ).where(Supplement.family_id == family_id, Supplement.id.in_(ids))
            )
        ).all()
        if ids
        else []
    )
    by_id = {row.id: row for row in rows}  # fresh columns, never identity-map state

    def allowed(hit: SearchHit, private: bool) -> bool:
        row = by_id.get(hit.id)
        return (
            row is not None
            and row.member_id == hit.member_id
            and (hit.regimen_kind is None or hit.regimen_kind == row.kind)
            and (
                row.exclude_from_processing and row.member_id == self_id
                if private
                else not row.exclude_from_processing
            )
        )

    public_hits = [hit for hit in public_hits if hit.kind != "supplement" or allowed(hit, False)]
    private_hits = [hit for hit in private_hits if allowed(hit, True)]
    names = await family_names(
        session, family_id, {hit.member_id for hit in private_hits if hit.member_id}
    )
    for hit in private_hits:
        label = "Medication" if hit.regimen_kind == "medication" else "Supplement"
        hit.subtitle = f"{label} · {names[hit.member_id]}" if hit.member_id in names else label
    # A cached reminder can still name a regimen privatized during the private scan.
    # Reuse the early guard's linked-event policy at final assembly, without decrypting.
    private_events = await _tier2_ids(
        session, family_id, [hit for hit in public_hits if hit.kind == "event"]
    )
    public_hits = [hit for hit in public_hits if (hit.kind, hit.id) not in private_events]
    seen = {(hit.kind, hit.id) for hit in public_hits}
    return public_hits + [hit for hit in private_hits if (hit.kind, hit.id) not in seen]


async def _newest_readings(
    session: AsyncSession, family_id: uuid.UUID, member_ids: set[uuid.UUID], tokens: set[str]
) -> list[tuple[uuid.UUID, uuid.UUID, str]]:
    """``(id, member_id, custom_metric)`` of the newest reading of each of these custom series.
    A fully compacted series has no rows left, so its packed chunks count too."""
    found: list[tuple[uuid.UUID, uuid.UUID, str]] = []
    if not tokens:
        return found
    sources: tuple[tuple[Any, Any, Any], ...] = (
        (
            Measurement,
            Measurement.measured_at,
            source_predicate("measurements", family_id=family_id),
        ),
        (MeasurementChunk, MeasurementChunk.start_at, MeasurementChunk.family_id == family_id),
    )
    for model, at, live in sources:
        rank = func.row_number().over(
            partition_by=(model.member_id, model.custom_metric), order_by=(at.desc(), model.id)
        )
        ranked = (
            select(model.id, model.member_id, model.custom_metric, at.label("at"), rank.label("n"))
            .where(
                live,
                model.member_id.in_(member_ids),
                model.metric_type == "other",
                model.custom_metric.in_(tokens),
            )
            .subquery()
        )
        rows = await session.execute(
            select(ranked.c.id, ranked.c.member_id, ranked.c.custom_metric)
            .where(ranked.c.n == 1)
            .order_by(ranked.c.at.desc())
            .limit(_TIER1_LIMIT)
        )
        found += [(rid, mid, token) for rid, mid, token in rows]
    return found


@router.get(
    "/search",
    response_model=SearchResults,
    responses={503: {"description": "Private regimen search is unavailable; retry this request."}},
)
async def search(
    family_id: uuid.UUID,
    q: str = Query(min_length=1, max_length=100),
    include_own_private_regimen: bool = Query(default=False),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> SearchResults:
    needle = q.strip().lower()
    if not needle:
        return SearchResults(query=q, hits=[])
    like = f"%{needle}%"
    hits: list[SearchHit] = []
    truncated = False

    # Authentication has only read metadata. Return its connection before admission so
    # queued requests cannot exhaust the pool needed by the independent cold build.
    await session.rollback()

    async def authorize(read_session: AsyncSession) -> None:
        await refresh_current_user(read_session, current)
        await require_family_access(family_id, current, read_session)

    # Admission carries neither a connection nor locks. Recheck after each unlocked gap.
    index = await get_family_index(session, family_id, current.principal, authorize=authorize)

    def by_name(e: SearchEntry) -> bool:
        """A file whose name holds the query, not one that is only a typo away from it."""
        return e.kind == "document" and _score(needle, e.title.lower(), e.haystack) is not None

    named = {uuid.UUID(e.id) for e in index.entries if by_name(e)}
    texts, all_read = await search_document_text(
        session,
        family_id,
        current.principal,
        needle,
        found=named,
        limit=max(0, _TIER1_LIMIT - len(named)),
        authorize=authorize,
        session_id=current.session_id,
    )
    await acquire_family_crypto_read_lock(session, family_id)
    await authorize(session)
    allowed_members = await live_search_members(session, family_id)

    # All family members up front (few) — for names + the people search.
    members = list(
        (
            await session.execute(
                select(FamilyMember).where(
                    FamilyMember.family_id == family_id, FamilyMember.id.in_(allowed_members)
                )
            )
        ).scalars()
    )
    await hydrate_member_display_names(session, family_id, members, skip_damaged=True)
    names = {m.id: m.display_name for m in members}

    def who(mid: uuid.UUID | None) -> str:
        return names.get(mid, "") if mid else ""

    def sub(label: str, mid: uuid.UUID | None) -> str:
        w = who(mid)
        return f"{label} · {w}" if w else label

    # People (Tier-0).
    for m in members:
        if needle in m.display_name.lower():
            hits.append(
                SearchHit(
                    kind="member",
                    id=m.id,
                    title=m.display_name,
                    subtitle="Person",
                    member_id=m.id,
                )
            )

    # --- Tier-0 name matches (cheap SQL) -------------------------------------
    async def tier0(model, kind: str, label: str):
        eligible = (
            source_predicate(model.__tablename__, family_id=family_id)
            if model.__tablename__ in PROCESSING_SOURCES
            else or_(model.member_id.is_(None), model.member_id.in_(allowed_members))
        )
        rows = list(
            (
                await session.execute(
                    select(model)
                    .where(
                        model.family_id == family_id,
                        eligible,
                        func.lower(model.name).like(like),
                    )
                    .order_by(model.created_at.desc())
                    .limit(_TIER0_LIMIT)
                )
            ).scalars()
        )
        for r in rows:
            hits.append(
                SearchHit(
                    kind=kind,
                    id=r.id,
                    title=r.name,
                    subtitle=sub(label, r.member_id),
                    member_id=r.member_id,
                )
            )

    await tier0(DocumentCollection, "collection", "Scan collection")
    await tier0(MealPreset, "food", "Saved meal")
    await tier0(WorkoutRoutine, "workout", "Workout routine")

    # Lab panels (Tier-0 panel_type catalog key, e.g. "lipid_panel").
    for p in (
        await session.execute(
            select(LabPanel)
            .where(
                source_predicate("lab_panels", family_id=family_id),
                func.lower(LabPanel.panel_type).like(like),
            )
            .order_by(LabPanel.collected_on.desc())
            .limit(_TIER0_LIMIT)
        )
    ).scalars():
        hits.append(
            SearchHit(
                kind="lab_panel",
                id=p.id,
                title=p.panel_type.replace("_", " ").title(),
                subtitle=sub(f"Lab panel · {p.collected_on}", p.member_id),
                member_id=p.member_id,
            )
        )

    # Custom series. The index holds their names; a live reading decides what is still there.
    series_names = {
        (uuid.UUID(str(e.member_id)), e.id): e.title
        for e in index.entries
        if e.kind == "measurement" and needle in e.haystack
    }
    seen_series: set[tuple[str, uuid.UUID]] = set()
    for reading_id, member_id, token in await _newest_readings(
        session, family_id, allowed_members, {token for _, token in series_names}
    ):
        name = series_names.get((member_id, token))
        if name is None or (name.lower(), member_id) in seen_series:
            continue
        seen_series.add((name.lower(), member_id))
        hits.append(
            SearchHit(
                kind="measurement",
                id=reading_id,
                title=name,
                subtitle=sub("Custom metric", member_id),
                member_id=member_id,
            )
        )

    # --- Tier-1 matches (warm in-process index) -----------------------------------------------
    # Built once through the audited boundary and cached in-process behind a short TTL, covering
    # the whole corpus (older content stays findable). A cache hit does no decryption.
    truncated = truncated or index.truncated or not all_read
    index = FamilySearchIndex(
        await current_search_entries(
            session, family_id, [e for e in index.entries if e.kind != "measurement"]
        ),
        index.built,
        index.truncated,
    )
    matches = await asyncio.to_thread(index.search, needle, _TIER1_LIMIT)  # O(corpus), off-loop

    # Files have a limit of their own (`FamilySearchIndex.search`): texts fill what the names left,
    # and names that are only a typo away come last.
    typos = [e for e in matches if e.kind == "document" and not by_name(e)]
    matches = [e for e in matches if e.kind != "document" or by_name(e)]
    matches += [
        SearchEntry(
            kind="document",
            id=str(doc_id),
            member_id=str(member_id) if member_id else None,
            title=title,
            subtitle=sub("Document · matched text", member_id),
            haystack="",
        )
        for doc_id, member_id, title in texts
    ]
    in_text = {str(doc_id) for doc_id, _, _ in texts}
    files = sum(e.kind == "document" for e in matches)
    matches += [e for e in typos if e.id not in in_text][: max(0, _TIER1_LIMIT - files)]

    # Serve-time Tier-2 guard: the cache can lag a just-privatized row (cross-worker, or a write
    # uncommitted when a build ran). Re-check exclude_from_processing in committed DB state and
    # drop any now-private ids — cheap, decrypt-free, keeps the Tier-2 invariant airtight.
    private = await _tier2_ids(session, family_id, matches)

    seen: set[tuple[str, uuid.UUID]] = {(h.kind, h.id) for h in hits}
    for e in matches:
        eid = uuid.UUID(e.id)
        if (e.kind, eid) in private or (e.kind, eid) in seen:
            continue
        seen.add((e.kind, eid))
        hits.append(
            SearchHit(
                kind=e.kind,  # type: ignore[arg-type]
                id=eid,
                title=e.title,
                subtitle=e.subtitle,
                member_id=uuid.UUID(e.member_id) if e.member_id else None,
                regimen_kind=e.regimen_kind,
            )
        )

    private_hits: list[SearchHit] = []
    if include_own_private_regimen:
        private_hits, private_truncated = await _own_private_regimen_hits(
            session, family_id, current, needle
        )
        truncated = truncated or private_truncated

    # Per-search PHI-access audit (attributes cache hits too; the build's key_unwrap records the
    # decryption). Independent of cache warmth, matching the old per-search audit.
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=current.principal.actor_id,
        action=AuditAction.record_read,
        family_id=family_id,
        reason="global search",
    )

    hits = await _revalidate_regimen_hits(session, family_id, current, hits, private_hits)
    return SearchResults(query=q, hits=hits, truncated=truncated)
