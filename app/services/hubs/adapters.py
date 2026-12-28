"""Rich-panel data for EGRESS/ARCHIVE mode only.

In-app, rich tiles answer status="client" and the existing self-fetching components
render them. For the share link, print and the offline archive there is no client fetch,
so these adapters return the same data those components fetch — from the existing
services, through the request's cipher.
"""

from __future__ import annotations

import datetime
import json
from typing import Any

from sqlalchemy import func, select

from app.config import get_settings
from app.models.assessment import Assessment
from app.models.checkin import DailyCheckin
from app.models.cycle import CycleLog
from app.models.document import Document, RecordDocumentLink, ScanStatus
from app.models.dose import DoseLog
from app.models.episode import Episode
from app.models.measurement import MetricType
from app.models.nutrition import FoodEntry
from app.models.record import MedicalRecord
from app.models.schedule import CalendarEvent
from app.models.sleep import SleepEntry
from app.models.stand_test import StandTest
from app.schemas import DoseLogOut, EventOut, OrthostaticSummaryOut, TriggerAnalysisOut
from app.schemas.hubs import CarbDay, TileDetail, TileResult
from app.security.envelope import PRIVATE_UNREADABLE
from app.security.tno_metadata import hydrate_documents_with_cipher, index_values_with_cipher
from app.services.condition_pack_catalog import (
    SRC_CHECKIN_SCALE,
    SRC_CHECKIN_TOGGLE,
    SRC_CYCLE,
    SRC_MEASUREMENT,
    SRC_SLEEP,
    ConditionPack,
    get_pack,
)
from app.services.history_pages import DerivedHistoryTooLarge, preflight_rows
from app.services.hubs.context import ResolveContext, TileError, envelope
from app.services.hubs.glance import egress_event, public_event_filters, regimen_rows
from app.services.hubs.screening import EVENT_TYPES, SCREENINGS, matches
from app.services.hubs.series import count_raw, measurement_spec, measurement_summary_for
from app.services.hubs.windows import Win
from app.services.nutrition import decrypt_food
from app.services.private_egress import EgressPurpose, source_predicate
from app.services.questionnaire_catalog import get as get_questionnaire
from app.services.read_budgets import (
    DERIVED_HISTORY_BYTE_CAP,
    DERIVED_HISTORY_ROW_CAP,
    RAW_READING_CAP,
)
from app.services.stand_test import orthostatic_summary
from app.services.triggers import compute_triggers, day_bounds

# ↔ web/components/TriggersPanel.tsx, Android HubPanels.kt, iOS HubPanels.swift.
TRIGGER_ANALYSIS_DAYS = 180


