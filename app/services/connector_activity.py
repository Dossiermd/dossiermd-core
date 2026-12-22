"""Provider-neutral cloud activity writes through the canonical encrypted services."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.exercise import WorkoutSession
from app.models.integration import ConnectorDeletion
from app.models.measurement import ObservationSource
from app.models.sleep import SleepEntry
from app.schemas import SleepEntryCreate, SleepStageIn
from app.security.boundary import family_cipher_scope, validate_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.exercise import (
    _PATIENT_SESSION_KEYS,
    create_workout_session,
    pulled_replay_state,
    replace_workout_session,
)
from app.services.route_import import MAX_ROUTE_POINTS
from app.services.sleep import (
    create_sleep_entry,
    decrypt_sleep,
    find_night,
    update_sleep_entry,
)


@dataclass
class SleepSegment:
    stage: str
    start: datetime
    end: datetime


@dataclass
class PulledNight:
    start: datetime
    end: datetime
    tz_offset_min: int
    duration_min: int
    stages: list[SleepSegment]


@dataclass
class PulledWorkout:
    external_id: str
    activity_type: str
    title: str | None
    start: datetime
    end: datetime
    tz_offset_min: int
    moving_seconds: int | None
    elapsed_seconds: int | None
    distance_m: float | None
    avg_hr: int | None
    max_hr: int | None
    elevation_gain_m: float | None
    calories: float | None
    route_points: list[dict[str, Any]] | None
    route_truncated: bool = False


def night_of(night: PulledNight) -> date:
    # Wake offset may differ from bedtime (travel or DST). Keep the wake clock's date.
    if night.end.tzinfo is not None:
        return night.end.date()
    return night.end.replace(tzinfo=timezone(timedelta(minutes=night.tz_offset_min))).date()


def performed_on(w: PulledWorkout) -> date:
    zone = timezone(timedelta(minutes=w.tz_offset_min))
    return (w.start.astimezone(zone) if w.start.tzinfo else w.start.replace(tzinfo=zone)).date()


def _provider_label(provider: str) -> str:
    from app.services.oauth_health import PROVIDER_LABELS

    return PROVIDER_LABELS[provider]


# The route is enrichment, not the vendor's record: a provider may list an activity with its
# route on one sync and without it (deferred by a request budget) on the next. Hashing it
# would turn every deferred listing into an "updated" (and route_truncated describes it).
_ROUTE_FIELDS = frozenset({"route_points", "route_truncated"})


def _fingerprint(provider: str, item: PulledNight | PulledWorkout) -> str:
    """SHA-256 of the vendor record as mapped, without its route. Stored INSIDE the Tier-1
    payload — never Tier-0, where a digest of a few guessable numbers would be
    brute-forceable from the Tier-0 neighbours — so an identical replay costs one boundary
    read and writes nothing."""
    record: dict[str, Any]
    if isinstance(item, PulledWorkout):
        # Field by field, so a 100k-point route is never deep-copied just to be dropped.
        record = {
            f.name: getattr(item, f.name)
            for f in dataclasses.fields(item)
            if f.name not in _ROUTE_FIELDS
        }
    else:
        record = dataclasses.asdict(item)
    raw = json.dumps([provider, record], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


async def upsert_pulled_night(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    provider: str,
    night: PulledNight,
    principal: Principal,
    cipher: FamilyCipher | None = None,
) -> Literal["created", "updated", "unchanged", "skipped"]:
    """``cipher``: the sync's one open boundary; without it, this call opens its own."""
    if cipher is not None:
        validate_family_cipher(session, family_id, cipher)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    label = _provider_label(provider)
    day = night_of(night)
    entry = await find_night(session, family_id, member_id, day)
    if entry is not None:
        await session.refresh(entry)
    # Cloud-owned only when this provider wrote it as a device night. A manual night, the
    # phone's health_app sync of the same ring, or any other source wins.
    if entry is not None and not (
        entry.source == ObservationSource.device
        and entry.source_app == label
        and entry.synced_night_of is None  # another night, which the person moved here
    ):
        return "skipped"
    fingerprint = _fingerprint(provider, night)
    if entry is not None:
        async with family_cipher_scope(
            session, family_id, principal, reason="compare pulled night", cipher=cipher
        ) as boundary:
            if decrypt_sleep(boundary, entry).get("vendor_sha256") == fingerprint:
                return "unchanged"
    # Raises ValidationError / ValueError for a night the canonical rules reject; the caller
    # counts it skipped.
    req = SleepEntryCreate(
        member_id=member_id,
        night_of=day,
        source=ObservationSource.device,
        source_app=label,
        sleep_start=night.start,
        sleep_end=night.end,
        duration_min=night.duration_min,
        tz_offset_min=night.tz_offset_min,
        stages=[SleepStageIn(stage=s.stage, start=s.start, end=s.end) for s in night.stages],
    )
    payload = {
        "sleep_start": req.sleep_start,
        "sleep_end": req.sleep_end,
        "duration_min": req.duration_min,
        "duration_basis": "device",
        "tz_offset_min": req.tz_offset_min,
        "stages": [s.model_dump(mode="json") for s in req.stages or []],
        "vendor_sha256": fingerprint,
    }
    if entry is None:
        await create_sleep_entry(
            session,
            family_id=family_id,
            member_id=member_id,
            night_of=day,
            payload=payload,
            principal=principal,
            source=ObservationSource.device,
            source_app=label,
            cipher=cipher,
            origin="sensor",
        )
        return "created"
    # Machine-owned fields only: the patient's journal, quality, latency, awakenings and
    # nocturia survive the merge. A patient latency longer than the corrected night raises
    # ValueError here (app/services/sleep.py's canonical rule).
    await update_sleep_entry(
        session, entry=entry, patch=payload, principal=principal, cipher=cipher, origin="sensor"
    )
    return "updated"


