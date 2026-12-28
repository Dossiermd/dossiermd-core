"""Voice assistant — spoken quick-entry with a confirm-before-save loop.

Endpoints:
- ``POST /families/{id}/voice-intent`` — parse an utterance (and the speech engine's other
  hypotheses) into PROPOSED actions (no write). Deterministic grammar first (fully offline);
  an optional LLM tier (privacy-gated) handles utterances the grammar can't classify.
- ``POST /families/{id}/voice-intent/apply-batch`` — write the confirmed actions in ONE
  transaction through the SAME service functions the UI uses (one crypto/audit definition,
  no parallel path). Honours ``Idempotency-Key`` so a retried tap never writes twice.
- ``POST /families/{id}/voice-intent/apply`` — the single-action form (older clients).
- ``POST /voice/transcribe`` — proxy audio to the configured Whisper service (the web
  client's server tier; Android and iOS transcribe on-device). External AI requires
  operator opt-in and receives no regimen hints.

The LLM parse tier only ever sees the user's OWN utterance (never the decrypted regimen —
supplement names are matched LOCALLY through the crypto boundary), and only when external
AI is enabled or the AI service is in-deployment (same guard as the RAG indexer).
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import uuid
from typing import cast
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, Form, Header, HTTPException, Request, UploadFile, status
from fastapi import File as FileParam
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.journal import journal_conflict, journal_unreadable
from app.api.measurement import _reject_measurement_canonical_fields
from app.audit.log import record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_redis,
    refresh_current_user,
    require_family_member,
    require_flag,
    require_locked_family_access,
)
from app.localization import is_valid_timezone
from app.models.audit import ActorType, AuditAction
from app.models.family import FamilyMember
from app.models.measurement import MetricType, ObservationSource
from app.models.nutrition import FoodEntrySource, Meal
from app.models.supplement import Supplement
from app.realtime import publish_change, publish_respelled_reminders
from app.schemas import (
    Nutrients,
    ParserErrorOut,
    RegimenConflictResponse,
    SupplementCreate,
    VoiceAction,
    VoiceApplyBatch,
    VoiceApplyBatchOut,
    VoiceApplyOut,
    VoiceApplyRequest,
    VoiceFoodItem,
    VoiceIntentCandidate,
    VoiceIntentOut,
    VoiceIntentRequest,
    VoiceTranscribeOut,
    WorkoutExerciseIn,
    WorkoutSessionCreate,
    WorkoutSetIn,
)
from app.schemas.measurement_reference import (
    MeasurementRefusalResponse,
    MeasurementSchemaValidationResponse,
)
from app.security.envelope import validate_journal_ciphertext
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_locks
from app.security.tno_metadata import hydrate_member_display_names
from app.services.ai_egress import _is_external_host, ai_service_client
from app.services.day_revision import same_revision
from app.services.dose_schedule import effective_schedule
from app.services.episode import create_episode
from app.services.exercise import create_workout_session
from app.services.feature_flags import (
    PolicyAction,
    PolicyActor,
    require_target_policy,
    resolve_target_flags,
)
from app.services.food_estimate import resolve_fragments, split_food_description
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.journal import (
    JournalEntryUnreadableError,
    journal_day_revision,
    list_journal_entries,
    require_journal_access,
    upsert_journal_entry,
)
from app.services.measurement import (
    MeasurementValue,
    create_dose,
    create_measurement,
    custom_metric_names,
)
from app.services.members import get_member
from app.services.nutrition import create_food_entries_bulk, validate_provenance
from app.services.parser_algorithms import parse_voice_isolated, resolve_voice_member_isolated
from app.services.parser_limits import VoiceAdmissionError, validate_hypothesis
from app.services.private_egress import SourceRef, processing_sources_eligible
from app.services.ratelimit import ai_rate_limit
from app.services.sleep import FUTURE_NIGHT_SLACK_DAYS, create_sleep_entry
from app.services.supplement import (
    RegimenDoseInvalid,
    RegimenDuplicateReviewRequired,
    account_day,
    create_supplement,
    list_supplements,
    log_intake,
    schedule_today,
)
from app.services.voice_intent import (
    IntakeQuantity,
    MemberVocab,
    ParsedIntent,
    SupplementVocab,
    intake_dose_text,
)

router = APIRouter(tags=["voice"])
logger = logging.getLogger(__name__)

# Cap on proxied audio (a few seconds of speech is well under this). Bounds memory on the
# shared process for an anonymous-sized upload before it reaches Whisper.
_AUDIO_MAX_BYTES = 8 * 1024 * 1024
# How far back a spoken time may reach ("on Monday", "3 days ago"). Older is a mistake.
_MAX_BACKDATE = datetime.timedelta(days=30)
# The feature flag behind each kind — a switched-off feature can't be reached by voice either.
_KIND_FLAGS: dict[str, tuple[str, ...]] = {
    "supplement": ("supplements",),
    "measurement": ("measurements",),
    "water": ("measurements",),
    "sleep": ("sleep",),
    "journal": ("journal",),
    "symptom": ("episodes",),
    "food": ("nutrition", "food_estimate"),
    "exercise": ("exercise",),
}
_KIND_NAMES = {"supplement": "Supplement", "measurement": "Measurement", "water": "Water",
               "sleep": "Sleep", "journal": "Journal", "symptom": "Symptom", "food": "Food",
               "exercise": "Exercise"}  # fmt: skip

# The realtime resource each kind's apply branch answers with — a replay has no branch to run.
_APPLY_RESOURCE = {
    "supplement": "supplements",
    "measurement": "measurements",
    "water": "measurements",
    "sleep": "sleep",
    "dose": "doses",
    "journal": "journal",
    "symptom": "episodes",
    "food": "nutrition",
    "exercise": "workouts",
}


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


def _zone(req_tz: str | None, user_tz: str | None) -> ZoneInfo:
    """The zone spoken times mean: the client's (account or device) zone, else the account's,
    else UTC. Only a zone the pinned tzdata knows is accepted."""
    for name in (req_tz, user_tz):
        if name and is_valid_timezone(name):
            try:
                return ZoneInfo(name)
            except (KeyError, ValueError):  # pragma: no cover - validated above
                continue
    return ZoneInfo("UTC")


async def _family_members(session: AsyncSession, family_id: uuid.UUID) -> list[FamilyMember]:
    members = list(
        (
            await session.execute(
                select(FamilyMember).where(
                    FamilyMember.family_id == family_id, FamilyMember.erasure_requested_at.is_(None)
                )
            )
        ).scalars()
    )
    await hydrate_member_display_names(session, family_id, members, skip_damaged=True)
    return members


async def _resolve_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID | None, user_id: uuid.UUID
) -> FamilyMember:
    """The target person: an explicit member (validated in-family) or the caller's own
    'self' person by default."""
    if member_id is not None:
        return await get_member(session, family_id, member_id, detail="person not found")
    # Unfiltered on purpose: a self person pending erasure must reach get_member below and be
    # refused as "person not found", not vanish into "no person to log for".
    rows = (
        await session.execute(select(FamilyMember).where(FamilyMember.family_id == family_id))
    ).scalars()
    own = [m for m in rows if m.user_id == user_id]
    member = next((m for m in own if m.is_self), None) or (own[0] if own else None)
    if member is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no person to log for")
    return await get_member(session, family_id, member.id, detail="person not found")


async def _resolve_or_create_supplement(
    session: AsyncSession,
    family_id: uuid.UUID,
    member: FamilyMember,
    name: str,
    current: CurrentUser,
    now: datetime.datetime,
    day: datetime.date,
) -> tuple[Supplement, bool]:
    """The member's supplement/medication for ``name`` — an exact (case-insensitive) match
    on an active item if one exists, else a freshly-created regimen entry. Returns
    ``(supplement, created)``. Reuse prevents a duplicate on every repeat voice-log. ``day`` is
    the speaker's local day: a new item starts on it, the same day its first dose is filed."""
    wanted = name.strip().lower()
    flags = await resolve_target_flags(session, user_id=current.user.id, family_id=family_id)
    for kind in ("supplement", "medication"):
        if not flags["medications" if kind == "medication" else "supplements"]:
            continue
        for s in await list_supplements(
            session,
            family_id,
            member.id,
            include_inactive=False,
            principal=current.principal,
            today=day,
            kind=kind,
            exclude_private=True,
            now=now,
            include_supply=False,
        ):
            if s.name.strip().lower() == wanted:
                supp = await session.get(Supplement, s.id)
                if supp is not None:
                    return supp, False
    create_req = SupplementCreate(member_id=member.id, name=name.strip(), started_on=day)
    try:
        supp = await create_supplement(
            session,
            family_id=family_id,
            req=create_req,
            principal=current.principal,
            today=account_day(current.user.timezone, now),
            now=now,
            disclosure="automated",
        )
    except RegimenDuplicateReviewRequired as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.detail) from None
    except RegimenDoseInvalid as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
    return supp, True