async def glucose(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    summary = await measurement_summary_for(ctx, MetricType.blood_glucose, None, win)
    if summary is None:
        return envelope(tile, win, "empty")
    # ↔ web/src/components/glucoseSummary.ts (share/print/viewer): legacy bands are
    # five consensus bands, not the resolved target's below/within/above bands.
    # Keep the memoised policy summary intact for stat tiles in the same request.
    consensus = summary.consensus_distributions.get(summary.unit or "mmol/L")
    summary = summary.model_copy(update={"bands": consensus.bands if consensus else []})
    return envelope(
        tile,
        win,
        "ok" if summary.n else "unavailable",
        detail=TileDetail(excluded=summary.excluded_unconvertible)
        if summary.excluded_unconvertible
        else None,
        glucose_summary=summary,
    )


async def insulin(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    rows = list(
        (
            await ctx.session.execute(
                select(DoseLog)
                .where(
                    DoseLog.family_id == ctx.family_id,
                    DoseLog.member_id == ctx.member_id,
                    DoseLog.kind == "insulin",
                    DoseLog.taken_at >= win.start,
                    DoseLog.taken_at <= win.end,
                )
                .order_by(DoseLog.taken_at)
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    doses = []
    for d in rows:
        p = json.loads(
            ctx.cipher.decrypt_str(
                d.payload_ciphertext, context=d.aad_context("payload_ciphertext")
            )
        )
        doses.append(
            DoseLogOut(
                id=d.id,
                member_id=d.member_id,
                taken_at=d.taken_at,
                kind=d.kind,
                source=d.source,
                name=p.get("name") or "",
                amount=p.get("amount"),
                unit=p.get("unit"),
                notes=None if ctx.mode == "egress" else p.get("notes"),
            )
        )
    return envelope(tile, win, "ok" if doses else "empty", doses=doses)


async def carbs(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    start_d, end_d = win.dates(ctx.tz)
    rows = list(
        (
            await ctx.session.execute(
                select(FoodEntry).where(
                    FoodEntry.family_id == ctx.family_id,
                    FoodEntry.member_id == ctx.member_id,
                    FoodEntry.logged_on >= start_d,
                    FoodEntry.logged_on <= end_d,
                )
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    by_day: dict[datetime.date, float] = {}
    for e in rows:
        v = (decrypt_food(ctx.cipher, e).get("nutrients") or {}).get("carbs_g")
        if isinstance(v, int | float):
            by_day[e.logged_on] = by_day.get(e.logged_on, 0.0) + float(v)
    days = [CarbDay(day=d, carbs_g=round(v, 1)) for d, v in sorted(by_day.items())]
    return envelope(tile, win, "ok" if days else "empty", carb_days=days)


async def charge_trigger_inputs(
    ctx: ResolveContext, pack: ConditionPack, start: datetime.date, end: datetime.date
) -> set[str]:
    """Match compute_triggers' inputs; count before any decrypt, including packed samples.
    Returns the metrics with too many readings to open: they are not charged, and the analysis
    must leave them out."""
    too_dense: set[str] = set()
    start_dt, after = day_bounds(start, end, ctx.tz)
    end_dt = after - datetime.timedelta(microseconds=1)
    sources = {f.source for f in pack.features}
    tables: list[tuple[Any, Any, Any, Any]] = [(Episode, Episode.started_at, start_dt, end_dt)]
    if SRC_SLEEP in sources:
        tables.append((SleepEntry, SleepEntry.night_of, start, end))
    if sources & {SRC_CHECKIN_SCALE, SRC_CHECKIN_TOGGLE}:
        tables.append((DailyCheckin, DailyCheckin.logged_on, start, end))
    if SRC_CYCLE in sources:
        tables.append((CycleLog, CycleLog.logged_on, start, end))
    for model, date, first, last in tables:
        stmt = (
            select(func.count())
            .select_from(model)
            .where(
                model.family_id == ctx.family_id,
                model.member_id == ctx.member_id,
                date >= first,
                date <= last,
            )
        )
        if model is CycleLog and ctx.mode == "egress":
            stmt = stmt.where(CycleLog.exclude_from_processing.is_(False))
        ctx.budget.charge(int((await ctx.session.execute(stmt)).scalar_one()))
    for feature in pack.features:
        if feature.source == SRC_MEASUREMENT and feature.metric:
            metric, custom = measurement_spec(feature.metric)
            n = await count_raw(ctx, metric, custom, start_dt, end_dt)
            # Conservative preflight: the canonical reader refuses above the tighter of the
            # interactive raw ceiling and the chunk-explosion cap.
            if n > min(RAW_READING_CAP, get_settings().measurement_explode_cap):
                too_dense.add(feature.metric)
            else:
                ctx.budget.charge(n)
    return too_dense


async def triggers(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    pack = get_pack(tile.pack)
    if pack is None:
        raise TileError("unavailable", "reference_missing")
    today = ctx.now.astimezone(ctx.tz).date()
    start = today - datetime.timedelta(days=TRIGGER_ANALYSIS_DAYS - 1)
    # The in-app endpoint and compute_triggers both use the reader's inclusive days.
    first, after = day_bounds(start, today, ctx.tz)
    used = Win(first, after - datetime.timedelta(microseconds=1))
    too_dense = await charge_trigger_inputs(ctx, pack, start, today)
    result = await compute_triggers(
        ctx.session,
        ctx.family_id,
        ctx.member_id,
        ctx.cipher,
        pack,
        start=start,
        end=today,
        exclude_private=ctx.mode == "egress",
        zone=ctx.tz,
        too_dense=too_dense,
    )
    if ctx.mode == "egress":
        result["change_label"] = None  # med_change derives this label from episode notes.
        # A cycle-derived finding is menstrual-cycle data by a second door. The physician
        # report shares it only with its opt-in "cycle" section; a hub share has none.
        cycle = {f.key for f in pack.features if f.source == SRC_CYCLE}
        result["findings"] = [f for f in result["findings"] if f["feature"] not in cycle]
    return envelope(tile, used, "ok", trigger_analysis=TriggerAnalysisOut(pack=tile.pack, **result))


async def stand_test(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    rows = list(
        (
            await ctx.session.execute(
                select(StandTest).where(
                    StandTest.family_id == ctx.family_id, StandTest.member_id == ctx.member_id
                )
            )
        ).scalars()
    )
    if not rows:
        return envelope(
            tile, win, "empty", orthostatic=OrthostaticSummaryOut(count=0, threshold=30, trend=[])
        )
    ctx.budget.charge(len(rows))
    return envelope(
        tile, win, "ok", orthostatic=OrthostaticSummaryOut(**orthostatic_summary(ctx.cipher, rows))
    )


async def episodes(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    from app.api.episodes import _out as episode_out

    # Every candidate in the window is charged (the encrypted kind filter cannot
    # shrink it) from ids + lengths, before any payload is selected or decrypted.
    try:
        rows = await preflight_rows(
            ctx.session,
            select(Episode)
            .where(
                Episode.family_id == ctx.family_id,
                Episode.member_id == ctx.member_id,
                Episode.started_at >= win.start,
                Episode.started_at <= win.end,
            )
            .order_by(Episode.started_at.desc()),
            model=Episode,
            ciphertext=[Episode.payload_ciphertext],
            row_cap=min(DERIVED_HISTORY_ROW_CAP, ctx.budget.limit - ctx.budget.used),
            byte_cap=DERIVED_HISTORY_BYTE_CAP,
        )
    except DerivedHistoryTooLarge:
        raise TileError("unavailable", "too_much_data") from None
    ctx.budget.charge(len(rows))
    wanted = set(tile.kinds)
    out = []
    for e in rows:
        data = json.loads(
            ctx.cipher.decrypt_str(
                e.payload_ciphertext, context=e.aad_context("payload_ciphertext")
            )
        )
        if not wanted or data.get("kind") in wanted:
            item = episode_out(e, data)
            if ctx.mode == "egress":
                item = item.model_copy(
                    # No server catalog defines episode field keys; the open map can carry prose.
                    update={"notes": None, "fields": None}
                )
            out.append(item)
    return envelope(tile, win, "ok" if out else "empty", episodes=out)


async def assessment(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    from app.api.assessments import _assessment_out

    start_d, end_d = win.dates(ctx.tz)
    rows = list(
        (
            await ctx.session.execute(
                select(Assessment)
                .where(
                    Assessment.family_id == ctx.family_id,
                    Assessment.member_id == ctx.member_id,
                    Assessment.questionnaire_key.in_(
                        index_values_with_cipher(
                            ctx.cipher, "questionnaire_key", tile.questionnaire_key
                        )
                    ),
                    Assessment.taken_on >= start_d,
                    Assessment.taken_on <= end_d,
                )
                .order_by(Assessment.taken_on.desc())
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    out = [
        _assessment_out(
            a,
            json.loads(
                ctx.cipher.decrypt_str(
                    a.payload_ciphertext, context=a.aad_context("payload_ciphertext")
                )
            ),
        )
        for a in rows
    ]
    if ctx.mode == "egress":
        questionnaire = get_questionnaire(tile.questionnaire_key)
        keys = {q.id for q in questionnaire.questions} if questionnaire else set()
        # Imports can retain maps written without the create endpoint's catalog validation.
        out = [
            a.model_copy(
                update={
                    "notes": None,
                    "answers": {key: value for key, value in a.answers.items() if key in keys},
                }
            )
            for a in out
        ]
    return envelope(tile, win, "ok" if out else "empty", assessments=out)


async def documents(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    from app.api.documents import _links_by_document, _to_out

    if ctx.record_id is None:
        return envelope(tile, win, "empty", documents=[])
    record = await ctx.session.get(MedicalRecord, ctx.record_id)
    if record is None or record.family_id != ctx.family_id or record.member_id != ctx.member_id:
        raise TileError("unavailable", "reference_missing")
    if ctx.mode == "egress" and record.exclude_from_processing:
        raise TileError("forbidden", "private_item")
    doc_ids = list(
        (
            await ctx.session.execute(
                select(RecordDocumentLink.document_id).where(
                    RecordDocumentLink.record_id == ctx.record_id,
                    RecordDocumentLink.family_id == ctx.family_id,
                    RecordDocumentLink.document_id.is_not(None),
                )
            )
        ).scalars()
    )
    stmt = select(Document).where(
        Document.family_id == ctx.family_id,
        Document.member_id == ctx.member_id,
        Document.id.in_(doc_ids),
    )
    if ctx.mode == "egress":
        # A file the malware scan removed is a tombstone, not one of the patient's documents
        # (the physician report's rule). Metadata only, so a pending document keeps its row.
        stmt = stmt.where(
            source_predicate(
                "documents",
                family_id=ctx.family_id,
                purpose=EgressPurpose.PUBLIC_SHARE,
                check_scan=False,
            ),
            Document.scan_status != ScanStatus.blocked,
        )
    docs = list((await ctx.session.execute(stmt)).scalars()) if doc_ids else []
    docs = hydrate_documents_with_cipher(ctx.cipher, docs)
    links = await _links_by_document(ctx.session, [d.id for d in docs])
    if ctx.mode == "egress":
        linked_ids = {rid for values in links.values() for rid in values}
        public = (
            set(
                (
                    await ctx.session.execute(
                        select(MedicalRecord.id).where(
                            MedicalRecord.family_id == ctx.family_id,
                            MedicalRecord.member_id == ctx.member_id,
                            MedicalRecord.id.in_(linked_ids),
                            MedicalRecord.exclude_from_processing.is_(False),
                        )
                    )
                ).scalars()
            )
            if linked_ids
            else set()
        )
        links = {did: [rid for rid in ids if rid in public] for did, ids in links.items()}
    out = [_to_out(d, links.get(d.id, [])) for d in docs]  # metadata only
    if ctx.mode == "egress":
        out = [d.model_copy(update={"tags": []}) for d in out]
    return envelope(tile, win, "ok" if out else "empty", documents=out)


async def screening(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    from app.api.schedule import _out as event_out
    from app.services.schedule import decrypt_event

    if not tile.keys:  # HubRichTile selects only the named definitions, including none.
        return envelope(tile, win, "empty", events=[])

    rows = list(
        (
            await ctx.session.execute(
                select(CalendarEvent)
                .where(
                    CalendarEvent.family_id == ctx.family_id,
                    CalendarEvent.member_id == ctx.member_id,
                    CalendarEvent.event_type.in_(EVENT_TYPES),
                    *(
                        [
                            *public_event_filters(),
                            source_predicate(
                                "calendar_events",
                                family_id=ctx.family_id,
                                purpose=EgressPurpose.PUBLIC_SHARE,
                            ),
                        ]
                        if ctx.mode == "egress"
                        else []
                    ),
                )
                .order_by(CalendarEvent.scheduled_for.desc())
                .limit(200)
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    events: list[EventOut] = []
    for e in rows:
        try:
            data = decrypt_event(ctx.cipher, e)
        except PRIVATE_UNREADABLE:
            continue
        if not any(matches(data.title, key) for key in tile.keys):
            continue
        item = event_out(e, data, zone=ctx.tz.key)
        if ctx.mode == "egress":
            # One status input per selected screening; never export the source title.
            events.extend(
                egress_event(item, SCREENINGS[key][0])
                for key in dict.fromkeys(tile.keys)
                if matches(data.title, key)
            )
        else:
            events.append(item)
    return envelope(tile, win, "ok" if events else "empty", events=events)


async def medications(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    ids = list(tile.supplement_ids) or None
    supps, intakes = await regimen_rows(
        ctx, win, ids=ids, kind="medication", include_inactive=ids is not None
    )
    return envelope(tile, win, "ok" if supps else "empty", supplements=supps, intakes=intakes)


ADAPTERS = {
    "glucose": glucose,
    "insulin": insulin,
    "carbs": carbs,
    "triggers": triggers,
    "stand_test": stand_test,
    "episodes": episodes,
    "assessment": assessment,
    "documents": documents,
    "screening": screening,
    "medications": medications,
}