def _pulled_duration_min(provider: str, workout: PulledWorkout) -> float | None:
    """The session's logged duration. Strava reports a moving time (what its own app shows),
    so that is the duration; elapsed time stays in elapsed_seconds and the start/end span.
    Every other provider reports elapsed time only. A missing Strava moving time stays None
    so a route-derived moving time is never mistaken for the vendor's."""
    seconds = workout.moving_seconds if provider == "strava" else workout.elapsed_seconds
    return seconds / 60 if seconds is not None else None


async def upsert_pulled_workout(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    provider: str,
    workout: PulledWorkout,
    principal: Principal,
    cipher: FamilyCipher | None = None,
) -> Literal["created", "updated", "unchanged"]:
    """``cipher``: the sync's one open boundary; without it, this call opens its own."""
    if cipher is not None:
        validate_family_cipher(session, family_id, cipher)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    existing = (
        await session.execute(
            select(WorkoutSession)
            .where(
                WorkoutSession.family_id == family_id,
                WorkoutSession.member_id == member_id,
                WorkoutSession.source == provider,
                WorkoutSession.external_id == workout.external_id,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    fingerprint = _fingerprint(provider, workout)
    patient: dict[str, Any] = {
        "notes": None,
        "class_name": None,
        "studio": None,
        "instructor": None,
        "exercises": [],
    }
    if existing is not None:
        stored, current = await pulled_replay_state(
            session, family_id, existing, principal, cipher=cipher
        )
        # The fingerprint leaves the route out, so a route arriving for a stored route-less
        # workout is a change of its own (contract: a newly attached route forces an update).
        first_route = bool(workout.route_points) and not existing.has_route
        if stored == fingerprint and not first_route:
            return "unchanged"
        # Route-only enrichment keeps patient edits; a changed vendor record replaces its
        # fields while still carrying patient-owned notes, class metadata and exercises.
        patient = (
            current
            if stored == fingerprint
            else {key: current[key] for key in (*_PATIENT_SESSION_KEYS, "exercises")}
        )
    points = workout.route_points or []
    data = {
        "member_id": member_id,
        "performed_on": performed_on(workout),
        "activity_type": workout.activity_type,
        "status": "completed",
        "started_at": workout.start,
        "ended_at": workout.end,
        "source": provider,
        "source_app": _provider_label(provider),
        "external_id": workout.external_id,
        "title": workout.title,
        "duration_min": _pulled_duration_min(provider, workout),
        "elapsed_seconds": workout.elapsed_seconds,
        "tz_offset_min": workout.tz_offset_min,
        "avg_hr": workout.avg_hr,
        "max_hr": workout.max_hr,
        "calories": workout.calories,
        "vendor_sha256": fingerprint,
        "route": points[:MAX_ROUTE_POINTS] or None,
        "_pulled_summary": {
            "total_distance_m": workout.distance_m,
            "elevation_gain_m": workout.elevation_gain_m,
            "moving_seconds": workout.moving_seconds,
            # A cut the mapper didn't report is still a cut.
            "route_truncated": workout.route_truncated or len(points) > MAX_ROUTE_POINTS,
        },
        **patient,
    }
    if existing is None:
        await create_workout_session(
            session, family_id=family_id, data=data, principal=principal, cipher=cipher
        )
        return "created"
    await replace_workout_session(
        session, family_id=family_id, ws=existing, data=data, principal=principal, cipher=cipher
    )
    return "updated"


_NIGHT_PREFIX = "night:"


def _night_key(day: date) -> str:
    return _NIGHT_PREFIX + day.isoformat()


def connector_identity(row: SleepEntry | WorkoutSession) -> dict[str, Any] | None:
    """The vendor item a cloud connector's row stands for. None for a manual, phone or
    imported row."""
    from app.services.oauth_health import PROVIDER_LABELS

    provider: str | None = None
    if isinstance(row, WorkoutSession):
        if row.source in PROVIDER_LABELS and row.external_id:
            provider, key = row.source, row.external_id
    elif row.source == ObservationSource.device:
        provider = next(
            (p for p, label in PROVIDER_LABELS.items() if label == row.source_app), None
        )
        key = _night_key(row.synced_night_of or row.night_of)
    if provider is None:
        return None
    return {
        "family_id": row.family_id,
        "member_id": row.member_id,
        "provider": provider,
        "item_key": key,
    }


async def remember_deleted(session: AsyncSession, identity: dict[str, Any] | None) -> None:
    """The person removed this item (``connector_identity``), so no later sync writes it again.
    Called under the family crypto lock a sync also writes under, once the row itself is gone,
    moved or relabelled: a vendor night still on that date (an import or a claim can bring in a
    record beside one) is not deleted, and corrections must keep reaching it."""
    if identity is None or await _is_live_night(session, identity):
        return
    if await session.scalar(select(ConnectorDeletion.id).filter_by(**identity)) is None:
        session.add(ConnectorDeletion(**identity))


async def _is_live_night(session: AsyncSession, identity: dict[str, Any]) -> bool:
    if not identity["item_key"].startswith(_NIGHT_PREFIX):
        return False
    row = select(SleepEntry.id).where(
        SleepEntry.family_id == identity["family_id"],
        SleepEntry.member_id == identity["member_id"],
        SleepEntry.night_of == date.fromisoformat(identity["item_key"][len(_NIGHT_PREFIX) :]),
        SleepEntry.source == ObservationSource.device,
        SleepEntry.source_app == _provider_label(identity["provider"]),
        SleepEntry.synced_night_of.is_(None),
    )
    return await session.scalar(row.limit(1)) is not None


async def deleted_night(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    source_app: str | None,
    day: date,
) -> bool:
    """Whether the person deleted this provider's synced night: the phone holds the same one."""
    from app.services.oauth_health import PROVIDER_LABELS

    provider = next((p for p, label in PROVIDER_LABELS.items() if label == source_app), None)
    return provider is not None and (
        await session.scalar(
            select(ConnectorDeletion.id).filter_by(
                family_id=family_id,
                member_id=member_id,
                provider=provider,
                item_key=_night_key(day),
            )
        )
        is not None
    )


async def settle_live_night(session: AsyncSession, entry: SleepEntry) -> None:
    """Called when a night is written by hand (Undo recreates one under its original source). On
    the vendor's date, syncs own it again; moved to another, the vendor's date stays empty."""
    identity = connector_identity(entry)
    if entry.synced_night_of is not None:
        await remember_deleted(session, identity)
    elif identity is not None:
        await session.execute(delete(ConnectorDeletion).filter_by(**identity))


async def drop_deleted(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    provider: str,
    nights: list[PulledNight],
    workouts: list[PulledWorkout],
) -> tuple[list[PulledNight], list[PulledWorkout]]:
    """Drop pulled items the person deleted (``remember_deleted``). One Tier-0 query."""
    if not nights and not workouts:
        return nights, workouts
    deleted = set(
        (
            await session.scalars(
                select(ConnectorDeletion.item_key).where(
                    ConnectorDeletion.family_id == family_id,
                    ConnectorDeletion.member_id == member_id,
                    ConnectorDeletion.provider == provider,
                )
            )
        ).all()
    )
    return (
        [n for n in nights if _night_key(night_of(n)) not in deleted],
        [w for w in workouts if w.external_id not in deleted],
    )


async def drop_stored_before(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    provider: str,
    since: datetime,
    nights: list[PulledNight],
    workouts: list[PulledWorkout],
) -> tuple[list[PulledNight], list[PulledWorkout]]:
    """Tier-0 pre-skip, before anything is decrypted: drop pulled items that are already
    stored AND older than the sync's un-widened ``since`` — a workout that started before
    it, or a night this provider owns dated before it. A provider that lists without a lower
    bound (Polar) or a widened window (Strava's pending routes) would otherwise re-compare
    every stored item, one decrypt each, on every sync. Items inside the overlap still go
    through, so late uploads and vendor corrections land; so does a stored workout without
    a route whose replay now carries one (phases 5-6 attach deferred routes that way)."""
    cutoff = since.date()
    old_days = {night_of(n) for n in nights if night_of(n) < cutoff}
    old_ids = {w.external_id for w in workouts if w.start < since}
    owned_days: set[date] = set()
    if old_days:
        owned_days = set(
            (
                await session.scalars(
                    select(SleepEntry.night_of).where(
                        SleepEntry.family_id == family_id,
                        SleepEntry.member_id == member_id,
                        SleepEntry.night_of.in_(old_days),
                        SleepEntry.source == ObservationSource.device,
                        SleepEntry.source_app == _provider_label(provider),
                    )
                )
            ).all()
        )
    has_route: dict[str, bool] = {}
    if old_ids:
        rows = await session.execute(
            select(WorkoutSession.external_id, WorkoutSession.has_route).where(
                WorkoutSession.family_id == family_id,
                WorkoutSession.member_id == member_id,
                WorkoutSession.source == provider,
                WorkoutSession.external_id.in_(old_ids),
            )
        )
        has_route = {str(external_id): bool(routed) for external_id, routed in rows.all()}
    kept_nights = [n for n in nights if night_of(n) not in owned_days]
    kept_workouts = [
        w
        for w in workouts
        if not (
            w.external_id in old_ids
            and w.external_id in has_route
            and (has_route[w.external_id] or not w.route_points)
        )
    ]
    return kept_nights, kept_workouts
