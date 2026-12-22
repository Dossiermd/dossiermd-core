"""Sleep entries — encrypted-at-rest, decrypted through the audited boundary.

Mirrors the measurement service: Tier-0 ``night_of``/``source`` columns for
ordering, the rest of the night (times, quality, awakenings, nocturia, latency,
journal) encrypted together as JSON under the family DEK.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import math
import uuid
from typing import Literal

from cryptography.exceptions import InvalidTag
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.family import Family, FamilyMember
from app.models.family_key import FamilyKey
from app.models.measurement import ObservationSource
from app.models.sleep import SleepEntry
from app.security.boundary import family_cipher_scope, open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_read_lock
from app.security.principal import Principal

# Default listing window when the caller gives no explicit date bounds: the last
# year of nights (the widest window the clients chart), so the list stays bounded
# as history grows instead of decrypting every night ever logged.
DEFAULT_WINDOW_DAYS = 366

# The Tier-1 fields carried inside payload_ciphertext.
PAYLOAD_FIELDS = (
    "sleep_start",
    "sleep_end",
    "duration_min",
    "duration_basis",
    "legacy_duration_min",
    "quality",
    "awakenings",
    "nocturia",
    "latency_min",
    "journal",
    # Minutes east of UTC the clock times were entered in, so a night logged in another
    # timezone still renders as the bedtime that was typed.
    "tz_offset_min",
    # Per-stage segments for the hypnogram: [{stage, start, end}] (stage ∈ awake/rem/light/
    # deep/out_of_bed), times ISO. Imported from Health Connect; absent for manual logs.
    "stages",
    # Connector fingerprint of the vendor's night. Internal: never in SleepEntryOut.
    "vendor_sha256",
)

# Internal connector bookkeeping inside the encrypted payload: never in the API, the portable
# archive or its viewer shards (an archive is a copy of record, not a replay cache). An
# encrypted backup carries it with the ciphertext.
INTERNAL_PAYLOAD_FIELDS = ("vendor_sha256",)


# A night can't be longer than the day it happened in. The derived path used to bypass
# ``SleepEntryCreate.duration_min``'s own ge=0/le=1440 bound entirely.
MAX_NIGHT_MINUTES = 1440

# ``night_of`` is the date you woke up, judged against the SERVER's date. A device far
# enough east is legitimately a calendar day ahead, so allow one day of slack rather than
# rejecting a real night; anything beyond that is a typo or a bad client clock.
FUTURE_NIGHT_SLACK_DAYS = 1


class SleepDataUnreadable(RuntimeError):
    """Refuse the operation rather than replace an unreadable night's history."""

    def __init__(self) -> None:
        super().__init__("sleep_data_unreadable")


def _as_aware(dt: datetime.datetime) -> datetime.datetime:
    """Naive timestamps are read as UTC so a naive/aware pair stays comparable.

    Subtracting one from the other used to raise an uncaught ``TypeError`` — a 500 on
    what is really a malformed request.
    """
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=datetime.UTC)