async def _require_voice_sources(
    session: AsyncSession, family_id: uuid.UUID, sources: tuple[SourceRef, ...]
) -> None:
    """Current metadata only; stored voice selections never grant processing access."""
    if sources and not await processing_sources_eligible(
        session,
        family_id=family_id,
        sources=sources,
        member_ids=frozenset(
            source.member_id for source in sources if source.member_id is not None
        ),
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not available")


async def _supplement_vocab(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID, current: CurrentUser
) -> list[SupplementVocab]:
    """Active non-private regimen items, filtered before decryption — the vocabulary
    a spoken name is matched against."""
    vocab: list[SupplementVocab] = []
    flags = await resolve_target_flags(session, user_id=current.user.id, family_id=family_id)
    for kind in ("supplement", "medication"):
        if not flags["medications" if kind == "medication" else "supplements"]:
            continue
        supps = await list_supplements(
            session,
            family_id,
            member_id,
            include_inactive=False,
            principal=current.principal,
            today=datetime.datetime.now(tz=datetime.UTC).date(),
            kind=kind,
            exclude_private=True,
            include_supply=False,
        )
        vocab += [
            SupplementVocab(id=s.id, name=s.name, kind=kind, dose=s.dose, dose_unit=s.dose_unit)
            for s in supps
        ]
    return vocab


def _llm_egress_ok() -> bool:
    """The LLM parse tier may run only when the AI service is in-deployment, or the
    operator has explicitly enabled external AI (same PHI-egress rule as embeddings)."""
    s = get_settings()
    if not s.ai_service_url:
        return False
    return s.ai_external_enabled or not _is_external_host(s.ai_service_url)


async def _llm_parse(
    text: str, vocab: list[SupplementVocab], *, family_id: uuid.UUID, now: datetime.datetime
) -> ParsedIntent | None:
    """The optional model only receives spoken text; the runner validates its hint."""
    from app.services.parser_algorithms import validate_voice_hint_isolated

    s = get_settings()
    client = await ai_service_client(s.ai_voice_timeout)
    if client is None:
        return None
    try:
        async with client:
            async with client.stream(
                "POST",
                f"{s.ai_service_url.rstrip('/')}/voice-intent",
                json={"text": text},
                headers={"Accept-Encoding": "identity"},
            ) as resp:
                resp.raise_for_status()
                if resp.headers.get("content-encoding", "identity").lower() != "identity":
                    return None
                raw = bytearray()
                async for chunk in resp.aiter_raw(chunk_size=65536):
                    if len(raw) + len(chunk) > 65536:
                        return None
                    raw.extend(chunk)
                hint = raw.decode("utf-8")
    except Exception:  # noqa: BLE001 -- only optional network/content failures
        return None
    return await validate_voice_hint_isolated(text, vocab, hint, family_id=family_id, now=now)


def _is_food_known(item: VoiceFoodItem, weak: bool) -> bool:
    if item.nutrients is None:
        return False
    return not weak or (item.confidence or 0) >= 0.9


async def _food_items(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID, text: str
) -> list[VoiceFoodItem]:
    """Split a spoken description and match each piece against the family's presets and the
    Tier-0 catalogue — the same resolver the typed estimate uses. No AI, no decryption."""
    fragments = split_food_description(text)
    if not fragments:
        return []
    items = await resolve_fragments(session, family_id, member_id, fragments)
    return [
        VoiceFoodItem(
            name=(i.name or i.raw_text or "food")[:160],
            raw_text=(i.raw_text or "")[:300],
            quantity=i.quantity if i.quantity and i.quantity > 0 else 1.0,
            serving_unit=(i.serving_unit or None) and i.serving_unit[:40],
            nutrients=dict(i.nutrients) if i.nutrients is not None else None,
            confidence=i.confidence,
            matched_catalog_id=i.matched_catalog_id,
        )
        for i in items
    ]


def _loggable(actions: list[ParsedIntent]) -> list[ParsedIntent]:
    return [a for a in actions if a.kind != "unknown"]


def _refused(actions: list[ParsedIntent]) -> bool:
    return any(a.kind == "unknown" and a.reason for a in actions)


def _to_action(
    p: ParsedIntent,
    *,
    member: FamilyMember,
    names: dict[uuid.UUID, str],
    by_id: dict[uuid.UUID, SupplementVocab],
) -> VoiceAction:
    member_id = p.member_id or member.id
    candidates: list[VoiceIntentCandidate] = []
    dose = None
    if p.kind == "supplement":
        q = p.intake_quantity or IntakeQuantity(
            p.intake_fraction, p.intake_amount, p.intake_unit, p.spoken_count
        )
        candidates = [
            VoiceIntentCandidate(
                supplement_id=c.id,
                name=c.name,
                intake_dose=intake_dose_text(q, by_id[c.id].dose, by_id[c.id].dose_unit),
            )
            for c in p.candidates
        ]
        # The proposed item's own dose — the one the card preselects — never "whichever
        # candidate happens to be listed first".
        matched = by_id.get(p.supplement_id) if p.supplement_id is not None else None
        if matched is not None or not candidates:
            dose = intake_dose_text(
                q, matched.dose if matched else None, matched.dose_unit if matched else None
            )
        else:
            dose = candidates[0].intake_dose
    return VoiceAction(
        kind=p.kind,
        confidence=p.confidence,
        summary=p.summary,
        reason=p.reason,
        member_id=member_id,
        member_name=names.get(member_id, member.display_name),
        occurred_at=p.occurred_at,
        supplement_id=p.supplement_id,
        supplement_name=p.supplement_name,
        candidates=candidates,
        intake_dose=dose,
        spoken_count=p.spoken_count if p.kind == "supplement" else None,
        metric_type=MetricType(p.metric_type) if p.metric_type else None,
        custom_metric=p.custom_metric,
        value=p.value,
        value2=p.value2,
        unit=p.unit,
        duration_min=p.duration_min,
        night_of=p.night_of,
        dose_kind=p.dose_kind,
        dose_name=p.dose_name,
        dose_amount=p.dose_amount,
        dose_unit=p.dose_unit,
        mood=p.mood,
        journal_tags=p.journal_tags,
        journal_text=p.journal_text,
        symptom_kind=p.symptom_kind,
        severity=p.severity,
        ongoing=p.ongoing,
        meal=p.meal,
        activity_type=p.activity_type,
        distance_m=p.distance_m,
    )


def _unavailable(summary: str) -> ParsedIntent:
    return ParsedIntent(kind="unknown", reason="unavailable", summary=summary)


@router.post(
    "/families/{family_id}/voice-intent",
    response_model=VoiceIntentOut,
    responses={
        400: {"model": ParserErrorOut, "description": "Invalid voice processing input."},
        413: {"model": ParserErrorOut, "description": "Voice processing input exceeds its budget."},
        422: {"description": "Request validation failed."},
        503: {"model": ParserErrorOut, "description": "Retryable voice processing refusal."},
    },
)
async def parse_voice_intent(
    family_id: uuid.UUID,
    req: VoiceIntentRequest,
    _flag: CurrentUser = Depends(require_flag("voice", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> VoiceIntentOut:
    """Parse an utterance into proposed actions (no write). member-role: voice is a
    data-entry surface, so a read-only viewer is 403'd here like any write."""
    await ai_rate_limit(redis, current.user.id)
    await require_locked_family_access(family_id, current, session)
    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "voice", PolicyAction("execute", "voice")
    )
    await require_family_member(family_id, current, session)
    hypotheses = (req.text, *tuple(a for a in req.alternatives if a.strip())[:4])
    invalid_input = False
    try:
        for hypothesis in hypotheses:
            validate_hypothesis(hypothesis)
    except VoiceAdmissionError:
        invalid_input = True
    # Admit raw numeric tokens before the presentation cap can turn one into a reading.
    hypotheses = tuple(hypothesis[:500] for hypothesis in hypotheses)
    default = await _resolve_member(session, family_id, req.member_id, current.user.id)
    rows = await _family_members(session, family_id)
    names = {m.id: m.display_name for m in rows}
    members = [
        MemberVocab(id=m.id, name=m.display_name, relation=m.relationship_label, is_self=m.is_self)
        for m in rows
    ]
    now = _now().astimezone(_zone(req.tz, current.user.timezone))
    await session.commit()

    # The utterance may name someone else ("Emma's temperature…"); their regimen is the
    # vocabulary, not the default person's.
    named = (
        None
        if invalid_input
        else await resolve_voice_member_isolated(req.text, members, family_id=family_id)
    )
    await require_locked_family_access(family_id, current, session)
    await require_family_member(family_id, current, session)
    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "voice", PolicyAction("execute", "voice")
    )
    member = next((m for m in rows if m.id == named), default)
    member = await get_member(session, family_id, member.id, detail="person not found")
    vocab = [] if invalid_input else await _supplement_vocab(session, family_id, member.id, current)
    sources = tuple(SourceRef("supplements", item.id, member.id) for item in vocab)
    await _require_voice_sources(session, family_id, sources)
    customs = (
        []
        if invalid_input
        else await custom_metric_names(session, family_id, member.id, current.principal)
    )
    await session.commit()
    if invalid_input:
        transcript, actions = "", [_unavailable("Voice entry isn't available for this input.")]
    else:
        transcript, actions = await parse_voice_isolated(
            hypotheses,
            family_id=family_id,
            supplements=vocab,
            members=members,
            custom_metrics=customs,
            now=now,
            unit_system=current.user.unit_system or "metric",
            temperature_unit=current.user.temperature_unit or "C",
        )

    tier = "grammar"
    # A DELIBERATE refusal (negated, a question, "which one?") must never reach the LLM tier,
    # which could otherwise turn "I didn't take my metformin" back into a dose.
    weak = not _loggable(actions) or max(a.confidence for a in _loggable(actions)) < 0.6
    if weak and not _refused(actions):
        # Destination classification can resolve DNS; both it and the model run unlocked.
        await session.commit()
        llm_enabled = await asyncio.to_thread(_llm_egress_ok)
        await require_locked_family_access(family_id, current, session)
        await _require_voice_sources(session, family_id, sources)
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "voice",
            PolicyAction("execute", "voice"),
        )
        # The vocabulary was collected under these kind gates; a revoked kind cannot
        # send its already-read names to a later model effect.
        fresh_flags = await resolve_target_flags(
            session, user_id=current.user.id, family_id=family_id
        )
        if not (fresh_flags["supplements"] and fresh_flags["medications"]):
            vocab = []
        await session.commit()
        llm = None
        if llm_enabled:
            llm = await _llm_parse(transcript, vocab, family_id=family_id, now=now)
        if llm is not None and llm.confidence > max((a.confidence for a in actions), default=0):
            actions, tier = [llm], "llm"

    await require_locked_family_access(family_id, current, session)
    await require_family_member(family_id, current, session)
    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "voice", PolicyAction("execute", "voice")
    )
    member = await get_member(session, family_id, member.id, detail="person not found")
    await _require_voice_sources(session, family_id, sources)
    for target_id in {a.member_id for a in actions if a.member_id is not None}:
        await get_member(session, family_id, target_id, detail="person not found")

    # Per-kind gates: a switched-off feature is unreachable by voice too, and a journal can
    # only be written where the journal rules allow it.
    flags = await resolve_target_flags(session, user_id=current.user.id, family_id=family_id)
    gated: list[ParsedIntent] = []
    for a in actions:
        keys = _KIND_FLAGS.get(a.kind, ())
        if any(not flags.get(k, False) for k in keys):
            gated.append(_unavailable(f"{_KIND_NAMES[a.kind]} logging is turned off."))
            continue
        if a.kind == "journal":
            target = a.member_id or member.id
            try:
                await require_journal_access(
                    session, family_id, target, current.user.id, write=True
                )
            except HTTPException:
                gated.append(
                    _unavailable(f"You can't write in {names.get(target, 'their')}'s journal.")
                )
                continue
        gated.append(a)
    actions = gated

    by_id = {v.id: v for v in vocab}
    out_actions: list[VoiceAction] = []
    for a in actions:
        try:
            action = _to_action(a, member=member, names=names, by_id=by_id)
        except VoiceAdmissionError:
            # Rendering also combines admitted quantities with the stored dose.
            # An unrepresentable product must not escape as a server error.
            from parser_runner.contract import ParserCode, ParserFailure

            raise ParserFailure(ParserCode.parser_unavailable) from None
        if a.kind == "food" and a.food_text:
            items = await _food_items(session, family_id, action.member_id, a.food_text)
            if a.food_weak and not (items and all(_is_food_known(i, True) for i in items)):
                continue  # "had a bad day" — nothing the catalogue knows; not a meal
            action.food_items = items
            if items and all(i.nutrients is None for i in items):
                action.confidence = min(action.confidence, 0.4)
        out_actions.append(action)
    if len(out_actions) > 1:
        out_actions = [a for a in out_actions if a.kind != "unknown"] or out_actions[:1]
    if not out_actions:
        out_actions = [
            VoiceAction(
                kind="unknown",
                confidence=0.0,
                summary="",
                member_id=member.id,
                member_name=member.display_name,
            )
        ]
    first = out_actions[0]
    return VoiceIntentOut(
        **first.model_dump(), transcript=transcript, tier=tier, actions=out_actions
    )


