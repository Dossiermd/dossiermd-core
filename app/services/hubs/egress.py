"""Egress mode for hubs — the ONE decision about what a hub may
carry out of the app. The share preview, the shared payload AND web print
(`hub-data egress=true`) all come from ``share_plan``, so what the owner is
told is left out is exactly what is left out."""

from __future__ import annotations

import contextlib
import datetime
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document, RecordDocumentLink
from app.models.lab import LabPanel, LabResult
from app.models.schedule import CalendarEvent, EventStatus, EventType
from app.models.supplement import Supplement
from app.schemas.hubs import DroppedItem
from app.security.envelope import PRIVATE_UNREADABLE, FamilyCipher
from app.security.tno_metadata import (
    REDACTED_FILENAME,
    hydrate_documents_with_cipher,
    index_values_with_cipher,
)
from app.services.hubs.analysis import fallback_label
from app.services.hubs.glance import public_event_filters
from app.services.hubs.labs import analyte_label
from app.services.hubs.screening import EVENT_TYPES, matches
from app.services.hubs.validate import tile_analytes
from app.services.private_egress import EgressPurpose, source_predicate
from app.services.schedule import reminder_event_sql
from app.services.supplement import decrypt_payload as decrypt_supplement

JOURNAL_LABEL = "Mood"
PRIVATE_CONDITION_MESSAGE = (
    "This hub contains information from a private condition and cannot be shared."
)


def private_hub_refusal() -> HTTPException:
    from fastapi import HTTPException

    return HTTPException(409, {"code": "private_source", "message": PRIVATE_CONDITION_MESSAGE})


async def hub_blocked(
    session: AsyncSession, *, family_id: uuid.UUID, hub_id: str, member_id: uuid.UUID | None = None
) -> bool:
    from app.services.hubs.store import _not_found, hub_source_metadata
    from app.services.private_egress import (
        EgressPurpose,
        lock_source_egress_families,
        sources_eligible,
    )

    refs = await hub_source_metadata(
        session, family_id=family_id, hub_id=hub_id, member_id=member_id
    )
    await lock_source_egress_families(session, family_id=family_id, sources=refs, shared=True)
    subjects = frozenset(ref.member_id for ref in refs if ref.member_id is not None)
    if not await sources_eligible(
        session,
        family_id=family_id,
        sources=refs,
        member_ids=subjects,
        purpose=EgressPurpose.COPY_OF_RECORD,
    ):
        raise _not_found()
    return not await sources_eligible(
        session,
        family_id=family_id,
        sources=refs,
        member_ids=subjects,
        purpose=EgressPurpose.PUBLIC_SHARE,
    )


@dataclass
class SharePlan:
    blocked: bool
    tiles: list[Any] = field(default_factory=list)
    dropped: list[DroppedItem] = field(default_factory=list)

    @property
    def included(self) -> list[str]:
        return [t.id for t in self.tiles]


@dataclass(frozen=True)
class _Private:
    supplements: dict[str, tuple[str, str, bool]]  # id -> (name, kind, active)
    analytes: set[str]
    documents: list[str | None]  # filenames linked to the hub's condition; None: can't be read
    events: list[tuple[str, datetime.date, EventStatus, EventType]]