def resolve_duration(
    *,
    night_of: datetime.date,
    sleep_start: datetime.datetime | None,
    sleep_end: datetime.datetime | None,
    duration_min: float | None,
    latency_min: float | None,
    today: datetime.date | None = None,
) -> float | None:
    """Validate a supplied asleep total without deriving it from the recorded interval."""
    today = today or datetime.date.today()
    if night_of > today + datetime.timedelta(days=FUTURE_NIGHT_SLACK_DAYS):
        raise ValueError("That night hasn't happened yet.")
    if duration_min is not None:
        if not _finite(duration_min) or duration_min <= 0:
            raise ValueError("A night needs to be longer than zero finite minutes.")
        if duration_min > MAX_NIGHT_MINUTES:
            raise ValueError("A night can't be longer than 24 hours.")
    if sleep_start is not None and sleep_end is not None:
        start = _as_aware(sleep_start).astimezone(datetime.UTC)
        end = _as_aware(sleep_end).astimezone(datetime.UTC)
        span = (end - start).total_seconds() / 60
        if span <= 0:
            raise ValueError("Wake time must be after bedtime.")
        if span > MAX_NIGHT_MINUTES:
            raise ValueError("A night can't be longer than 24 hours.")
        if duration_min is not None and duration_min > span:
            raise ValueError("Time asleep can't be longer than time in bed.")
        if latency_min is not None and latency_min > span:
            raise ValueError("Time to fall asleep can't be longer than the night itself.")
    elif duration_min is not None and latency_min is not None and latency_min > duration_min:
        # Without bed and wake times the entered total is the night. TWIN: the latency
        # rule in AddSleepDialog.tsx ↔ ui/SleepScreen.kt ↔ Screens/SleepScreen.swift.
        raise ValueError("Time to fall asleep can't be longer than the night itself.")
    return duration_min


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def in_bed_minutes(payload: dict) -> float | None:
    start, end = (_coerce_dt(payload.get(k)) for k in ("sleep_start", "sleep_end"))
    if start is None or end is None:
        return None
    span = (
        _as_aware(end).astimezone(datetime.UTC) - _as_aware(start).astimezone(datetime.UTC)
    ).total_seconds() / 60
    return span if 0 < span <= MAX_NIGHT_MINUTES else None


def eligible_asleep_minutes(payload: dict) -> float | None:
    value = payload.get("duration_min")
    if payload.get("duration_basis") not in ("device", "reported"):
        return None
    if not _finite(value) or not 0 < value <= MAX_NIGHT_MINUTES:
        return None
    span = in_bed_minutes(payload)
    return value if span is None or value <= span else None


def sleep_payload_for_read(payload: dict) -> dict:
    """Lossless conservative projection; reads never promote unqualified provenance."""
    out = dict(payload)
    if out.get("duration_basis") not in ("device", "reported"):
        if out.get("duration_min") is not None and out.get("legacy_duration_min") is None:
            out["legacy_duration_min"] = out["duration_min"]
        out.update(duration_min=None, duration_basis="unknown")
    out["in_bed_min"] = in_bed_minutes(out)
    return out


def device_stage_minutes(payload: dict) -> float | None:
    """Independent asleep stages only; one corrupt segment invalidates the evidence."""
    stages = payload.get("stages")
    start, end = (_coerce_dt(payload.get(k)) for k in ("sleep_start", "sleep_end"))
    if not isinstance(stages, list) or not stages or in_bed_minutes(payload) is None:
        return None
    window_start = _as_aware(start).astimezone(datetime.UTC)
    window_end = _as_aware(end).astimezone(datetime.UTC)
    intervals = []
    for stage in stages:
        if not isinstance(stage, dict) or stage.get("stage") not in (
            "light",
            "rem",
            "deep",
            "awake",
            "out_of_bed",
        ):
            return None
        a, b = (_coerce_dt(stage.get(k)) for k in ("start", "end"))
        if a is None or b is None:
            return None
        a, b = _as_aware(a).astimezone(datetime.UTC), _as_aware(b).astimezone(datetime.UTC)
        if not window_start <= a < b <= window_end:
            return None
        intervals.append((a, b, stage["stage"]))
    intervals.sort()
    if any(b > next_a for (_, b, _), (next_a, _, _) in zip(intervals, intervals[1:], strict=False)):
        return None
    total = sum(
        (b - a).total_seconds() / 60
        for a, b, stage in intervals
        if stage in ("light", "rem", "deep")
    )
    return total if total > 0 else None