# --- apply ----------------------------------------------------------------------------------


def _occurred(req: VoiceApplyRequest, now: datetime.datetime) -> datetime.datetime:
    """The confirmed time, bounded: never the future (a little clock skew allowed), never
    older than a month."""
    at = req.occurred_at
    if at is None:
        return now
    if at.tzinfo is None:
        at = at.replace(tzinfo=datetime.UTC)
    if at > now + datetime.timedelta(minutes=5):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "that time is in the future")
    if at < now - _MAX_BACKDATE:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "that time is too far back")
    return min(at, now)


async def _apply_one(
    session: AsyncSession,
    family_id: uuid.UUID,
    req: VoiceApplyRequest,
    current: CurrentUser,
    now: datetime.datetime,
    journal_days: dict[tuple[uuid.UUID, datetime.date], datetime.datetime | None],
) -> VoiceApplyOut:
    """Write ONE confirmed action (no commit, no publish — the caller owns the transaction).
    Everything is re-validated here: the client can't smuggle a foreign member/supplement or
    an unbounded value past this. The caller holds the family crypto lock. ``journal_days`` keeps
    each journal day's revision from before this request, for a second note on the same day."""
    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "voice", PolicyAction("execute", "voice")
    )
    for feature in _KIND_FLAGS.get(req.kind, ()):
        await require_target_policy(
            session, PolicyActor(current.user.id), family_id, feature, PolicyAction("write")
        )
    member = await _resolve_member(session, family_id, req.member_id, current.user.id)
    at = _occurred(req, now)
    today = now.date()
    # The person's calendar day for day-keyed entries (food, journal, workout).
    local_day = at.astimezone(_zone(req.tz, current.user.timezone)).date()

    if req.kind == "supplement":
        created = False
        if req.supplement_id is not None:
            await _require_voice_sources(
                session, family_id, (SourceRef("supplements", req.supplement_id, member.id),)
            )
            supp = await session.get(Supplement, req.supplement_id)
            if supp is None or supp.family_id != family_id or supp.member_id != member.id:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "supplement not found")
        elif req.supplement_name and req.supplement_name.strip():
            # Not in the regimen yet: reuse an existing same-named item, else create one, then
            # log the first intake. Creating on confirm is what lets you voice-log a supplement
            # you never manually added.
            supp, created = await _resolve_or_create_supplement(
                session, family_id, member, req.supplement_name.strip(), current, now, local_day
            )
        else:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "no supplement chosen")
        if supp.kind == "medication":
            await require_target_policy(
                session,
                PolicyActor(current.user.id),
                family_id,
                "medications",
                PolicyAction("write"),
            )
        # No `taken_on`: dated on its schedule's own day at the spoken time; a
        # zoneless schedule on the speaker's local day, the day the clients count it on.
        taken_on = req.taken_on or schedule_today(
            effective_schedule(supp, today=today), at, local_day
        )
        intake = await log_intake(
            session,
            supp=supp,
            taken_on=taken_on,
            source="voice",
            dose=req.intake_dose,
            principal=current.principal,
            taken_at=at if req.occurred_at is not None else None,
        )
        return VoiceApplyOut(
            kind="supplement",
            summary="Added and logged" if created else "Logged",
            resource="supplements",
            created_id=intake.id,
            created_ids=[intake.id],
        )

    if req.kind in ("measurement", "water"):
        if req.metric_type is None or req.value is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "missing metric or value")
        m = await create_measurement(
            session,
            family_id=family_id,
            member_id=member.id,
            metric_type=req.metric_type,
            unit=req.unit,
            measured_at=at,
            reading=MeasurementValue(value=req.value, value2=req.value2, notes=req.notes),
            principal=current.principal,
            source=ObservationSource.voice,
            custom_metric=req.custom_metric,
        )
        return VoiceApplyOut(
            kind=req.kind,
            summary="Logged",
            resource="measurements",
            created_id=m.id,
            created_ids=[m.id],
        )

    if req.kind == "sleep":
        if req.duration_min is None or req.duration_min <= 0:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "missing sleep duration")
        # "slept last night" — attribute to the previous night by default.
        night = req.night_of or (today - datetime.timedelta(days=1))
        # One day of slack: a user in UTC+13 can be a calendar day ahead of the server.
        if (
            night > today + datetime.timedelta(days=FUTURE_NIGHT_SLACK_DAYS)
            or night < today - _MAX_BACKDATE
        ):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "that night is out of range")
        entry = await create_sleep_entry(
            session,
            family_id=family_id,
            member_id=member.id,
            night_of=night,
            payload={"duration_min": req.duration_min},
            principal=current.principal,
            source=ObservationSource.voice,
        )
        return VoiceApplyOut(
            kind="sleep", summary="Logged", resource="sleep", created_id=entry.id,
            created_ids=[entry.id],
        )  # fmt: skip

    if req.kind == "dose":
        if not req.dose_name:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "missing dose name")
        dose = await create_dose(
            session,
            family_id=family_id,
            member_id=member.id,
            name=req.dose_name,
            principal=current.principal,
            amount=req.dose_amount,
            unit=req.dose_unit,
            kind=req.dose_kind or "other",
            notes=req.notes,
            taken_at=at,
            source=ObservationSource.voice,
        )
        return VoiceApplyOut(
            kind="dose", summary="Logged", resource="doses", created_id=dose.id,
            created_ids=[dose.id],
        )  # fmt: skip

    if req.kind == "journal":
        # A journal is only ever written where the journal rules allow it — self, or a
        # never-claimed person's caregiver; a sealed or someone else's journal is refused.
        await require_journal_access(session, family_id, member.id, current.user.id, write=True)
        spoken = (req.journal_text or "").strip()
        enc_text = (req.encrypted_text or "").strip() or None
        if req.mood is None and not spoken and enc_text is None and not req.journal_tags:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "entry is empty")
        is_claimed = (member.journal_author_user_id or member.user_id) is not None
        if enc_text is not None:
            # Same rules as PUT /journal-entries: only a claimed journal is sealed, and the
            # blob must be a well-formed 0x04 ciphertext.
            if not is_claimed:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "unclaimed journals must remain shared with family caregivers until claimed",
                )
            try:
                validate_journal_ciphertext(enc_text)
            except ValueError as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        day = local_day
        existing = await list_journal_entries(
            session, family_id, member.id, current.principal, start=day, end=day, limit=1
        )
        payload = dict(existing[0][1]) if existing else {}
        revision = await journal_day_revision(session, family_id, member.id, day)
        before = journal_days.setdefault((member.id, day), revision)
        if enc_text is not None and not same_revision(before, req.journal_expected_updated_at):
            raise journal_conflict()
        sealed_now = payload.get("encrypted_text")
        # Spoken prose cannot be appended to sealed prose (the server cannot read it), and a
        # claimed journal takes sealed prose only.
        if spoken and (sealed_now or is_claimed):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "journal entries must be client-encrypted (0x04) in client-key mode",
            )
        # MERGE into the day's entry — the upsert replaces, and a spoken "mood 4" must not
        # wipe what was written in the diary this morning.
        text_now = (payload.get("text") or "").strip()
        tags = list(dict.fromkeys([*(payload.get("tags") or []), *req.journal_tags]))
        merged = {
            "text": f"{text_now}\n\n{spoken}".strip() if spoken else text_now,
            "mood": req.mood if req.mood is not None else payload.get("mood"),
            "tags": [t.strip()[:40] for t in tags if t.strip()][:10],
            "record_ids": payload.get("record_ids") or [],
        }
        if enc_text is not None:
            merged["text"] = ""  # never keep plaintext prose beside client-only ciphertext
            merged["encrypted_text"] = enc_text
            merged["author_user_id"] = str(current.user.id)
        elif sealed_now:
            # A mood- or tag-only voice entry keeps the day's sealed prose and its author.
            merged["encrypted_text"] = sealed_now
            if payload.get("author_user_id"):
                merged["author_user_id"] = payload["author_user_id"]
        try:
            await upsert_journal_entry(
                session,
                family_id=family_id,
                member_id=member.id,
                entry_date=day,
                payload=merged,
                principal=current.principal,
                expected_updated_at=revision,
            )
        except JournalEntryUnreadableError:
            # The day was read without its content, so this note would have replaced it unseen.
            raise journal_unreadable() from None
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.journal_update,
            family_id=family_id,
            resource=str(member.id),
            reason=str(day),
        )
        return VoiceApplyOut(kind="journal", summary="Added to your journal", resource="journal")

    if req.kind == "symptom":
        kind = (req.symptom_kind or "").strip()
        if not kind:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "missing symptom")
        ongoing = req.ongoing if req.ongoing is not None else True
        episode = await create_episode(
            session,
            family_id=family_id,
            member_id=member.id,
            started_at=at,
            ended_at=None if ongoing else at,
            kind=kind,
            severity=req.severity,
            notes=req.notes,
            principal=current.principal,
        )
        return VoiceApplyOut(
            kind="symptom", summary="Logged", resource="episodes", created_id=episode.id,
            created_ids=[episode.id],
        )  # fmt: skip

    if req.kind == "food":
        if not req.food_items:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "no food to log")
        drafts = []
        for item in req.food_items:
            try:
                nutrients = Nutrients(**item.nutrients).model_dump()
                validate_provenance(FoodEntrySource.text_estimate, item.confidence)
            except (ValueError, TypeError) as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
            drafts.append(
                {
                    "name": item.name,
                    "brand": None,
                    "quantity": item.quantity,
                    "serving_unit": item.serving_unit,
                    "nutrients": nutrients,
                    "source": FoodEntrySource.text_estimate,
                    "confidence": item.confidence,
                }
            )
        try:
            meal = Meal(req.meal or "snack")
        except ValueError:
            meal = Meal.snack
        try:
            rows = await create_food_entries_bulk(
                session,
                family_id=family_id,
                member_id=member.id,
                logged_on=local_day,
                meal=meal,
                drafts=drafts,
                principal=current.principal,
            )
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
        return VoiceApplyOut(
            kind="food",
            summary="Logged",
            resource="nutrition",
            created_id=rows[0].id if rows else None,
            created_ids=[r.id for r in rows],
        )

    if req.kind == "exercise":
        if req.duration_min is None and req.distance_m is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "missing duration or distance"
            )
        activity = (req.activity_type or "other").strip() or "other"
        exercises = []
        if req.distance_m is not None:
            # There is no session-level distance: it lives on a distance/duration set, which is
            # what every client's cardio views already read.
            exercises = [
                WorkoutExerciseIn(
                    name=activity.replace("_", " ").capitalize(),
                    measurement_type="distance_duration",
                    sets=[
                        WorkoutSetIn(
                            distance_m=req.distance_m,
                            duration_seconds=req.duration_min * 60 if req.duration_min else None,
                        )
                    ],
                )
            ]
        create = WorkoutSessionCreate(
            member_id=member.id,
            performed_on=local_day,
            activity_type=activity,
            started_at=at if req.occurred_at is not None else None,
            duration_min=req.duration_min,
            source="voice",
            exercises=exercises,
        )
        out = await create_workout_session(
            session, family_id=family_id, data=create.model_dump(), principal=current.principal
        )
        wid = uuid.UUID(str(out["id"]))
        return VoiceApplyOut(
            kind="exercise", summary="Logged", resource="workouts", created_id=wid,
            created_ids=[wid],
        )  # fmt: skip

    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "nothing to log")