async def _private_facts(
    session: AsyncSession,
    cipher: FamilyCipher,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    record_id: uuid.UUID | None,
    *,
    lab_keys: set[str],
    include_drop_names: bool,
    include_events: bool,
) -> _Private:
    supps = (
        await session.execute(
            select(Supplement).where(
                Supplement.family_id == family_id,
                Supplement.member_id == member_id,
                Supplement.exclude_from_processing.is_(True),
            )
        )
    ).scalars()

    def supplement_name(s: Supplement) -> str:
        if include_drop_names:
            with contextlib.suppress(*PRIVATE_UNREADABLE):
                return decrypt_supplement(cipher, s).get("name") or "Private item"
        return "Private item"

    supplements = {str(s.id): (supplement_name(s), s.kind, bool(s.active)) for s in supps}
    private_labs = set(
        (
            await session.execute(
                select(LabResult.analyte)
                .join(LabPanel, LabResult.panel_id == LabPanel.id)
                .where(
                    LabResult.family_id == family_id,
                    LabResult.member_id == member_id,
                    # Private by the panel's own flag OR its source file's; a blocked
                    # file is not a privacy choice, so the scan state stays out of the notice.
                    ~source_predicate(
                        "lab_results",
                        family_id=family_id,
                        purpose=EgressPurpose.PUBLIC_SHARE,
                        check_scan=False,
                    ),
                )
                .distinct()
            )
        ).scalars()
    )
    # Matched through the index, so no private result is opened to know it is left out.
    analytes = {
        key
        for key in lab_keys
        if private_labs.intersection(index_values_with_cipher(cipher, "analyte", key))
    }
    documents: list[str | None] = []
    if record_id is not None:
        docs = list(
            (
                await session.execute(
                    select(Document)
                    .join(RecordDocumentLink, RecordDocumentLink.document_id == Document.id)
                    .where(
                        Document.family_id == family_id,
                        RecordDocumentLink.record_id == record_id,
                        Document.exclude_from_processing.is_(True),
                    )
                )
            ).scalars()
        )
        if include_drop_names:
            hydrate_documents_with_cipher(cipher, docs)
        documents = [d.filename if d.filename != REDACTED_FILENAME else None for d in docs]
    events = []
    if include_events:
        rows = (
            await session.execute(
                select(CalendarEvent).where(
                    CalendarEvent.family_id == family_id,
                    CalendarEvent.member_id == member_id,
                    ~reminder_event_sql(),
                    ~and_(*public_event_filters()),
                )
            )
        ).scalars()

        def event_title(e: CalendarEvent) -> str:
            if include_drop_names:
                with contextlib.suppress(*PRIVATE_UNREADABLE):
                    return cipher.decrypt_str(
                        e.title_ciphertext, context=e.aad_context("title_ciphertext")
                    )
            return "Private visit"

        events = [(event_title(e), e.scheduled_for, e.status, e.event_type) for e in rows]
    return _Private(supplements, analytes, documents, events)


def _tile_title(tile: Any, private: _Private) -> str | None:
    """For the OWNER's preview list: the tile's own title, else a label from its series."""
    if tile.title:
        return str(tile.title)
    if tile.kind == "mood":
        return JOURNAL_LABEL
    ref = getattr(tile, "ref", None)
    if ref is None:
        return None
    if ref.domain == "supplement":
        try:
            supp = private.supplements.get(str(uuid.UUID(ref.key)))
        except ValueError:
            supp = None
        if supp is not None:
            return supp[0]
    return fallback_label(ref)