def _legacy_device_total_is_established(
    payload: dict, source: ObservationSource, source_app: str | None
) -> bool:
    total = payload.get("duration_min")
    if not _finite(total) or not 0 < total <= MAX_NIGHT_MINUTES:
        return False
    provider = {"Oura": "oura", "Polar": "polar"}.get(source_app or "")
    if source != ObservationSource.device or provider is None or int(total) != total:
        return False
    start, end = (_coerce_dt(payload.get(k)) for k in ("sleep_start", "sleep_end"))
    offset, stages = payload.get("tz_offset_min"), payload.get("stages")
    if (
        start is None
        or end is None
        or start.tzinfo is None
        or end.tzinfo is None
        or not isinstance(offset, int)
        or not -720 <= offset <= 840
        or not isinstance(stages, list)
        or in_bed_minutes(payload) is None
    ):
        return False
    from app.services.connector_activity import PulledNight, SleepSegment, _fingerprint

    try:
        segments = [
            SleepSegment(
                s["stage"],
                datetime.datetime.fromisoformat(s["start"]),
                datetime.datetime.fromisoformat(s["end"]),
            )
            for s in stages
        ]
        reconstructed = PulledNight(start, end, offset, int(total), segments)
        return payload.get("vendor_sha256") == _fingerprint(provider, reconstructed)
    except (KeyError, TypeError, ValueError):
        return False


def prepare_sleep_payload(
    *,
    night_of: datetime.date,
    payload: dict,
    source: ObservationSource,
    source_app: str | None,
    origin: Literal["patient", "sensor", "archive", "repair"],
    validate_new: bool = True,
    today: datetime.date | None = None,
) -> dict:
    """The sole sleep provenance resolver, shared by live writes, import and repair."""
    out = dict(payload)
    out.pop("in_bed_min", None)
    if origin in ("patient", "sensor"):
        normalise_times(out)
    basis, total = out.get("duration_basis"), out.get("duration_min")
    if origin in ("archive", "repair"):
        if basis not in ("device", "reported"):
            if total is not None and out.get("legacy_duration_min") is None:
                out["legacy_duration_min"] = total
            if basis != "unknown":
                basis = "unknown"
                if origin == "repair" and source == ObservationSource.health_app:
                    # The previous phone wire stored the session span as the total: as at
                    # ingress, its valid asleep stages are the independent asleep total, and
                    # the old span stays in legacy_duration_min.
                    staged = device_stage_minutes(out)
                    if staged is not None:
                        total, basis = staged, "device"
                elif origin == "repair" and _legacy_device_total_is_established(
                    out, source, source_app
                ):
                    basis = "device"
    else:
        if basis not in (None, "device", "reported", "unknown"):
            raise ValueError("Choose a valid asleep duration basis.")
        if basis is None:
            if origin == "sensor" and source == ObservationSource.health_app:
                total = device_stage_minutes(out)
                basis = "device" if total is not None else "unknown"
            else:
                basis = (
                    ("device" if origin == "sensor" else "reported")
                    if total is not None
                    else "unknown"
                )
        if validate_new:
            resolve_duration(
                night_of=night_of,
                sleep_start=_coerce_dt(out.get("sleep_start")),
                sleep_end=_coerce_dt(out.get("sleep_end")),
                duration_min=total,
                latency_min=out.get("latency_min"),
                today=today,
            )
    out["duration_basis"] = basis if total is not None else "unknown"
    out["duration_min"] = total if out["duration_basis"] != "unknown" else None
    return out