@router.post(
    "/families/{family_id}/voice-intent/apply",
    dependencies=[Depends(_reject_measurement_canonical_fields)],
    response_description="Original create result or previously committed acknowledgement",
    response_model=VoiceApplyOut,
    responses={
        409: {
            "model": RegimenConflictResponse,
            "description": "Regimen requires duplicate review",
        },
        422: {
            "model": MeasurementRefusalResponse | MeasurementSchemaValidationResponse,
            "description": "Measurement entry refused or invalid fields",
        },
    },
)
async def apply_voice_intent(
    family_id: uuid.UUID,
    req: VoiceApplyRequest,
    request: Request,
    _flag: CurrentUser = Depends(require_flag("voice", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> VoiceApplyOut:
    """Write ONE confirmed action via the SAME service functions the UI uses."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "voice", PolicyAction("execute", "voice")
    )
    await require_family_member(family_id, current, session)
    member = await _resolve_member(session, family_id, req.member_id, current.user.id)
    if req.supplement_id is not None:
        await _require_voice_sources(
            session, family_id, (SourceRef("supplements", req.supplement_id, member.id),)
        )
    reservation = await reserve(
        session,
        request,
        current.user.id,
        form_endpoint("voice_apply", family_id),
        status_code=status.HTTP_200_OK,
    )
    if isinstance(reservation, Replayed):
        return VoiceApplyOut(
            kind=req.kind,
            summary="Logged",
            resource=_APPLY_RESOURCE.get(req.kind, req.kind),
            created_id=reservation.resource_id,
            created_ids=[reservation.resource_id] if req.kind != "journal" else [],
        )
    out = await _apply_one(session, family_id, req, current, _now(), {})
    if reservation is not None:
        reservation.resource_id = out.created_id or uuid.uuid4()
    await session.commit()
    await publish_change(redis, family_id, out.resource)
    await publish_respelled_reminders(session, redis, family_id)
    return out


@router.post(
    "/families/{family_id}/voice-intent/apply-batch",
    dependencies=[Depends(_reject_measurement_canonical_fields)],
    response_description="Original create result or previously committed acknowledgement",
    response_model=VoiceApplyBatchOut,
    responses={
        409: {
            "model": RegimenConflictResponse,
            "description": "Regimen requires duplicate review",
        },
        422: {
            "model": MeasurementRefusalResponse | MeasurementSchemaValidationResponse,
            "description": "Measurement entry refused or invalid fields",
        },
    },
)
async def apply_voice_batch(
    family_id: uuid.UUID,
    req: VoiceApplyBatch,
    request: Request,
    _flag: CurrentUser = Depends(require_flag("voice", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> VoiceApplyBatchOut:
    """Write every confirmed action in ONE transaction — all saved or none, so a failure
    half-way can't leave "vitamin D logged, magnesium not" with the card saying otherwise.
    ``Idempotency-Key`` makes a retried tap (flaky network, double press) a no-op."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "voice", PolicyAction("execute", "voice")
    )
    await require_family_member(family_id, current, session)
    for action in req.actions:
        member = await _resolve_member(session, family_id, action.member_id, current.user.id)
        if action.supplement_id is not None:
            await _require_voice_sources(
                session, family_id, (SourceRef("supplements", action.supplement_id, member.id),)
            )
    reservation = await reserve(
        session,
        request,
        current.user.id,
        form_endpoint("voice_apply_batch", family_id),
        status_code=status.HTTP_200_OK,
    )
    if isinstance(reservation, Replayed):
        return VoiceApplyBatchOut(results=[], idempotent_replay=True)
    now = _now()
    journal_days: dict[tuple[uuid.UUID, datetime.date], datetime.datetime | None] = {}
    results = [
        await _apply_one(session, family_id, a, current, now, journal_days) for a in req.actions
    ]
    if reservation is not None:
        reservation.resource_id = (
            next((r.created_id for r in results if r.created_id), None) or uuid.uuid4()
        )
    await session.commit()
    for resource in dict.fromkeys(r.resource for r in results):
        await publish_change(redis, family_id, resource)
    await publish_respelled_reminders(session, redis, family_id)
    return VoiceApplyBatchOut(results=results)


@router.get("/voice/status", response_model=bool)
async def voice_status(current: CurrentUser = Depends(require_flag("voice"))) -> bool:
    """Advisory availability for the web's server tier; sends no audio or regimen hints."""
    settings = get_settings()
    if not settings.ai_service_url:
        return False
    # The same pinned, egress-checked client as the transcription itself: none when the
    # sidecar is outside the deployment with external AI off, or resolves somewhere refused.
    client = await ai_service_client(5)
    if client is None:
        return False
    try:
        async with client:
            resp = await client.get(f"{settings.ai_service_url.rstrip('/')}/health")
            resp.raise_for_status()
            # An older sidecar has no `transcription` field but transcribes: only False hides it.
            return resp.json().get("transcription", True) is not False
    except Exception:  # noqa: BLE001 — typing stays available when this tier is down
        return False


@router.post(
    "/voice/transcribe",
    response_model=VoiceTranscribeOut,
    responses={
        404: {"description": "Feature not available for the selected family"},
        422: {"description": "Invalid transcription request"},
    },
)
async def transcribe(
    file: UploadFile = FileParam(...),
    hints: str = Form(default="", max_length=600),
    family_id: uuid.UUID | None = None,
    current: CurrentUser = Depends(get_current_user),
    redis=Depends(get_redis),
    session: AsyncSession = Depends(get_session),
) -> VoiceTranscribeOut:
    """Transcribe a short audio clip via the configured Whisper service (web client;
    Android and iOS transcribe on-device). External audio requires operator opt-in.
    Regimen hints are rebuilt from non-private items, accepting only exact requested
    names in the caller's families. External or unresolved services receive no hints.
    503 when no AI service is configured or it can't transcribe."""
    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "voice", PolicyAction("execute", "voice")
    )
    # Target policy rejects an omitted family before any audio or source work.
    family_id = cast(uuid.UUID, family_id)
    await ai_rate_limit(redis, current.user.id)
    settings = get_settings()
    if not settings.ai_service_url:
        logger.warning("voice transcription unavailable: reason=not_configured")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "voice transcription is not configured"
        )
    # PHI-egress guard (same rule as the LLM tier + embeddings): raw audio is the rawest
    # PHI — never forward it to an EXTERNAL AI host unless the operator explicitly enabled
    # external AI. An in-deployment sidecar (the default) is always allowed.
    external = await asyncio.to_thread(_is_external_host, settings.ai_service_url)
    if external and not settings.ai_external_enabled:
        logger.warning("voice transcription unavailable: reason=external_or_unresolved")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "voice transcription is disabled for an external AI service",
        )
    data = await file.read(_AUDIO_MAX_BYTES + 1)
    if len(data) > _AUDIO_MAX_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "audio too large")
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "empty audio")
    prompt = ""
    names: list[str] = []
    sources: tuple[SourceRef, ...] = ()
    if hints.strip() and not external:
        requested = {" ".join(name.split()).casefold() for name in hints.split(",")}
        await acquire_family_crypto_locks(session, [family_id])
        await refresh_current_user(session, current)
        await require_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "voice",
            PolicyAction("execute", "voice"),
        )
        flags = await resolve_target_flags(session, user_id=current.user.id, family_id=family_id)
        if flags["supplements"] and flags["medications"]:
            items = await list_supplements(
                session,
                family_id,
                None,
                False,
                current.principal,
                datetime.datetime.now(datetime.UTC).date(),
                exclude_private=True,
                include_supply=False,
            )
            for item in items:
                name = " ".join(item.name.split())
                if name.casefold() in requested and name.casefold() not in {
                    n.casefold() for n in names
                }:
                    if len(", ".join([*names, name])) <= 600:
                        names.append(name)
                        sources += (SourceRef("supplements", item.id, item.member_id),)
        await _require_voice_sources(session, family_id, sources)
        prompt = ", ".join(names)
        # Persist read audits and release the DB connection before the network request.
        await session.commit()
    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "voice", PolicyAction("execute", "voice")
    )
    if prompt:
        flags = await resolve_target_flags(session, user_id=current.user.id, family_id=family_id)
        if not (flags["supplements"] and flags["medications"]):
            names, sources = [], ()
        else:
            # Hints are optional. A revoked hint cannot prevent source-free audio
            # transcription, and its previously decrypted name must not be sent.
            allowed = [
                (name, source)
                for name, source in zip(names, sources, strict=True)
                if await processing_sources_eligible(
                    session,
                    family_id=family_id,
                    sources=(source,),
                    member_ids=frozenset({source.member_id}) if source.member_id else frozenset(),
                )
            ]
            names = [name for name, _ in allowed]
            sources = tuple(source for _, source in allowed)
        prompt = ", ".join(names)
    await session.commit()  # release the metadata-only admission read before transport
    # Only the address the egress check resolved: a DNS answer that changes after the check
    # must not carry the audio elsewhere.
    client = await ai_service_client(settings.ai_transcribe_timeout)
    if client is None:
        logger.warning("voice transcription unavailable: reason=external_or_unresolved")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "voice transcription is unavailable"
        )
    try:
        async with client:
            resp = await client.post(
                f"{settings.ai_service_url.rstrip('/')}/transcribe",
                files={
                    "file": (file.filename or "audio.webm", data, file.content_type or "audio/webm")
                },
                data={"prompt": prompt} if prompt else None,
            )
            resp.raise_for_status()
            text = resp.json().get("text", "")
    except Exception as exc:  # noqa: BLE001 — surface a clean 503, don't 500
        logger.warning(
            "voice transcription unavailable: reason=%s upstream_status=%s",
            type(exc).__name__,
            exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None,
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "voice transcription is unavailable"
        ) from exc
    await require_target_policy(
        session, PolicyActor(current.user.id), family_id, "voice", PolicyAction("execute", "voice")
    )
    await _require_voice_sources(session, family_id, sources)
    return VoiceTranscribeOut(text=(text or "").strip())