def _plan_tile(
    tile: Any, private: _Private, dropped: list[DroppedItem], today: datetime.date
) -> Any:
    def drop(reason: str, label: str | None = None) -> None:
        dropped.append(
            DroppedItem(
                tile_id=tile.id,
                tile_title=_tile_title(tile, private),
                series_label=label,
                reason=reason,
            )
        )

    def private_supplement(key: str) -> tuple[str, str, bool] | None:
        try:
            return private.supplements.get(str(uuid.UUID(key)))
        except ValueError:
            return None  # unresolved refs retain the resolver's per-tile unavailable result

    def block(ref: Any) -> tuple[str, str] | None:
        if ref.domain == "mood":
            return "journal", JOURNAL_LABEL
        if ref.domain == "supplement" and (supp := private_supplement(ref.key)) is not None:
            return "private_item", supp[0]
        return None

    def lab_notice(ref: Any) -> None:
        if ref.domain == "lab" and ref.key in private.analytes:
            drop("private_item", f"{analyte_label(ref.key)} — private results")

    kind = tile.kind
    if kind == "mood":
        drop("journal")
        return None
    if kind in ("stat", "chart", "correlation"):
        refs = [tile.x, tile.y] if kind == "correlation" else [tile.ref]
        for ref in refs:
            if (b := block(ref)) is not None:
                drop(b[0])
                return None
        for ref in refs:
            lab_notice(ref)
        if kind == "chart" and tile.regimen:
            for name, _kind, _active in private.supplements.values():
                drop("private_item", name)
        return tile
    if kind in ("overlay", "compare"):
        if kind == "compare" and tile.mode != "regimen_change":
            # A mode switch can leave an unused private anchor in the saved config.
            tile = tile.model_copy(update={"supplement_id": None, "edge": None, "days": None})
        if (
            kind == "compare"
            and tile.mode == "regimen_change"
            and str(tile.supplement_id) in private.supplements
        ):
            drop("private_item")
            return None
        items = list(tile.series) if kind == "overlay" else list(tile.refs)
        keep = []
        first_reason: str | None = None
        for item in items:
            ref = item.ref if kind == "overlay" else item
            if (b := block(ref)) is not None:
                drop(b[0], b[1])
                first_reason = first_reason or b[0]
            else:
                keep.append(item)
        if not keep:
            drop(first_reason or "private_item")
            return None
        for item in keep:
            lab_notice(item.ref if kind == "overlay" else item)
        if kind == "overlay" and "regimen_changes" in tile.markers:
            for name, _kind, _active in private.supplements.values():
                drop("private_item", name)
        return tile.model_copy(update={"series" if kind == "overlay" else "refs": keep})
    if kind in ("adherence", "medications"):
        ids = [str(i) for i in tile.supplement_ids]
        if ids:
            for i in ids:
                if i in private.supplements:
                    drop("private_item", private.supplements[i][0])
            remaining = [i for i in tile.supplement_ids if str(i) not in private.supplements]
            if not remaining:
                drop("private_item")
                return None
            return tile.model_copy(update={"supplement_ids": remaining})
        wanted = "medication" if kind == "medications" else tile.item_kind
        for name, item_kind, active in private.supplements.values():
            if active and (wanted is None or item_kind == wanted):
                drop("private_item", name)
        return tile
    if kind == "lab_trend" and tile.analyte in private.analytes:
        drop("private_item", f"{analyte_label(tile.analyte)} — private results")
        return tile
    if kind == "documents":
        for filename in private.documents:
            drop("private_item", filename)
        return tile
    if kind in ("appointments", "screening"):
        for name, scheduled_for, event_status, event_type in private.events:
            if (
                kind == "screening"
                and event_type in EVENT_TYPES
                and any(matches(name, key) for key in tile.keys)
            ) or (
                kind == "appointments"
                and event_status == EventStatus.scheduled
                and today <= scheduled_for <= today + datetime.timedelta(days=tile.days_ahead)
            ):
                drop("private_item", name)
        return tile
    return tile


async def share_plan(
    session: AsyncSession,
    cipher: FamilyCipher,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    record_id: uuid.UUID | None,
    tiles: list[Any],
    *,
    include_drop_names: bool = False,
    today: datetime.date | None = None,
) -> SharePlan:
    from app.services.private_egress import SourceRef, sources_eligible

    plan = SharePlan(
        blocked=record_id is not None
        and not await sources_eligible(
            session,
            family_id=family_id,
            sources=(SourceRef("medical_records", record_id, member_id),),
            member_ids=frozenset({member_id}),
        )
    )
    if plan.blocked:
        return plan
    private = await _private_facts(
        session,
        cipher,
        family_id,
        member_id,
        record_id,
        lab_keys={key for t in tiles for key in tile_analytes(t)},
        include_drop_names=include_drop_names,
        include_events=any(t.kind in ("appointments", "screening") for t in tiles),
    )
    for tile in tiles:
        kept = _plan_tile(
            tile, private, plan.dropped, today or datetime.datetime.now(tz=datetime.UTC).date()
        )
        if kept is not None:
            plan.tiles.append(kept)
    return plan