async def _sleep_write_target(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> None:
    """Recheck erasure and key existence after the family lock; never provision a key."""
    from fastapi import HTTPException

    active = await session.scalar(
        select(Family.id)
        .join(FamilyKey, FamilyKey.family_id == Family.id)
        .join(FamilyMember, FamilyMember.family_id == Family.id)
        .where(
            Family.id == family_id,
            Family.erasure_requested_at.is_(None),
            FamilyMember.id == member_id,
            FamilyMember.erasure_requested_at.is_(None),
        )
    )
    if active is None:
        raise HTTPException(404, "sleep member not found")


def normalise_times(payload: dict) -> None:
    """In-place: make any naive ``sleep_start``/``sleep_end`` UTC-aware before storage,
    so what comes back out compares cleanly with what goes in."""
    for key in ("sleep_start", "sleep_end"):
        v = _coerce_dt(payload.get(key))
        if v is not None:
            payload[key] = _as_aware(v).isoformat()


async def find_night(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    night_of: datetime.date,
    *,
    exclude_id: uuid.UUID | None = None,
) -> SleepEntry | None:
    """The existing entry for this person's night, if any — the duplicate guard behind
    the 409. ``exclude_id`` lets an edit keep its own night."""
    stmt = select(SleepEntry).where(
        SleepEntry.family_id == family_id,
        SleepEntry.member_id == member_id,
        SleepEntry.night_of == night_of,
    )
    if exclude_id is not None:
        stmt = stmt.where(SleepEntry.id != exclude_id)
    return (await session.execute(stmt.execution_options(populate_existing=True))).scalars().first()


def _serialise(payload: dict) -> str:
    out: dict = {}
    for k in PAYLOAD_FIELDS:
        v = payload.get(k)
        if isinstance(v, datetime.datetime):
            v = v.isoformat()
        out[k] = v
    return json.dumps(out)


async def create_sleep_entry(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    night_of: datetime.date,
    payload: dict,
    principal: Principal,
    source: ObservationSource = ObservationSource.manual,
    source_app: str | None = None,
    cipher: FamilyCipher | None = None,
    origin: Literal["patient", "sensor", "archive"] = "patient",
) -> SleepEntry:
    from app.security.boundary import validate_family_cipher

    if cipher is not None:
        validate_family_cipher(session, family_id, cipher)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    if origin != "archive":
        # The importer writes into members it created under its own family lock, like every
        # other archived table; a per-night query would also autoflush every night.
        await _sleep_write_target(session, family_id, member_id)
    # Validate a NEW device claim here; a merged historical basis survives unrelated edits.
    if (
        origin != "archive"
        and payload.get("duration_basis") == "device"
        and source not in (ObservationSource.device, ObservationSource.health_app)
    ):
        raise ValueError("Manual asleep totals must be reported, not device recorded.")
    prepared = prepare_sleep_payload(
        night_of=night_of, payload=payload, source=source, source_app=source_app, origin=origin
    )
    entry = SleepEntry(
        id=uuid.uuid4(),
        family_id=family_id,
        member_id=member_id,
        night_of=night_of,
        source=source,
        source_app=source_app,
        payload_ciphertext=b"",
    )
    # Undo, an archive import or a move-out recreates a synced night the person had moved: its
    # own times still tell the vendor's date. (A sync's own write carries vendor_sha256.)
    if source == ObservationSource.device and not payload.get("vendor_sha256"):
        entry.synced_night_of = _moved_from(prepared, night_of)
    session.add(entry)
    if origin != "archive":
        await session.flush()
    async with family_cipher_scope(
        session, family_id, principal, reason="record sleep", cipher=cipher
    ) as boundary:
        entry.payload_ciphertext = boundary.encrypt_str(
            _serialise(prepared), context=entry.aad_context("payload_ciphertext")
        )
    if origin == "archive":
        # The importer batches its flushes and audits the whole import once (data_import):
        # no flush or sleep_create row per night.
        return entry
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.sleep_create,
        family_id=family_id,
        resource=str(entry.id),
    )
    return entry


def _moved_from(payload: dict, night_of: datetime.date) -> datetime.date | None:
    """The wake date of a night filed under another date, by its own times; None when they fit
    ``night_of``. A wake time in UTC beside a UTC bedtime was normalised (``tz_offset_min`` is
    the local clock). Beside a local bedtime it is a real UTC wake-up, or one corrected in the
    web editor: either reading may fit."""
    start, end = _coerce_dt(payload.get("sleep_start")), _coerce_dt(payload.get("sleep_end"))
    if end is None:
        return None
    readings = [end.date()]
    offset = payload.get("tz_offset_min")
    if offset is not None and end.tzinfo is not None and not end.utcoffset():
        zone = datetime.timezone(datetime.timedelta(minutes=offset))
        readings.append(end.astimezone(zone).date())
        if start is None or not start.utcoffset():
            readings = readings[1:]
    return None if night_of in readings else readings[0]


def _coerce_dt(v: object) -> datetime.datetime | None:
    """A stored payload timestamp (ISO string) or an inbound one (datetime) → datetime."""
    if isinstance(v, datetime.datetime):
        return v
    if isinstance(v, str) and v:
        try:
            return datetime.datetime.fromisoformat(v)
        except ValueError:
            return None
    return None


async def update_sleep_entry(
    session: AsyncSession,
    *,
    entry: SleepEntry,
    patch: dict,
    principal: Principal,
    today: datetime.date | None = None,
    cipher: FamilyCipher | None = None,
    origin: Literal["patient", "sensor"] = "patient",
) -> dict:
    """Apply a partial edit to a night's encrypted payload and return the merged result.

    The whole night lives in one AES-GCM blob, so a partial update is a read-modify-write.
    Both halves happen inside ONE ``open_family_cipher`` call — one audited unwrap, one
    unit of work — and the merged night is validated before anything is re-encrypted, so a
    rejected edit leaves the stored blob untouched.
    """
    from app.security.boundary import validate_family_cipher

    fid, eid, mid = entry.family_id, entry.id, entry.member_id
    if cipher is not None:
        validate_family_cipher(session, fid, cipher)
    await acquire_family_crypto_lock(session, fid, blocking=True)
    await session.flush([entry])
    await _sleep_write_target(session, fid, mid)
    entry = await session.scalar(
        select(SleepEntry)
        .where(SleepEntry.id == eid, SleepEntry.family_id == fid)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if entry is None:
        from fastapi import HTTPException

        raise HTTPException(404, "sleep entry not found")
    if origin == "patient":
        # A patient's basis follows only the total they typed: a basis alone would relabel a
        # stored total ("device" promoting a typed number, null demoting a recorded one).
        if "duration_basis" in patch and "duration_min" not in patch:
            raise ValueError("Change the time asleep to change how it was recorded.")
        if patch.get("duration_basis") == "device":
            raise ValueError("Manual asleep totals must be reported, not device recorded.")
    async with family_cipher_scope(
        session, fid, principal, reason="edit sleep", cipher=cipher
    ) as boundary:
        raw = decrypt_sleep(boundary, entry)
        previous = sleep_payload_for_read(raw)
        changed_fields = set()
        for field in (
            "night_of",
            "sleep_start",
            "sleep_end",
            "duration_min",
            "duration_basis",
            "latency_min",
        ):
            if field not in patch:
                continue
            before = entry.night_of if field == "night_of" else previous.get(field)
            after = patch[field]
            if field in ("sleep_start", "sleep_end"):
                before, after = (
                    _as_aware(stamp) if (stamp := _coerce_dt(value)) is not None else None
                    for value in (before, after)
                )
            if before != after:
                changed_fields.add(field)
        merged = {**previous, **patch}
        night_of = merged.pop("night_of", entry.night_of)
        source = merged.pop("source", entry.source)
        if patch.get("duration_basis") == "device" and source not in (
            ObservationSource.device,
            ObservationSource.health_app,
        ):
            raise ValueError("Manual asleep totals must be reported, not device recorded.")
        if "duration_min" in patch:
            merged["duration_basis"] = (
                "unknown"
                if patch["duration_min"] is None
                else (patch.get("duration_basis") or "device")
                if origin == "sensor"
                else "reported"
            )
        merged = prepare_sleep_payload(
            night_of=night_of,
            payload=merged,
            source=source,
            source_app=entry.source_app,
            origin=origin,
            validate_new=bool(changed_fields),
            today=today,
        )
        stored = merged
        if raw.get("duration_basis") not in ("device", "reported", "unknown") and not (
            {"duration_min", "duration_basis"} & patch.keys()
        ):
            # Still awaiting sleep_semantics_v1: keep the raw total and basis so the repair
            # judges its evidence (vendor fingerprint, phone stages). A note or time edit
            # never decides provenance; the response reads it conservatively as unknown.
            stored = {
                **merged,
                "duration_min": raw.get("duration_min"),
                "duration_basis": raw.get("duration_basis"),
                "legacy_duration_min": raw.get("legacy_duration_min"),
            }
        entry.night_of, entry.source = night_of, source
        entry.payload_ciphertext = boundary.encrypt_str(
            _serialise(stored), context=entry.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.sleep_update,
        family_id=entry.family_id,
        resource=str(entry.id),
    )
    return merged


def decrypt_sleep(cipher: FamilyCipher, entry: SleepEntry) -> dict:
    if not entry.payload_ciphertext:
        raise SleepDataUnreadable()
    try:
        payload = json.loads(
            cipher.decrypt_str(
                entry.payload_ciphertext, context=entry.aad_context("payload_ciphertext")
            )
        )
    except (InvalidTag, ValueError, TypeError):
        raise SleepDataUnreadable() from None
    if not isinstance(payload, dict):
        raise SleepDataUnreadable()
    return payload


async def list_sleep_entries(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    principal: Principal,
    *,
    start: datetime.date | None = None,
    end: datetime.date | None = None,
    limit: int | None = None,
    exclude_private: bool = False,
) -> list[tuple[SleepEntry, dict]]:
    """Decrypted nights, newest-first. With neither ``start`` nor ``end`` given the
    window defaults to the last ``DEFAULT_WINDOW_DAYS`` nights (explicit bounds
    override); ``limit`` caps rows (most-recent-N — the order is already desc).
    ``exclude_private`` applies the egress source predicate in SQL before the limit (egress
    readers: the family and the person must be live, not pending erasure)."""
    if start is None and end is None:
        start = datetime.date.today() - datetime.timedelta(days=DEFAULT_WINDOW_DAYS)
    # A read (GET /sleep only): the SHARED family lock, before the rows, like the read lease.
    await acquire_family_crypto_read_lock(session, family_id)
    stmt = select(SleepEntry).where(SleepEntry.family_id == family_id)
    if exclude_private:
        from app.services.private_egress import source_predicate

        stmt = stmt.where(source_predicate("sleep_entries", family_id=family_id))
    if member_id is not None:
        stmt = stmt.where(SleepEntry.member_id == member_id)
    if start is not None:
        stmt = stmt.where(SleepEntry.night_of >= start)
    if end is not None:
        stmt = stmt.where(SleepEntry.night_of <= end)
    stmt = stmt.order_by(SleepEntry.night_of.desc())
    if limit is not None:
        stmt = stmt.limit(limit)
    rows = list((await session.execute(stmt.execution_options(populate_existing=True))).scalars())
    if not rows:
        return []
    async with open_family_cipher(
        session, family_id, principal, reason="read sleep", for_write=False
    ) as cipher:
        # AES-GCM releases the GIL — decrypt the whole batch off the event loop.
        out = await asyncio.to_thread(
            lambda: [
                (entry, sleep_payload_for_read(decrypt_sleep(cipher, entry))) for entry in rows
            ]
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.sleep_read,
        family_id=family_id,
    )
    return out


async def satisfied_sleep_days(
    session: AsyncSession, pairs: set[tuple[uuid.UUID, datetime.date]]
) -> set[tuple[uuid.UUID, datetime.date]]:
    """Of the given ``(member_id, date)`` pairs, the subset where a sleep entry already
    exists for that member with ``night_of`` == that date — i.e. the "log your sleep"
    reminder is "done" for the day (decoupled model; mirrors ``satisfied_measurement_days``.
    ``night_of`` is the date you woke up, which is exactly the day a morning reminder
    nudges, so they line up)."""
    if not pairs:
        return set()
    members = {m for m, _ in pairs}
    days = {d for _, d in pairs}
    rows = (
        await session.execute(
            select(SleepEntry.member_id, SleepEntry.night_of)
            .where(SleepEntry.member_id.in_(members), SleepEntry.night_of.in_(days))
            .distinct()
        )
    ).all()
    have = {(mid, day) for mid, day in rows}
    return {p for p in pairs if p in have}
