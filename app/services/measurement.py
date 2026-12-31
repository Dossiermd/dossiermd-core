"""Measurement time-series: encrypted readings.

Values are encrypted (Tier-1) and decrypted through the audited boundary for
charting. Measurement reminders are **decoupled** from logging (same model as
supplements): recording a reading never completes/advances a reminder event — a
reminder's per-day doneness is computed from the readings instead
(``satisfied_measurement_days``), and the recurring row rolls itself forward via
``app.services.schedule.advance_due_reminders``.
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import datetime
import json
import logging
import math
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any, Literal, cast

from cryptography.exceptions import InvalidTag
from sqlalchemy import Select, and_, case, delete, func, literal, or_, select, text, tuple_
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, undefer
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import AuditDetails, record_audit
from app.config import get_settings
from app.models.annotation import MeasurementAnnotation
from app.models.audit import ActorType, AuditAction
from app.models.dose import DoseLog
from app.models.measurement import (
    DAY_BUCKET_HOUR,
    GRAIN_DAY,
    GRAIN_HOUR,
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MeasurementRollupState,
    MetricType,
    ObservationSource,
)
from app.security.boundary import family_cipher_scope, open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.field_aad import field_aad
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_locks
from app.security.principal import Principal
from app.security.tno_metadata import is_blinded
from app.services import measurement_units
from app.services.cost_admission import thread_work_to_completion
from app.services.day_total_sources import counted_in_day_total
from app.services.dose_schedule import due_at
from app.services.measurement_codec import (
    ChunkCodecError,
    ChunkSample,
    pack_samples,
    unpack_samples,
)
from app.services.measurement_policy import is_cumulative_metric
from app.services.read_budgets import METADATA_BATCH_SIZE, RAW_READING_CAP

# Key identifying one rollup DAY: (member, metric_type, custom_metric, day). This stays
# the unit of recomputation even though two grains are stored — refreshing a day
# necessarily refreshes its hours, so every caller that already knew which days it
# touched (writes, deletes, compaction, bulk imports) needs no change.
RollupKey = tuple[uuid.UUID, MetricType, str | None, datetime.date]
# One stored bucket: a RollupKey plus its resolution.
BucketKey = tuple[uuid.UUID, MetricType, str | None, datetime.date, str, int]
# Schema version of the encrypted rollup payload. Bump when `_aggregate` changes shape;
# `MeasurementRollupState.version` below this means the family's cache must be rebuilt
# before it can be served as complete. (A rule change that only affects families WITH
# compacted chunks is handled by a migration marking exactly those families stale —
# see 0149 — rather than a fleet-wide bump that would rebuild every family's cache.)
# A stale cache whose days up to `built_through` are still right holds the NEGATED version, so a
# bump distrusts those days too.
ROLLUP_PAYLOAD_VERSION = 4


class MeasurementDataUnreadable(RuntimeError):
    """Refuse the whole operation rather than silently dropping packed history."""

    def __init__(self) -> None:
        super().__init__("measurement_data_unreadable")


@dataclass
class MeasurementValue:
    value: float
    value2: float | None
    notes: str | None
    canonical_value: float | None = None
    canonical_value2: float | None = None
    canonical_unit: str | None = None
    canonical_status: str | None = None
    canonical_version: int | None = None


@dataclass(frozen=True)
class MeasurementComputation:
    value: float
    value2: float | None
    unit: str | None


def measurement_computation(
    row: Measurement | RowReading | ChunkReading, reading: MeasurementValue
) -> MeasurementComputation | None:
    if reading.canonical_version != measurement_units.MEASUREMENT_REGISTRY_VERSION:
        return None
    if reading.canonical_status == "ready" and reading.canonical_value is not None:
        return MeasurementComputation(
            reading.canonical_value, reading.canonical_value2, reading.canonical_unit
        )
    if reading.canonical_status == "custom" and row.metric_type == MetricType.other:
        return MeasurementComputation(reading.value, reading.value2, row.unit)
    return None


def derive_canonical(
    target: Measurement | MeasurementChunk | RowReading, value: float, value2: float | None
) -> measurement_units.PreparedMeasurementValue:
    """The entered value in its metric's canonical unit, worked out on every read and never
    stored. A reading that can't be converted is ``unconvertible`` and has no canonical value,
    so it stays visible but never enters arithmetic."""
    unit = measurement_units.measurement_ingest_unit(target.metric_type, target.unit)
    try:
        return measurement_units.prepare_measurement_value(target.metric_type, value, value2, unit)
    except (measurement_units.MeasurementRefusal, TypeError):
        return measurement_units.PreparedMeasurementValue(
            value,
            value2,
            target.unit,
            None,
            None,
            None,
            measurement_units.MEASUREMENT_REGISTRY_VERSION,
            "unconvertible",
        )


def write_measurement_value(
    cipher: FamilyCipher,
    target: Measurement | MeasurementChunk,
    *,
    reading: MeasurementValue | None = None,
    samples: list[ChunkSample] | None = None,
    mode: Literal["interactive", "ingest", "archive", "preserve", "restore"] = "interactive",
) -> None:
    """Prepare then encrypt a complete payload through an already-open family boundary.

    No session I/O or commits: bulk/compaction callers can use this in a thread hop.
    All validation and encryption finishes before any stored field is assigned.
    """
    cipher.assert_usable(for_write=True)
    if mode not in ("interactive", "ingest", "archive", "preserve", "restore"):
        raise ValueError("unsupported measurement write mode")
    if not isinstance(target, (Measurement, MeasurementChunk)):
        raise ValueError("expected a measurement row or chunk")
    if cipher.family_id != str(target.family_id):
        raise ValueError("measurement cipher family mismatch")
    stored_unit = target.unit
    original_unit = target.original_unit
    if mode in ("interactive", "ingest"):
        stored_unit, entered_unit = measurement_units.measurement_storage_unit(
            target.metric_type, target.unit
        )
        if original_unit is None and isinstance(target, Measurement):
            original_unit = entered_unit
    original_unit = measurement_units.measurement_original_unit(
        target.metric_type, stored_unit, original_unit, ingest=mode != "interactive"
    )
    if mode == "restore":
        if reading is not None or samples is not None:
            raise ValueError("restore takes a loaded target only")
        # Open every restored reading, so a damaged backup is refused here.
        if isinstance(target, MeasurementChunk):
            decode_chunk(cipher, target)
        else:
            _decrypt_entered(cipher, target)
        target.original_unit = original_unit
        return
    if mode in ("interactive", "ingest"):
        # Refuse an unsupported unit or an impossible value before anything is stored.
        checked_unit = (
            measurement_units.measurement_ingest_unit(target.metric_type, target.unit)
            if mode == "ingest"
            else target.unit
        )
        for entry in samples or ([reading] if reading is not None else []):
            measurement_units.prepare_measurement_value(
                target.metric_type, entry.value, entry.value2, checked_unit
            )
    if isinstance(target, MeasurementChunk):
        if samples is None or reading is not None:
            raise ValueError("chunks require samples only")
        # Only legacy callers with a uniform header need that header copied into
        # samples. Preserve/rewrite inputs already carry each sample's own spelling.
        use_header = mode != "preserve" and all(s.original_unit is None for s in samples)
        checked = [
            replace(
                sample,
                original_unit=measurement_units.measurement_original_unit(
                    target.metric_type,
                    stored_unit,
                    original_unit if use_header else sample.original_unit,
                    ingest=mode != "interactive",
                ),
            )
            for sample in samples
        ]
        spellings = {s.original_unit for s in checked}
        original_unit = next(iter(spellings)) if len(spellings) == 1 else None
        payload = cipher.encrypt(
            pack_samples(checked), context=target.aad_context("payload_ciphertext")
        )
        target.payload_ciphertext = payload
        target.unit, target.original_unit = stored_unit, original_unit
        return
    if reading is None or samples is not None:
        raise ValueError("rows require a reading only")
    from app.security.envelope import PublicFamilyCipher
    from app.security.tno_metadata import blind_if_strict, is_blinded

    raw_custom = (
        target.custom_metric
        if target.custom_metric and not is_blinded(target.custom_metric)
        else getattr(target, "_raw_custom_metric", None)
    )
    value_payload: dict[str, object] = {"value": reading.value, "value2": reading.value2}
    if raw_custom:
        value_payload["custom_metric"] = raw_custom
    if isinstance(cipher, PublicFamilyCipher) and raw_custom:
        target._raw_custom_metric = raw_custom  # type: ignore[attr-defined]
        target.custom_metric = "h1:v3blind"
    elif cipher.strict_versioned and raw_custom:
        target._raw_custom_metric = raw_custom  # type: ignore[attr-defined]
        target.custom_metric = blind_if_strict(cipher, "custom_metric", raw_custom)
    value_blob = cipher.encrypt_str(
        json.dumps(value_payload), context=target.aad_context("value_ciphertext")
    )
    notes_blob = (
        cipher.encrypt_str(reading.notes, context=target.aad_context("notes_ciphertext"))
        if reading.notes
        else None
    )
    target.value_ciphertext = value_blob
    target.notes_ciphertext = notes_blob
    target.unit, target.original_unit = stored_unit, original_unit


def _custom_key(name: str) -> str:
    """The comparison key for a custom-metric name: trim + collapse internal
    whitespace + case-fold. Used only to MATCH an existing series — the stored
    spelling (whatever the first reading used) is what every later reading reuses."""
    return " ".join(name.split()).casefold()


# Only a name a PERSON typed or spoke is folded onto a stored spelling. Machine ingest
# (device / Health Connect batches, file import, OAuth pulls) sends stable program-made
# names AND builds its overwrite/dedup keys from that exact spelling before calling in
# here — rewriting it would make every re-sync miss its own
# rows and add another copy. A mirror (``origin_id`` set) copies its primary verbatim.
_TYPED_SOURCES = frozenset({ObservationSource.manual, ObservationSource.voice})


def _folds_custom_name(
    metric_type: MetricType, source: ObservationSource, origin_id: uuid.UUID | None
) -> bool:
    return metric_type == MetricType.other and source in _TYPED_SOURCES and origin_id is None


async def canonical_custom_metric(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    name: str,
    principal: Principal,
) -> str:
    """Reuse the spelling already on file for this member's ``other`` series matching
    ``name`` after trim + whitespace-collapse + case-fold, so "Ketones"/"ketones"/
    "  KETONES " land in one series instead of three. Falls back to the trimmed input when
    nothing matches (the first-ever reading under this name), and on a family whose names are
    sealed when this request can't read them (a keyless write).

    When several stored spellings match (series that forked before this existed), a name
    that IS one of them keeps it; any other variant gets the lowest one, so the choice
    never depends on the order the database returned the rows in."""
    names = await custom_metric_names(session, family_id, member_id, principal, reminders=True)
    return stored_spelling(names, name)


def stored_spelling(names: Iterable[str], name: str) -> str:
    """``canonical_custom_metric``'s rule over names already read."""
    key = _custom_key(name)
    matches = {existing for existing in names if _custom_key(existing) == key}
    trimmed = name.strip()
    if not matches or trimmed in matches:
        return trimmed
    return min(matches)


async def custom_metric_names(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    principal: Principal,
    *,
    reminders: bool = False,
) -> list[str]:
    """Every stored spelling of this member's own (``other``) series names — rows and packed
    chunks. Tier-0: the plaintext ``custom_metric`` column only, never a decrypted value. On a
    ``tno_v3`` family the names are sealed: see ``_sealed_custom_metric_names``.

    ``reminders`` adds the names reminders have there, so only a save that folds a typed name may
    ask for them."""
    return await _sealed_custom_metric_names(session, family_id, member_id, principal, reminders)


# A name sealed in a reading that can't be decrypted is looked for in the series' next ones.
_NAME_TRIES = 3


def _newest_of_each_series(
    model: Any, at: Any, family_id: uuid.UUID, member_ids: Collection[uuid.UUID]
) -> Select[Any]:
    """The ``_NAME_TRIES`` newest rows of each of these people's named custom series."""
    from app.services.connector_ingest import UNNAMED_SERIES

    rank = (
        func.row_number()
        .over(partition_by=(model.member_id, model.custom_metric), order_by=(at.desc(), model.id))
        .label("rank")
    )
    ranked = (
        select(model.id, rank)
        .where(
            model.family_id == family_id,
            model.member_id.in_(member_ids),
            model.metric_type == MetricType.other,
            model.custom_metric.is_not(None),
            model.custom_metric != UNNAMED_SERIES,
        )
        .subquery()
    )
    newest = select(ranked.c.id).where(ranked.c.rank <= _NAME_TRIES)
    return select(model).where(model.id.in_(newest))


async def series_name_sources(
    session: AsyncSession, family_id: uuid.UUID, member_ids: Collection[uuid.UUID]
) -> tuple[list[Measurement], list[MeasurementChunk]]:
    """The rows that ``read_series_names`` needs to name these people's custom series."""
    rows = list(
        await session.scalars(
            _newest_of_each_series(Measurement, Measurement.measured_at, family_id, member_ids)
        )
    )
    chunks: list[MeasurementChunk] = []
    if await chunks_available(session):
        chunks = list(
            await session.scalars(
                _newest_of_each_series(
                    MeasurementChunk, MeasurementChunk.start_at, family_id, member_ids
                ).options(undefer(MeasurementChunk.payload_ciphertext))
            )
        )

    return rows, chunks


def read_series_names(
    cipher: FamilyCipher, rows: list[Measurement], chunks: list[MeasurementChunk]
) -> dict[tuple[uuid.UUID, str], str]:
    """The name behind each person's custom-series index. An index stands for one spelling, so
    one reading of each names the whole series."""
    named: dict[tuple[uuid.UUID, str], str] = {}
    for m in rows:
        if m.custom_metric is None or (key := (m.member_id, m.custom_metric)) in named:
            continue
        with contextlib.suppress(MeasurementDataUnreadable):
            decrypt_measurement(cipher, m)
        if not is_blinded(name := stored_custom_name(m)):
            named[key] = name
    for chunk in chunks:
        if chunk.custom_metric is None or (key := (chunk.member_id, chunk.custom_metric)) in named:
            continue
        if not is_blinded(chunk.custom_metric):
            named[key] = chunk.custom_metric
            continue
        for sample in _readable_chunks(cipher, [chunk]).get(chunk.id, []):
            if sample.custom_metric:
                named[key] = sample.custom_metric
                break
    return named


async def sealed_series_names(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID, cipher: FamilyCipher
) -> dict[str, str]:
    """The name behind each custom-series index of one person of a ``tno_v3`` family."""
    rows, chunks = await series_name_sources(session, family_id, {member_id})
    named = await asyncio.to_thread(read_series_names, cipher, rows, chunks)
    return {token: name for (_, token), name in named.items()}


async def _sealed_custom_metric_names(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    principal: Principal,
    reminders: bool,
) -> list[str]:
    """``custom_metric_names`` for a ``tno_v3`` family. Empty without the family's keys.

    A reminder's name counts too when a typed name is folded. The bell compares a reminder's index
    with the readings' without any key, so the first reading of a series must take the spelling its
    reminder already has. Once a series has readings, only their spelling counts. An open
    reminder that has another one takes it, or no typed reading could meet it. A private reminder
    is left out: an ordinary request doesn't carry the key that opens it."""
    from app.security.boundary import require_ingest_seed
    from app.security.tno_metadata import open_tno_grant_cipher
    from app.services.connector_ingest import UNNAMED_SERIES
    from app.services.schedule import open_series_reminders, respell_reminder

    if await lacks_keys_to_replace(session, family_id):
        return []
    if await session.scalar(
        select(Measurement.id)
        .where(
            Measurement.family_id == family_id,
            Measurement.member_id == member_id,
            Measurement.custom_metric == UNNAMED_SERIES,
        )
        .limit(1)
    ):
        # A name still sealed to the ingest key could be the one that was typed.
        await require_ingest_seed(session, family_id)

    # Opened first: with the family's lock held this names the pending keyless readings.
    cipher = await open_tno_grant_cipher(session, family_id, principal)
    try:
        names = set((await sealed_series_names(session, family_id, member_id, cipher)).values())
        if not reminders:
            return sorted(names)
        readable = await open_series_reminders(session, cipher, family_id, {member_id})
        with_readings = {_custom_key(name) for name in names}
        for event, content, name in readable:
            if _custom_key(name) in with_readings and name not in names:
                name = stored_spelling(names, name)
                await respell_reminder(session, cipher, event, content, name)
        return sorted(names | {n for *_, n in readable if _custom_key(n) not in with_readings})
    finally:
        cipher.close()


async def respell_reminders(
    session: AsyncSession, cipher: FamilyCipher, written: list[Measurement]
) -> None:
    """Give open reminders the spelling of the newest reading of their series, of which
    ``written`` are the ones just stored: the bell matches a reminder by its exact spelling.
    Needs the family's crypto lock and rows whose names are readable."""
    from sqlalchemy.orm.attributes import set_committed_value

    from app.security.tno_metadata import blind_if_strict
    from app.services.schedule import open_series_reminders, respell_reminder

    newest: dict[tuple[uuid.UUID, str], tuple[str, datetime.datetime]] = {}
    for m in sorted(written, key=lambda m: _utc_us(m.measured_at)):
        if m.metric_type == MetricType.other and (name := stored_custom_name(m)):
            if not is_blinded(name):
                newest[(m.member_id, _custom_key(name))] = (name, m.measured_at)
    if not newest:
        return
    await session.flush()
    stores: list[tuple[Any, Any]] = [(Measurement, Measurement.measured_at)]
    if await chunks_available(session):
        stores.append((MeasurementChunk, MeasurementChunk.end_at))
    for event, content, name in await open_series_reminders(
        session, cipher, written[0].family_id, {member_id for member_id, _ in newest}
    ):
        # Back to the index, which the request may still compare with readings, as the bell does.
        token = blind_if_strict(cipher, "custom_metric", name)
        set_committed_value(event, "custom_metric", token)
        spelling, at = newest.get((event.member_id, _custom_key(name)), (name, None))
        if at is None or spelling == name:
            continue
        own = [
            await session.scalar(
                select(func.max(last)).where(
                    model.family_id == event.family_id,
                    model.member_id == event.member_id,
                    model.custom_metric == token,
                )
            )
            for model, last in stores
        ]
        if all(last is None or _utc_us(last) < _utc_us(at) for last in own):
            await respell_reminder(session, cipher, event, content, spelling)
            token = blind_if_strict(cipher, "custom_metric", spelling)
            set_committed_value(event, "custom_metric", token)


async def create_measurement(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    metric_type: MetricType,
    unit: str | None,
    measured_at: datetime.datetime,
    reading: MeasurementValue,
    principal: Principal,
    original_unit: str | None = None,
    source: ObservationSource = ObservationSource.manual,
    source_id: uuid.UUID | None = None,
    source_app: str | None = None,
    document_id: uuid.UUID | None = None,
    custom_metric: str | None = None,
    origin_id: uuid.UUID | None = None,
    write_mode: Literal["interactive", "ingest", "archive"] = "interactive",
    cipher: FamilyCipher | None = None,
    name_resolved: bool = False,
) -> Measurement:
    """``name_resolved``: the caller already took ``custom_metric`` to its stored spelling. An
    overwrite must, because it has deleted the reading that may be the last to carry it."""
    if origin_id is None:
        from app.services.profile_sync import acquire_member_mirror_crypto_locks

        await acquire_member_mirror_crypto_locks(session, family_id, member_id)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    if custom_metric and not name_resolved and _folds_custom_name(metric_type, source, origin_id):
        custom_metric = await canonical_custom_metric(
            session,
            family_id=family_id,
            member_id=member_id,
            name=custom_metric,
            principal=principal,
        )
    measurement = Measurement(
        id=uuid.uuid4(),
        family_id=family_id,
        member_id=member_id,
        metric_type=metric_type,
        custom_metric=custom_metric if metric_type == MetricType.other else None,
        unit=unit,
        original_unit=original_unit,
        measured_at=measured_at,
        source=source,
        source_id=source_id,
        source_app=source_app,
        document_id=document_id,
        origin_id=origin_id,
        written_by_user_id=_writer_user_id(principal, origin_id),
        value_ciphertext=b"",
    )
    from typing import cast

    from app.security.boundary import open_public_family_cipher
    from app.security.grant_context import (
        has_active_vault_bundle_or_grant,
        keyless_write_permitted,
    )

    # The one-way path is for a mirror into a family whose keys this request does not hold,
    # or a deliberate keyless write (worker, write-only token, accepted background upload).
    # An interactive write without keys takes the keyed path and gets its 428 ``vault_locked``.
    use_blind_pub = (
        cipher is None
        and not has_active_vault_bundle_or_grant(family_id)
        and (origin_id is not None or keyless_write_permitted())
    )

    if use_blind_pub:
        async with open_public_family_cipher(session, family_id, member_id=member_id) as pub_c:
            write_measurement_value(
                cast(FamilyCipher, pub_c), measurement, reading=reading, mode=write_mode
            )
            session.add(measurement)
            await session.flush()
            raw_cm = getattr(measurement, "_raw_custom_metric", None)
            if raw_cm:
                from sqlalchemy.orm.attributes import set_committed_value

                set_committed_value(measurement, "custom_metric", raw_cm)
        await mark_rollups_stale(session, family_id, since=_rollup_day(measured_at))
    else:
        async with family_cipher_scope(
            session, family_id, principal, reason="record measurement", cipher=cipher
        ) as active:
            write_measurement_value(active, measurement, reading=reading, mode=write_mode)
            session.add(measurement)
            await session.flush()
            # Maintain the day's rollup inside the same boundary (re-aggregate that day
            # from raw rows — the just-flushed row is included). Also covers an overwrite,
            # where the stale row was already deleted before this insert.
            await _refresh_rollups(
                session,
                family_id=family_id,
                cipher=active,
                keys={rollup_key(measurement)},
                principal=principal,
            )
            await respell_reminders(session, active, [measurement])
            raw_cm = getattr(measurement, "_raw_custom_metric", None)
            if raw_cm:
                from sqlalchemy.orm.attributes import set_committed_value

                await session.flush()
                set_committed_value(measurement, "custom_metric", raw_cm)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.measurement_create,
        family_id=family_id,
        resource=str(measurement.id),
    )
    return measurement


async def retire_sealed_series(
    session: AsyncSession,
    family_id: uuid.UUID,
    changes: Iterable[tuple[uuid.UUID, MetricType | None, datetime.datetime | None]],
) -> None:
    """A reading was edited or deleted: retire the device-sealed copies that charted its
    series (ADR-0061). Compaction and repairs keep values and never call this."""
    from app.services.outward import retire_sealed_for_series

    await retire_sealed_for_series(session, family_id=family_id, changes=list(changes))


async def retire_sealed_mirror_series(
    session: AsyncSession, primary_ids: Iterable[uuid.UUID]
) -> None:
    """Primaries are about to be deleted, and their mirrors in the login's other families go
    with them (``origin_id`` ON DELETE CASCADE): retire the sealed copies there too. Call it
    BEFORE the delete; the caller already holds the profile families' locks."""
    from app.services.outward import retire_sealed_for_series

    ids = list(primary_ids)
    if not ids:
        return
    rows = (
        await session.execute(
            select(
                Measurement.family_id,
                Measurement.member_id,
                Measurement.metric_type,
                Measurement.measured_at,
            ).where(Measurement.origin_id.in_(ids))
        )
    ).all()
    by_family: dict[uuid.UUID, list[tuple[uuid.UUID, MetricType, datetime.datetime]]] = {}
    for fid, mid, metric, at in rows:
        by_family.setdefault(fid, []).append((mid, metric, at))
    for fid, changes in sorted(by_family.items()):
        await retire_sealed_for_series(session, family_id=fid, changes=changes)


async def update_measurement_value(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    measurement_id: uuid.UUID,
    updates: dict[str, object],
    principal: Principal,
) -> tuple[Measurement, MeasurementValue]:
    from fastapi import HTTPException

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await lock_rollup_families(session, [family_id])
    measurement = await session.scalar(
        select(Measurement)
        .where(Measurement.id == measurement_id, Measurement.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if measurement is None:
        located = await find_chunk_for_reading(session, family_id, measurement_id)
        if located is None:
            raise HTTPException(404, "measurement not found")
        chunk, index = located
        return await extract_chunk_reading(
            session,
            family_id=family_id,
            chunk=chunk,
            index=index,
            updates=updates,
            principal=principal,
        )
    async with open_family_cipher(
        session, family_id, principal, reason="edit measurement"
    ) as cipher:
        existing = decrypt_measurement(cipher, measurement)
        if "value" in updates and updates["value"] is None:
            raise HTTPException(422, "value cannot be null")
        reading = MeasurementValue(
            cast(float, updates.get("value", existing.value)),
            cast(float | None, updates.get("value2", existing.value2)),
            cast(str | None, updates.get("notes", existing.notes)),
        )
        unit = cast(str | None, updates.get("unit", measurement.unit))
        write_mode: Literal["interactive", "ingest"] = (
            "ingest" if unit == measurement.unit else "interactive"
        )
        measurement_units.prepare_measurement_value(
            measurement.metric_type,
            reading.value,
            reading.value2,
            measurement_units.measurement_ingest_unit(measurement.metric_type, unit)
            if write_mode == "ingest"
            else unit,
        )
        measurement_units.measurement_storage_unit(measurement.metric_type, unit)
        old_key = rollup_key(measurement)
        old_at = measurement.measured_at
        if unit != measurement.unit:
            measurement.original_unit = None
        measurement.unit = unit
        if updates.get("measured_at") is not None:
            measurement.measured_at = cast(datetime.datetime, updates["measured_at"])
            if _utc_us(old_at) != _utc_us(measurement.measured_at):
                measurement.total_day = None  # moved by a person: no sync replaces it any more
        write_measurement_value(cipher, measurement, reading=reading, mode=write_mode)
        await retire_sealed_series(
            session,
            family_id,
            [
                (
                    measurement.member_id,
                    measurement.metric_type,
                    # _utc_us: a row read back from SQLite is naive, an edit is aware.
                    min(old_at, measurement.measured_at, key=_utc_us),
                )
            ],
        )
        await _refresh_rollups(
            session,
            family_id=family_id,
            cipher=cipher,
            keys={old_key, rollup_key(measurement)},
            principal=principal,
        )
        raw_cm = getattr(measurement, "_raw_custom_metric", None)
        if raw_cm:
            from sqlalchemy.orm.attributes import set_committed_value

            await session.flush()
            set_committed_value(measurement, "custom_metric", raw_cm)
    return measurement, reading


@dataclass
class MeasurementDraft:
    """One reading in a bulk ingest — the same fields ``create_measurement`` takes,
    collected so a whole batch can be encrypted/flushed/audited as one unit."""

    member_id: uuid.UUID
    metric_type: MetricType
    unit: str | None
    measured_at: datetime.datetime
    reading: MeasurementValue
    source: ObservationSource = ObservationSource.manual
    source_id: uuid.UUID | None = None
    source_app: str | None = None
    custom_metric: str | None = None
    origin_id: uuid.UUID | None = None
    original_unit: str | None = None
    # A caller-chosen row id (the connector pull's deterministic id, so its keyed and keyless
    # paths address the same row); a random one otherwise.
    row_id: uuid.UUID | None = None
    total_day: datetime.date | None = None


async def create_measurements_bulk(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    drafts: list[MeasurementDraft],
    principal: Principal,
    reason: str = "record measurements",
    cipher: FamilyCipher | None = None,
    write_mode: Literal["interactive", "ingest", "archive"] = "interactive",
    names_resolved: bool = False,
    in_place: Mapping[int, Measurement] | None = None,
) -> list[Measurement]:
    """Bulk ingest path (device batch / file import): ONE boundary open (one
    ``key_unwrap`` audit row) for the whole batch, ids pre-assigned so AAD binding
    needs no per-row flush, encryption off the event loop, ONE flush, and ONE
    aggregated ``measurement_create`` audit row carrying the count. Returns the
    rows in draft order. ``create_measurement`` stays the single-log path.

    ``cipher``: pass an ALREADY-OPEN boundary and this function reuses it instead of
    opening its own. The file importer needs one open anyway (its chunk-aware dedup read
    has to decrypt), so injecting it keeps an import at a single ``key_unwrap`` audit row
    rather than two. Omit it and the behaviour is exactly what it always was.

    ``names_resolved``: as ``create_measurement``'s ``name_resolved``, for every draft.

    ``in_place``: by draft index, the stored reading (same series) that takes the draft's values
    instead of a new row, which keeps the copies in other units. Needs the family's keys.
    """
    if cipher is not None:
        from app.security.boundary import validate_family_cipher

        validate_family_cipher(session, family_id, cipher)
    primary_members = {draft.member_id for draft in drafts if draft.origin_id is None}
    if primary_members:
        from app.services.profile_sync import acquire_member_mirror_crypto_locks

        await acquire_member_mirror_crypto_locks(
            session, family_id, next(iter(primary_members)) if len(primary_members) == 1 else None
        )
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    if not drafts:
        return []
    # Cache canonicalisation per (member, key) within the batch: the first draft under a
    # name resolves it against the DB, every later draft in the same batch — matched or
    # not yet stored — reuses that same answer rather than re-querying.
    custom_metric_cache: dict[tuple[uuid.UUID, str], str] = {}
    rows = []
    in_place = in_place or {}
    left_keys: set[RollupKey] = set()  # the buckets of the rows' old times
    if in_place:
        left = await mirror_rollup_keys(session, [m.id for m in in_place.values()], own=True)
        left_keys = left[family_id]
    for i, d in enumerate(drafts):
        if i in in_place:
            rows.append(in_place[i])
            continue
        custom_metric = d.custom_metric
        if (
            custom_metric
            and not names_resolved
            and _folds_custom_name(d.metric_type, d.source, d.origin_id)
        ):
            cache_key = (d.member_id, _custom_key(custom_metric))
            cached = custom_metric_cache.get(cache_key)
            if cached is None:
                cached = await canonical_custom_metric(
                    session,
                    family_id=family_id,
                    member_id=d.member_id,
                    name=custom_metric,
                    principal=principal,
                )
                custom_metric_cache[cache_key] = cached
            custom_metric = cached
        rows.append(
            Measurement(
                # pre-assigned so aad_context() works without a flush
                id=d.row_id or uuid.uuid4(),
                family_id=family_id,
                member_id=d.member_id,
                metric_type=d.metric_type,
                custom_metric=custom_metric if d.metric_type == MetricType.other else None,
                unit=d.unit,
                original_unit=d.original_unit,
                measured_at=d.measured_at,
                source=d.source,
                source_id=d.source_id,
                source_app=d.source_app,
                total_day=d.total_day,
                origin_id=d.origin_id,
                written_by_user_id=_writer_user_id(principal, d.origin_id),
                value_ciphertext=b"",
            )
        )
    from typing import cast

    from app.security.boundary import open_public_family_cipher
    from app.security.grant_context import (
        has_active_vault_bundle_or_grant,
        keyless_write_permitted,
    )

    # Same rule as ``create_measurement``: mirrors and deliberate keyless writes only.
    use_blind_pub = (
        cipher is None
        and not has_active_vault_bundle_or_grant(family_id)
        and (all(d.origin_id is not None for d in drafts) or keyless_write_permitted())
    )

    if use_blind_pub:
        # One batch per person: a person's graduation link opens only batches of their own.
        for person in dict.fromkeys(d.member_id for d in drafts):
            async with open_public_family_cipher(session, family_id, member_id=person) as pub_c:
                for m, d in zip(rows, drafts, strict=True):
                    if d.member_id == person:
                        write_measurement_value(
                            cast(FamilyCipher, pub_c), m, reading=d.reading, mode=write_mode
                        )
        session.add_all(rows)
        await session.flush()
        from sqlalchemy.orm.attributes import set_committed_value

        for m in rows:
            raw_cm = getattr(m, "_raw_custom_metric", None)
            if raw_cm:
                set_committed_value(m, "custom_metric", raw_cm)
        await mark_rollups_stale(
            session, family_id, since=min(_rollup_day(m.measured_at) for m in rows)
        )
    else:
        boundary = family_cipher_scope(session, family_id, principal, reason=reason, cipher=cipher)
        async with boundary as active:

            def _encrypt_all() -> None:
                for i, (m, d) in enumerate(zip(rows, drafts, strict=True)):
                    if i in in_place:
                        m.unit, m.original_unit = d.unit, d.original_unit
                        m.measured_at, m.total_day = d.measured_at, d.total_day
                        m.source, m.source_id, m.source_app = d.source, d.source_id, d.source_app
                        m.written_by_user_id = _writer_user_id(principal, None)
                        m.document_id = None
                    write_measurement_value(active, m, reading=d.reading, mode=write_mode)

            # AES-GCM releases the GIL — one thread hop for the whole loop keeps the
            # event loop responsive during a large device sync.
            await asyncio.to_thread(_encrypt_all)
            session.add_all(rows)
            await session.flush()
            # Maintain the affected days' rollups in the same boundary — a batch touches
            # few distinct (member, metric, custom, day) buckets even when it's large.
            await _refresh_rollups(
                session,
                family_id=family_id,
                cipher=active,
                keys={rollup_key(m) for m in rows} | left_keys,
                principal=principal,
            )
            await respell_reminders(session, active, rows)
            await session.flush()
            from sqlalchemy.orm.attributes import set_committed_value

            for m in rows:
                raw_cm = getattr(m, "_raw_custom_metric", None)
                if raw_cm:
                    set_committed_value(m, "custom_metric", raw_cm)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.measurement_create,
        family_id=family_id,
        details=AuditDetails(count=len(rows)),
    )
    return rows


async def create_dose(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    name: str,
    principal: Principal,
    amount: float | None = None,
    unit: str | None = None,
    kind: str = "other",
    notes: str | None = None,
    taken_at: datetime.datetime | None = None,
    source: ObservationSource = ObservationSource.manual,
) -> DoseLog:
    """Log an ad-hoc dose (insulin units, a painkiller, …). Extracted from the endpoint
    so worker-side callers (e.g. the demo seeder) share the one crypto definition —
    keeps using ``DoseLog.aad_context()``. The caller commits and publishes."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    dose = DoseLog(
        family_id=family_id,
        member_id=member_id,
        taken_at=taken_at or datetime.datetime.now(tz=datetime.UTC),
        kind=kind,
        source=source,
        payload_ciphertext=b"",
    )
    session.add(dose)
    await session.flush()
    async with open_family_cipher(session, family_id, principal, reason="log dose") as c:
        dose.payload_ciphertext = c.encrypt_str(
            json.dumps({"name": name, "amount": amount, "unit": unit, "notes": notes}),
            context=dose.aad_context("payload_ciphertext"),
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.dose_create,
        family_id=family_id,
        resource=str(dose.id),
    )
    return dose


async def create_annotation(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    metric_type: MetricType,
    at: datetime.datetime,
    note: str,
    principal: Principal,
    custom_metric: str | None = None,
) -> MeasurementAnnotation:
    """Add a dated note marker on a metric's chart. Extracted from the endpoint so
    worker-side callers (e.g. the demo seeder) share the one crypto definition — keeps
    using ``MeasurementAnnotation.aad_context()``. The caller commits and publishes."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    from app.security.tno_metadata import seal_custom_metric_with_cipher, show_custom_metric

    custom = custom_metric if metric_type == MetricType.other else None
    ann = MeasurementAnnotation(
        family_id=family_id,
        member_id=member_id,
        metric_type=metric_type,
        at=at,
        note_ciphertext=b"",
    )
    session.add(ann)
    await session.flush()
    async with open_family_cipher(session, family_id, principal, reason="add annotation") as c:
        ann.note_ciphertext = c.encrypt_str(note, context=ann.aad_context("note_ciphertext"))
        # On a tno_v3 vault the series name is blinded + encrypted, never stored in clear.
        seal_custom_metric_with_cipher(c, ann, custom)
        await session.flush()
    show_custom_metric(ann, custom)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.annotation_create,
        family_id=family_id,
        resource=str(ann.id),
    )
    return ann


def _decrypt_entered(
    cipher: FamilyCipher, measurement: Measurement | RowReading
) -> MeasurementValue:
    data = json.loads(
        cipher.decrypt_str(
            measurement.value_ciphertext, context=measurement.aad_context("value_ciphertext")
        )
    )
    if is_blinded(measurement.custom_metric) and "custom_metric" in data:
        raw_cm = str(data["custom_metric"])
        if isinstance(measurement, Measurement):
            measurement._raw_custom_metric = raw_cm  # type: ignore[attr-defined]
        else:
            object.__setattr__(measurement, "custom_metric", raw_cm)
    notes = (
        cipher.decrypt_str(
            measurement.notes_ciphertext, context=measurement.aad_context("notes_ciphertext")
        )
        if measurement.notes_ciphertext
        else None
    )
    return MeasurementValue(value=data["value"], value2=data.get("value2"), notes=notes)


def _derived_value(
    target: Measurement | MeasurementChunk | RowReading,
    value: float,
    value2: float | None,
    notes: str | None = None,
) -> MeasurementValue:
    canonical = derive_canonical(target, value, value2)
    return MeasurementValue(
        value,
        value2,
        notes,
        canonical.canonical_value,
        canonical.canonical_value2,
        canonical.canonical_unit,
        canonical.canonical_status,
        canonical.canonical_version,
    )


def decrypt_measurement(
    cipher: FamilyCipher, measurement: Measurement | RowReading
) -> MeasurementValue:
    try:
        entered = _decrypt_entered(cipher, measurement)
        return _derived_value(measurement, entered.value, entered.value2, entered.notes)
    except (InvalidTag, ValueError, KeyError, TypeError):
        logging.getLogger(__name__).error("measurement_data_unreadable row=%s", measurement.id)
        raise MeasurementDataUnreadable() from None


# --- Measurement chunks (packed device time-series days) ----------------------
#
# High-rate device/health_app readings older than the compaction watermark live as
# one immutable MeasurementChunk per (member, metric, custom, unit, source,
# source_id, UTC day) instead of per-reading rows.
# The read path merges both stores transparently; a reading is owned by exactly one
# store, and on an exact-timestamp collision the ROW wins (it is the newer, editable
# artifact — collisions mean an ingest path wrote into a chunked day and converge at
# the next compaction merge).


async def chunks_available(session: AsyncSession) -> bool:
    """Whether the chunk table exists — mirrors ``_rollups_available`` so harnesses
    (and half-migrated deployments) degrade to rows-only instead of failing reads."""

    def _check(sync_session: object) -> bool:
        return sa_inspect(sync_session.connection()).has_table(  # type: ignore[attr-defined]
            MeasurementChunk.__tablename__
        )

    return bool(await session.run_sync(_check))


def _utc_us(dt: datetime.datetime) -> int:
    """Epoch microseconds, treating naive datetimes as UTC (the SQLite test lane
    strips tzinfo from DateTime(timezone=True) columns). The one normalisation used
    for every cross-store sort/compare so naive rows and aware chunk samples mix."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.UTC)
    return round(dt.timestamp() * 1_000_000)


@dataclass
class ChunkReading:
    """One reading exploded from a chunk — duck-typed like ``Measurement`` for the
    read path (``_out()``, LTTB, sorting, ``rollup_key``). A plain dataclass, never
    an ORM instance: a fake ``Measurement`` would be one accidental ``session.add``
    away from being INSERTed with empty ciphertext."""

    id: uuid.UUID  # synthetic — see chunk_reading_id
    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None
    unit: str | None
    measured_at: datetime.datetime
    source: ObservationSource
    source_id: uuid.UUID | None
    source_app: str | None = None
    origin_id: None = None  # chunks never hold mirrors (excluded from compaction)
    original_unit: str | None = None
    document_id: None = None  # only device and health_app readings are packed


@dataclass(frozen=True, slots=True)
class RowReading:
    """A raw ``measurements`` row as the read path needs it — the same shape as
    :class:`ChunkReading`, so the merged stream is uniform and every downstream consumer
    duck-types one reading type.

    Deliberately NOT an ORM instance, for the same reason ``ChunkReading`` isn't: an
    accidental ``session.add`` of a fake ``Measurement`` would insert a row. Slotted and
    frozen, so 30k of them cost a fraction of 30k identity-mapped entities.

    Field order MUST match ``_ROW_COLUMNS`` — they are positionally constructed.
    """

    id: uuid.UUID
    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None
    unit: str | None
    measured_at: datetime.datetime
    source: ObservationSource
    source_id: uuid.UUID | None
    source_app: str | None
    origin_id: uuid.UUID | None
    notes_ciphertext: bytes | None
    value_ciphertext: bytes
    original_unit: str | None
    document_id: uuid.UUID | None
    left_at: datetime.datetime | None = None

    @property
    def copied(self) -> bool:
        return self.origin_id is not None or self.left_at is not None

    def aad_context(self, column: str) -> bytes:
        # Byte-identical to Measurement.aad_context — the AAD binds ciphertext to the
        # row id, so this MUST stay in lockstep with the model or decryption fails.
        return field_aad("measurement", self.id, column)


# Positional, and in RowReading's field order — the two are constructed together.
_ROW_COLUMNS = (
    Measurement.id,
    Measurement.member_id,
    Measurement.metric_type,
    Measurement.custom_metric,
    Measurement.unit,
    Measurement.measured_at,
    Measurement.source,
    Measurement.source_id,
    Measurement.source_app,
    Measurement.origin_id,
    Measurement.notes_ciphertext,
    Measurement.value_ciphertext,
    Measurement.original_unit,
    Measurement.document_id,
    Measurement.left_at,
)


def chunk_reading_id(chunk_id: uuid.UUID, index: int) -> uuid.UUID:
    """Deterministic, resolvable synthetic id for sample ``index`` of a chunk:
    the chunk id's first 12 bytes + a 4-byte big-endian index. UUID-shaped (the
    response schema requires ``format: uuid``), unique per response, and the prefix
    lets PATCH/DELETE find the owning chunk with one PK range probe. Chunk rewrites
    mint a NEW chunk id, so a stale synthetic id resolves to nothing (404 → the
    client refetches) instead of ever mis-targeting a shifted sample."""
    return uuid.UUID(bytes=chunk_id.bytes[:12] + index.to_bytes(4, "big"))


def _chunk_locator(reading_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID, int]:
    """Invert ``chunk_reading_id``: the PK range [lo, hi] holding the owning chunk
    (uuid ordering is bytewise on Postgres and hex-lexicographic — equivalently
    bytewise — on the SQLite lane) plus the sample index."""
    prefix = reading_id.bytes[:12]
    index = int.from_bytes(reading_id.bytes[12:], "big")
    return (
        uuid.UUID(bytes=prefix + b"\x00\x00\x00\x00"),
        uuid.UUID(bytes=prefix + b"\xff\xff\xff\xff"),
        index,
    )


def decode_chunk(cipher: FamilyCipher, chunk: MeasurementChunk) -> list[ChunkSample]:
    """Shared fail-closed boundary for v1/v2 reads, exports and chunk mutations."""
    try:
        plaintext = cipher.decrypt(
            chunk.payload_ciphertext, context=chunk.aad_context("payload_ciphertext")
        )
        samples = unpack_samples(
            plaintext, expected_count=chunk.count, legacy_original_unit=chunk.original_unit
        )
        return [
            replace(
                s,
                original_unit=measurement_units.measurement_original_unit(
                    chunk.metric_type, chunk.unit, s.original_unit
                ),
            )
            for s in samples
        ]
    except (ChunkCodecError, InvalidTag, ValueError):
        logging.getLogger(__name__).error("measurement_data_unreadable chunk=%s", chunk.id)
        raise MeasurementDataUnreadable() from None


def _measurement_chunk_sample(cipher: FamilyCipher, row: Measurement | RowReading) -> ChunkSample:
    reading = _decrypt_entered(cipher, row)
    at = row.measured_at
    if at.tzinfo is None:
        at = at.replace(tzinfo=datetime.UTC)
    sample_cm: str | None = None
    if is_blinded(row.custom_metric):
        sample_cm = getattr(row, "_raw_custom_metric", None)
    return ChunkSample(
        at,
        reading.value,
        reading.value2,
        measurement_units.measurement_original_unit(row.metric_type, row.unit, row.original_unit),
        sample_cm,
    )


def explode_chunk(
    cipher: FamilyCipher, chunk: MeasurementChunk
) -> list[tuple[ChunkReading, MeasurementValue]]:
    """Decrypt + unpack one chunk (payload must be loaded — query with ``undefer``)
    into readings. Sync (call inside the read path's thread hop)."""
    return [
        (
            ChunkReading(
                id=chunk_reading_id(chunk.id, i),
                member_id=chunk.member_id,
                metric_type=chunk.metric_type,
                custom_metric=s.custom_metric or chunk.custom_metric,
                unit=chunk.unit,
                measured_at=s.measured_at,
                source=chunk.source,
                source_id=chunk.source_id,
                source_app=chunk.source_app,
                original_unit=s.original_unit,
            ),
            _derived_value(chunk, s.value, s.value2),
        )
        for i, s in enumerate(decode_chunk(cipher, chunk))
    ]


def _readable_chunks(
    cipher: FamilyCipher, chunks: list[MeasurementChunk]
) -> dict[uuid.UUID, list[ChunkSample]]:
    """The samples of every packed day that can be read, by chunk id."""
    found: dict[uuid.UUID, list[ChunkSample]] = {}
    for chunk in chunks:
        try:
            found[chunk.id] = decode_chunk(cipher, chunk)
        except MeasurementDataUnreadable:
            continue
    return found


def _custom_metric_tokens(
    cipher: FamilyCipher | None, custom_metric: str, *, include_blind_placeholder: bool = True
) -> list[str]:
    from app.security.tno_metadata import candidate_index_tokens, is_blinded

    if is_blinded(custom_metric) or cipher is None or not cipher.strict_versioned:
        return [custom_metric]
    tokens = candidate_index_tokens(cipher, "custom_metric", custom_metric)
    if include_blind_placeholder and "h1:v3blind" not in tokens:
        tokens.append("h1:v3blind")
    return tokens


def stored_custom_name(m: Measurement) -> str:
    """The series name of a row that was decrypted, never its blind index."""
    return getattr(m, "_raw_custom_metric", None) or m.custom_metric or ""


def _one_spelling(rows: list[Measurement], sent: str, resolved: str) -> list[Measurement]:
    """The rows a typed name replaces (see ``find_overwrite_measurements``)."""
    exact = [m for m in rows if stored_custom_name(m) == sent]
    if exact:
        return exact
    key = _custom_key(sent)
    variants = [
        m for m in rows if m.source in _TYPED_SOURCES and _custom_key(stored_custom_name(m)) == key
    ]
    names = {stored_custom_name(m) for m in variants}
    name = resolved if resolved in names else min(names, default=resolved)
    return [m for m in variants if stored_custom_name(m) == name]


def _same_time_or_total(
    measured_at: datetime.datetime, total_day: datetime.date | None
) -> ColumnElement[bool]:
    """The stored reading an ``overwrite`` replaces: the one at its instant, or for a day's
    running total the one of its day, whenever that was sent. Never another day's total: noon on
    two dates is one instant in zones 24 hours apart."""
    same_time = Measurement.measured_at == measured_at
    if total_day is None:
        return same_time
    return or_(Measurement.total_day == total_day, and_(same_time, Measurement.total_day.is_(None)))


@dataclass(frozen=True)
class Overwrite:
    """One ``overwrite=True`` reading, as ``find_overwrite_measurements`` looks it up.

    ``typed_name`` is a typed name (``_folds_custom_name``) as sent, when ``custom_metric`` is the
    spelling it resolved to. Without ``writer_source`` a reading of any writer matches."""

    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None
    measured_at: datetime.datetime
    writer_source: ObservationSource | None = None
    source_app: str | None = None
    typed_name: str | None = None
    total_day: datetime.date | None = None

    @property
    def series(self) -> str | None:
        return self.custom_metric if self.metric_type == MetricType.other else None

    def at_its_time(self, row: Measurement) -> bool:
        """``_same_time_or_total`` and the writer, for a row already read."""
        if self.writer_source is not None and (
            measurement_writer_source(row.source) != self.writer_source
            or row.source_app != self.source_app
        ):
            return False
        same_time = _utc_us(row.measured_at) == _utc_us(self.measured_at)
        if self.total_day is None:
            return same_time
        return row.total_day == self.total_day or (same_time and row.total_day is None)


async def find_overwrite_measurements(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    overwrites: Sequence[Overwrite],
    principal: Principal | None = None,
) -> list[list[Measurement]]:
    """The existing raw ``Measurement`` rows each ``overwrite=True`` write replaces, in one query
    per person and metric, resolving blinded ``tno_v3`` and ``h1:v3blind`` ``custom_metric`` rows
    safely.

    A custom series on a ``tno_v3`` family is stored under a keyed blind index, so matching it
    needs the family's keys: without them this raises the 428 the boundary raises (it never
    answers "nothing to replace", which would file a duplicate beside the old reading).

    A reading under the exact name sent (``typed_name``) wins. Otherwise another spelling
    matches too, but only a reading that was itself typed: folding a name must never delete a
    device's reading. A name that kept its own spelling matches only itself. The rows returned
    for one write all carry ONE spelling (``stored_custom_name``).

    On a ``tno_v3`` family the name is only in the ciphertext, so a row whose name can't be read
    may be another series: it is not returned, and the upload is stored beside it. Every other match
    is known from plain columns and is replaced whether or not its value can be read."""
    from app.security.tno_metadata import is_blinded, open_tno_grant_cipher

    groups: dict[tuple[uuid.UUID, MetricType], list[Overwrite]] = {}
    for o in overwrites:
        groups.setdefault((o.member_id, o.metric_type), []).append(o)
    stored: dict[tuple[uuid.UUID, MetricType, int | datetime.date], list[Measurement]] = {}
    for (member_id, metric), group in groups.items():
        rows = await session.scalars(
            select(Measurement).where(
                Measurement.family_id == family_id,
                Measurement.member_id == member_id,
                Measurement.metric_type == metric,
                or_(
                    Measurement.measured_at.in_({o.measured_at for o in group}),
                    Measurement.total_day.in_({o.total_day for o in group} - {None}),
                ),
            )
        )
        for row in rows:
            stored.setdefault((member_id, metric, _utc_us(row.measured_at)), []).append(row)
            if row.total_day is not None:
                stored.setdefault((member_id, metric, row.total_day), []).append(row)

    tc: FamilyCipher | None = None
    if any(o.series is not None and not is_blinded(o.series) for o in overwrites):
        # The writer's own principal names the key_unwrap audit row (the request's bearer is
        # not the actor of a write-only token or a worker).
        tc = await open_tno_grant_cipher(session, family_id, principal)
    try:
        read: set[uuid.UUID] = set()
        found: list[list[Measurement]] = []
        for o in overwrites:
            near = stored.get((o.member_id, o.metric_type, _utc_us(o.measured_at)), [])
            if o.total_day is not None:
                near = near + stored.get((o.member_id, o.metric_type, o.total_day), [])
            candidates = [m for m in dict.fromkeys(near) if o.at_its_time(m)]
            if o.series is None:
                found.append([m for m in candidates if m.custom_metric is None])
                continue
            candidates = [m for m in candidates if m.custom_metric is not None]
            sent = o.typed_name.strip() if o.typed_name else o.series
            cipher = tc if not is_blinded(o.series) else None
            if cipher is not None:
                if sent == o.series:
                    tokens = _custom_metric_tokens(cipher, o.series, include_blind_placeholder=True)
                    candidates = [m for m in candidates if m.custom_metric in tokens]
                for m in candidates:
                    if m.id not in read:
                        read.add(m.id)
                        # The name may have been read before the rest failed.
                        with contextlib.suppress(MeasurementDataUnreadable):
                            decrypt_measurement(cipher, m)
            if sent != o.series:
                found.append(_one_spelling(candidates, sent, o.series))
            elif cipher is None:
                found.append([m for m in candidates if m.custom_metric == o.series])
            else:
                found.append([m for m in candidates if stored_custom_name(m) == o.series])
        return found
    finally:
        if tc is not None:
            tc.close()


def _series_key(
    r: MeasurementDraft | Measurement | MeasurementChunk, custom_metric: str | None
) -> tuple[Any, ...]:
    """One writer's series. ``custom_metric`` is the name itself, never its blind index."""
    writer = measurement_writer_source(r.source)
    return (r.member_id, r.metric_type, custom_metric, writer, r.source_app)


async def stored_already(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    drafts: list[MeasurementDraft],
    principal: Principal,
) -> list[bool]:
    """For each draft, whether its reading is stored: what an ``overwrite`` would replace, in raw
    rows (copies from another unit too) and packed days. Needs the family's keys.

    A stored row without a writer (it came from an archive) is stamped with this login, so that
    its later uploads without keys find it (``find_keyless_duplicate``)."""

    def matches(d: MeasurementDraft) -> set[tuple[Any, ...]]:
        """The keys of the readings that are this one, as in ``_same_time_or_total``."""
        series = _series_key(d, d.custom_metric if d.metric_type == MetricType.other else None)
        at = _utc_us(d.measured_at)
        if d.total_day is None:
            return {(*series, at, False), (*series, at, True)}
        return {(*series, at, False), (*series, d.total_day)}

    # Held to the commit: a pack in between would move a reading out of sight.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    login = _writer_user_id(principal, None)
    known: set[tuple[Any, ...]] = set()
    groups: dict[tuple[uuid.UUID, MetricType], list[MeasurementDraft]] = {}
    for d in drafts:
        groups.setdefault((d.member_id, d.metric_type), []).append(d)
    async with open_family_cipher(
        session, family_id, principal, reason="find stored measurements"
    ) as cipher:
        for (member_id, metric), group in groups.items():
            wanted = {key for d in group for key in matches(d)}
            rows = await session.scalars(
                select(Measurement).where(
                    Measurement.family_id == family_id,
                    Measurement.member_id == member_id,
                    Measurement.metric_type == metric,
                    or_(
                        Measurement.measured_at.in_({d.measured_at for d in group}),
                        Measurement.total_day.in_({d.total_day for d in group} - {None}),
                    ),
                )
            )
            for row in rows:
                if row.custom_metric is not None:
                    # A row whose name can't be read may be another series: it matches nothing.
                    with contextlib.suppress(MeasurementDataUnreadable):
                        decrypt_measurement(cipher, row)
                series = _series_key(row, stored_custom_name(row) or None)
                keys = {(*series, _utc_us(row.measured_at), row.total_day is not None)}
                if row.total_day is not None:
                    keys.add((*series, row.total_day))
                known |= keys
                if row.written_by_user_id is None and not wanted.isdisjoint(keys):
                    row.written_by_user_id = login
        slots = {
            (d.member_id, d.metric_type, _rollup_day(d.measured_at))
            for d in drafts
            if known.isdisjoint(matches(d))
        }
        if slots and await chunks_available(session):
            chunks = list(
                await session.scalars(
                    select(MeasurementChunk)
                    .where(
                        MeasurementChunk.family_id == family_id,
                        tuple_(
                            MeasurementChunk.member_id,
                            MeasurementChunk.metric_type,
                            MeasurementChunk.day,
                        ).in_(slots),
                    )
                    .options(undefer(MeasurementChunk.payload_ciphertext))
                )
            )
            samples = await asyncio.to_thread(_readable_chunks, cipher, chunks)
            for chunk in chunks:
                for cr in samples.get(chunk.id, ()):
                    series = _series_key(chunk, cr.custom_metric or chunk.custom_metric)
                    known.add((*series, _utc_us(cr.measured_at), False))
    return [not known.isdisjoint(matches(d)) for d in drafts]


async def find_held_copies(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    items: list[tuple[list[Measurement], MeasurementDraft]],
    principal: Principal,
) -> list[Measurement | None]:
    """For each overwrite draft and the rows it matches: the copy, mirrored from another unit,
    that already holds the incoming reading, or None when the overwrite must go ahead.

    Replacing such a copy with a reading of this unit would mirror it back beside the original.
    It counts only when that copy, of the same writer's reading and with equal values, is the
    draft's one match, and no other draft matches it: several drafts for one copy would let a
    caller that may only write test guesses of the stored value. It is stamped with the login
    that sent the reading, so that login's later keyless re-import finds it
    (``find_keyless_duplicate``)."""
    # A copy left behind has no original, so it is never the held one.
    items = [([m for m in matches if m.left_at is None], d) for matches, d in items]
    claims = Counter(m.id for matches, _ in items for m in matches)
    comparable = [
        len(matches) == 1
        and claims[matches[0].id] == 1
        and matches[0].origin_id is not None
        and measurement_writer_source(matches[0].source) == measurement_writer_source(d.source)
        and matches[0].source_app == d.source_app
        for matches, d in items
    ]
    held: list[Measurement | None] = [None] * len(items)
    if not any(comparable):
        return held

    def _compare(cipher: FamilyCipher) -> None:
        for i, (matches, d) in enumerate(items):
            if not comparable[i]:
                continue
            [m] = matches
            unit, _ = measurement_units.measurement_storage_unit(d.metric_type, d.unit)
            try:
                v = decrypt_measurement(cipher, m)
            except MeasurementDataUnreadable:
                continue  # the overwrite replaces a damaged copy
            if (v.value, v.value2, m.unit) == (
                d.reading.value,
                d.reading.value2,
                unit,
            ) and (d.reading.notes or None) in (None, v.notes):
                held[i] = m
                # The answer shows the reading as sent, never the stored note.
                d.reading.canonical_value = v.canonical_value
                d.reading.canonical_value2 = v.canonical_value2
                d.reading.canonical_unit = v.canonical_unit
                d.reading.canonical_status = v.canonical_status
                d.reading.canonical_version = v.canonical_version

    async with open_family_cipher(
        session, family_id, principal, reason="compare mirrored measurements"
    ) as cipher:
        await asyncio.to_thread(_compare, cipher)
    from sqlalchemy.orm.attributes import set_committed_value

    for m in held:
        if m is not None:
            m.written_by_user_id = _writer_user_id(principal, None)
            if raw_cm := getattr(m, "_raw_custom_metric", None):
                set_committed_value(m, "custom_metric", raw_cm)
    return held


def _writer_user_id(principal: Principal, origin_id: uuid.UUID | None) -> uuid.UUID | None:
    """The login a primary reading is stamped with (``Measurement.written_by_user_id``)."""
    if origin_id is not None or principal.actor_type is not ActorType.user:
        return None
    try:
        return uuid.UUID(principal.actor_id)
    except ValueError:
        return None


def measurement_writer_source(source: ObservationSource) -> ObservationSource:
    """Phone routes share a writer family; source_app still distinguishes their apps."""
    return ObservationSource.device if source == ObservationSource.health_app else source


async def lacks_keys_to_replace(session: AsyncSession, family_id: uuid.UUID) -> bool:
    """True when this request (or job) holds no usable keys for the family.

    Such a caller — the background-write marker, a write-only token, a worker, or simply no
    grant for THIS family — may only add through the one-way path: it must never delete or
    replace a stored reading."""
    from app.security.grant_context import has_active_vault_bundle_or_grant

    return not has_active_vault_bundle_or_grant(family_id)


async def require_keys_to_replace(session: AsyncSession, family_id: uuid.UUID) -> None:
    """Refuse a write that would delete or replace stored readings without this family's keys
    (428 ``vault_locked``); see ``lacks_keys_to_replace``."""
    from app.security.grant_context import vault_locked_exception

    if await lacks_keys_to_replace(session, family_id):
        raise vault_locked_exception(family_id=family_id)


async def find_keyless_duplicate(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    draft: MeasurementDraft,
    writer_user_id: uuid.UUID,
) -> uuid.UUID | None:
    """Tier-0 match for a keyless ``overwrite`` draft, which degrades to add-only with dedup.

    Matches what the keyed overwrite would replace — same person, metric, instant (or day, for a
    day's running total), writer source
    family and ``source_app`` — on columns readable without keys, and only a reading the calling
    login itself wrote (``written_by_user_id``, stamped by the server from the authenticated
    principal), or the mirrored copy of one. ``source`` and ``source_app`` come from the request
    body, so on their own they let a write-only caller probe (person, metric, instant, guessed
    app) for other writers' readings and learn their row ids; the login binding is what a caller
    cannot forge. A reading written before an earlier migration has no writer and is never
    matched: its re-post is added once, and the next keyed overwrite collapses the pair.
    Readings still waiting in an un-folded ``vault_batches`` batch are ordinary rows here, so
    they match too. A custom series (``metric_type=other``) cannot be matched: its stored name
    is a keyed blind index (or the ``h1:v3blind`` placeholder). Adding would file a duplicate on
    every re-post and skipping could drop a different series that shares the instant, so it
    raises 428 ``vault_locked`` (as before): the phone keeps it for a keyed sync. Packed chunks
    are not consulted (their samples need keys); ``read_series`` lets a row win an exact-instant
    collision with a chunk sample, so a re-sent old reading does not show twice."""
    if draft.metric_type == MetricType.other:
        from app.security.grant_context import vault_locked_exception

        raise vault_locked_exception(family_id=family_id)
    stmt = select(Measurement.id).where(
        Measurement.family_id == family_id,
        Measurement.member_id == draft.member_id,
        Measurement.metric_type == draft.metric_type,
        Measurement.custom_metric.is_(None),
        _same_time_or_total(draft.measured_at, draft.total_day),
    )
    # Same login only — the binding a caller cannot forge — then the same writer source family
    # and app. A missing source_app matches a missing one (SQL equality never matches NULL,
    # which would file a duplicate on every re-post).
    writer = measurement_writer_source(draft.source)
    # A mirrored copy carries no writer of its own; its original does.
    original = aliased(Measurement)
    stmt = stmt.where(
        or_(
            Measurement.written_by_user_id == writer_user_id,
            select(original.id)
            .where(
                original.id == Measurement.origin_id,
                original.written_by_user_id == writer_user_id,
            )
            .exists(),
        ),
        Measurement.source.in_((ObservationSource.device, ObservationSource.health_app))
        if writer == ObservationSource.device
        else Measurement.source == writer,
        Measurement.source_app == draft.source_app
        if draft.source_app is not None
        else Measurement.source_app.is_(None),
    )
    return await session.scalar(stmt.limit(1))


@asynccontextmanager
async def overwrite_chunk_readings(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    drafts: list[MeasurementDraft],
    overwrites: list[bool],
    raw_overwrites: list[MeasurementDraft],
    replaced: list[Measurement],
    held: Iterable[MeasurementDraft] = (),
    principal: Principal,
) -> AsyncIterator[FamilyCipher | None]:
    """Apply same-writer (source family + origin) overwrite to raw and packed samples.
    Query only the overwrite members/metrics/UTC days, never history; refresh any
    touched days not covered by the caller's inserted drafts. ``held`` drafts are not inserted
    (``find_held_copies``), but still replace this unit's own packed sample when it differs.

    ``replaced`` are the raw rows to delete: the ones the caller matched under the family's locks
    AND checked (``unwritable_copies``). They are never
    looked up again here, or a delete could reach a row nobody authorised and
    cascade into another unit.

    A packed day that can't be read is never rewritten: the uploads are stored beside it."""
    from app.services.measurement_compaction import _cutoffs

    replacing = [d for d, overwrite in zip(drafts, overwrites, strict=True) if overwrite]
    held = list(held)

    def _draft_key(d: MeasurementDraft) -> tuple[Any, ...]:
        return (
            d.member_id,
            d.metric_type,
            d.custom_metric if d.metric_type == MetricType.other else None,
            _utc_us(d.measured_at),
            measurement_writer_source(d.source),
            d.source_app,
        )

    held_values = {
        _draft_key(d): (
            d.reading.value,
            d.reading.value2,
            measurement_units.measurement_storage_unit(d.metric_type, d.unit)[0],
        )
        for d in held
    }
    replacing += held
    targets = {_draft_key(d) for d in replacing}

    def _replaces(chunk: MeasurementChunk, cr: ChunkSample) -> bool:
        key = (
            chunk.member_id,
            chunk.metric_type,
            cr.custom_metric or chunk.custom_metric,
            _utc_us(cr.measured_at),
            measurement_writer_source(chunk.source),
            chunk.source_app,
        )
        # An equal sample beside a kept copy stays: it outlives the other unit's original.
        return key in targets and held_values.get(key) != (cr.value, cr.value2, chunk.unit)

    if targets or raw_overwrites:
        # Every caller, not only the batch endpoint: no chunk or row replacement without keys.
        await require_keys_to_replace(session, family_id)
    # Compaction holds crypto before row locks through commit: an old overwrite
    # must lock before even a negative probe, or DELETE can wait for a pack and
    # miss its new chunk. Not gated on this process's compaction mode: the mode is
    # per process (the CLI can pack while the API reads "off") and a pack can
    # outlive a mode flip. Recent overwrites lock only on a positive probe, still
    # before DELETE so the acquire cannot deadlock with DEK rotation.
    watermark, _ = _cutoffs(datetime.datetime.now(tz=datetime.UTC))
    watermark_us = _utc_us(watermark)
    lock_before_probe = any(_utc_us(d.measured_at) < watermark_us for d in raw_overwrites)
    if lock_before_probe:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    stmt = None
    if targets and await chunks_available(session):
        slots = {(d.member_id, d.metric_type, _rollup_day(d.measured_at)) for d in replacing}
        stmt = select(MeasurementChunk).where(
            MeasurementChunk.family_id == family_id,
            tuple_(
                MeasurementChunk.member_id, MeasurementChunk.metric_type, MeasurementChunk.day
            ).in_(slots),
        )
        if (await session.execute(stmt.limit(1))).first():
            if not lock_before_probe:
                await acquire_family_crypto_lock(session, family_id, blocking=True)
        else:
            stmt = None
    await lock_rollup_families(session, [family_id])
    if replaced:
        ids = [r.id for r in replaced]
        await retire_sealed_series(
            session, family_id, [(r.member_id, r.metric_type, r.measured_at) for r in replaced]
        )
        await retire_sealed_mirror_series(session, ids)
        await session.execute(delete(Measurement).where(Measurement.id.in_(ids)))
    if stmt is None:
        yield None
        return
    from app.security.tno_metadata import blind_if_strict

    async with open_family_cipher(
        session, family_id, principal, reason="record measurements"
    ) as cipher:
        # Re-query after taking the lock: a compaction/coalesce may have replaced
        # the chunks discovered by the Tier-0 probe while we waited.
        chunks = list(
            await session.scalars(stmt.options(undefer(MeasurementChunk.payload_ciphertext)))
        )
        pairs = await asyncio.to_thread(_readable_chunks, cipher, chunks)
        touched: set[RollupKey] = set()
        for chunk in chunks:
            if chunk.id not in pairs:
                continue
            for cr in pairs[chunk.id]:
                if _replaces(chunk, cr):
                    touched.add(
                        (chunk.member_id, chunk.metric_type, chunk.custom_metric, chunk.day)
                    )
            remaining = [cr for cr in pairs[chunk.id] if not _replaces(chunk, cr)]
            if len(remaining) != chunk.count:
                await retire_sealed_series(
                    session, family_id, [(chunk.member_id, chunk.metric_type, chunk.start_at)]
                )
                await rewrite_chunk(session, cipher=cipher, chunk=chunk, samples=remaining)
        await session.flush()
        yield cipher
        inserted_days = {
            (
                d.member_id,
                d.metric_type,
                blind_if_strict(cipher, "custom_metric", d.custom_metric)
                if d.metric_type == MetricType.other and d.custom_metric
                else None,
                _rollup_day(d.measured_at),
            )
            for d in drafts
        }
        await _refresh_rollups(
            session,
            family_id=family_id,
            cipher=cipher,
            keys=touched - inserted_days,
            principal=principal,
        )


async def rewrite_chunk(
    session: AsyncSession,
    *,
    cipher: FamilyCipher,
    chunk: MeasurementChunk,
    samples: list[ChunkSample],
) -> MeasurementChunk | None:
    """Replace an immutable chunk row with a new one holding ``samples`` (empty →
    the chunk is simply deleted). The new row gets a fresh id, hence fresh AAD —
    stale synthetic reading-ids fail safe. Caller owns rollup recompute + commit."""
    from app.security.boundary import validate_family_cipher

    validate_family_cipher(session, chunk.family_id, cipher)
    await session.delete(chunk)
    if not samples:
        return None
    ordered = sorted(samples, key=lambda s: _utc_us(s.measured_at))
    new = MeasurementChunk(
        id=uuid.uuid4(),  # pre-assigned so aad_context() needs no flush
        family_id=chunk.family_id,
        member_id=chunk.member_id,
        metric_type=chunk.metric_type,
        custom_metric=chunk.custom_metric,
        unit=chunk.unit,
        original_unit=chunk.original_unit,
        source=chunk.source,
        source_id=chunk.source_id,
        source_app=chunk.source_app,
        day=chunk.day,
        start_at=ordered[0].measured_at,
        end_at=ordered[-1].measured_at,
        count=len(ordered),
        payload_ciphertext=b"",
    )
    write_measurement_value(cipher, new, samples=ordered, mode="preserve")
    session.add(new)
    return new


async def delete_source_chunks(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    source: ObservationSource,
    source_id: uuid.UUID | None = None,
) -> int:
    """Delete a member's packed chunks from one source — the chunk half of the
    bulk delete-by-source endpoint (Android's "resync from scratch"). Tier-0 only,
    no decryption. When ``source_id`` is given, scope to that registered source so a
    re-import of synced data doesn't drop file-import chunks. Caller recomputes rollups
    (capture ``affected_rollup_keys`` BEFORE calling) and commits."""
    if not await chunks_available(session):
        return 0
    stmt = MeasurementChunk.__table__.delete().where(
        MeasurementChunk.family_id == family_id,
        MeasurementChunk.member_id == member_id,
        MeasurementChunk.source == source,
    )
    if source_id is not None:
        stmt = stmt.where(MeasurementChunk.source_id == source_id)
    result = await session.execute(stmt)
    return int(result.rowcount or 0)


async def find_chunk_for_reading(
    session: AsyncSession, family_id: uuid.UUID, reading_id: uuid.UUID
) -> tuple[MeasurementChunk, int] | None:
    """Resolve a synthetic reading id to its owning chunk + sample index, or None.
    Family-checked (the standard path-IDOR guard); loads the payload for rewrite."""
    if not await chunks_available(session):
        return None
    lo, hi, index = _chunk_locator(reading_id)
    chunks = list(
        (
            await session.execute(
                select(MeasurementChunk)
                .where(
                    MeasurementChunk.family_id == family_id,
                    MeasurementChunk.id >= lo,
                    MeasurementChunk.id <= hi,
                )
                .options(undefer(MeasurementChunk.payload_ciphertext))
            )
        ).scalars()
    )
    for chunk in chunks:
        if index < chunk.count and chunk_reading_id(chunk.id, index) == reading_id:
            return chunk, index
    return None


def _dedup_key(
    member_id: uuid.UUID,
    metric_type: MetricType,
    custom_metric: str | None,
    unit: str | None,
    source: ObservationSource,
    source_id: uuid.UUID | None,
    source_app: str | None,
    measured_at: datetime.datetime,
) -> tuple[
    uuid.UUID,
    MetricType,
    str | None,
    str | None,
    ObservationSource,
    uuid.UUID | None,
    str | None,
    int,
]:
    """One row/chunk atom: compaction provenance identity plus exact UTC instant."""
    return (
        member_id,
        metric_type,
        custom_metric,
        unit,
        source,
        source_id,
        source_app,
        _utc_us(measured_at),
    )


async def delete_chunk_reading(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    chunk: MeasurementChunk,
    index: int,
    principal: Principal,
) -> None:
    """Erase one reading that lives inside a chunk: rewrite the chunk without the
    sample (a new immutable row; the last sample deletes the chunk outright) and
    recompute the day's rollup from the merged view. Takes the family crypto lock
    (blocking — waits out a compaction group txn briefly). Caller audits/commits."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await session.refresh(chunk, ["payload_ciphertext"])
    await lock_rollup_families(session, [family_id])
    async with open_family_cipher(
        session, family_id, principal, reason="delete packed measurement"
    ) as cipher:
        samples = decode_chunk(cipher, chunk)
        remaining = [s for i, s in enumerate(samples) if i != index]
        await rewrite_chunk(session, cipher=cipher, chunk=chunk, samples=remaining)
        await session.flush()
        await retire_sealed_series(
            session, family_id, [(chunk.member_id, chunk.metric_type, chunk.start_at)]
        )
        await _refresh_rollups(
            session,
            family_id=family_id,
            cipher=cipher,
            keys={(chunk.member_id, chunk.metric_type, chunk.custom_metric, chunk.day)},
            principal=principal,
        )


async def extract_chunk_reading(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    chunk: MeasurementChunk,
    index: int,
    updates: dict,
    principal: Principal,
) -> tuple[Measurement, MeasurementValue]:
    """Edit one reading that lives inside a chunk: remove the sample from the chunk
    (rewrite) and re-create it as an ordinary editable ``Measurement`` row carrying
    the edits — an edited reading has proven it needs row affordances; the compactor
    may re-pack it after the next watermark pass (a noted extract stays a row).
    Recomputes BOTH affected day buckets when the edit moves ``measured_at`` across
    days. One boundary open. Caller audits/commits."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await session.refresh(chunk, ["payload_ciphertext"])
    await lock_rollup_families(session, [family_id])
    async with open_family_cipher(
        session, family_id, principal, reason="edit packed measurement"
    ) as cipher:
        samples = decode_chunk(cipher, chunk)
        sample_value = sample_reading = samples[index]
        remaining = [s for i, s in enumerate(samples) if i != index]
        if "value" in updates and updates["value"] is None:
            from fastapi import HTTPException

            raise HTTPException(422, "value cannot be null")
        reading = MeasurementValue(
            value=updates.get("value", sample_value.value),
            value2=updates.get("value2", sample_value.value2),
            notes=updates.get("notes"),
        )
        measurement = Measurement(
            id=uuid.uuid4(),  # pre-assigned so aad_context() needs no flush
            family_id=family_id,
            member_id=chunk.member_id,
            metric_type=chunk.metric_type,
            custom_metric=chunk.custom_metric,
            unit=updates.get("unit", chunk.unit),
            original_unit=sample_reading.original_unit
            if updates.get("unit", chunk.unit) == chunk.unit
            else None,
            measured_at=updates.get("measured_at") or sample_reading.measured_at,
            source=chunk.source,
            source_id=chunk.source_id,
            source_app=chunk.source_app,
            value_ciphertext=b"",
        )
        if sample_reading.custom_metric is not None:
            measurement._raw_custom_metric = sample_reading.custom_metric  # type: ignore[attr-defined]
        write_mode: Literal["interactive", "ingest"] = (
            "ingest" if updates.get("unit", chunk.unit) == chunk.unit else "interactive"
        )
        write_measurement_value(cipher, measurement, reading=reading, mode=write_mode)
        if updates.get("unit", chunk.unit) == chunk.unit:
            measurement.original_unit = sample_reading.original_unit
        await rewrite_chunk(session, cipher=cipher, chunk=chunk, samples=remaining)
        session.add(measurement)
        await session.flush()
        await retire_sealed_series(
            session,
            family_id,
            [
                (
                    chunk.member_id,
                    chunk.metric_type,
                    # A stored chunk window is naive on SQLite; a decoded sample is aware.
                    min(chunk.start_at, measurement.measured_at, key=_utc_us),
                )
            ],
        )
        await _refresh_rollups(
            session,
            family_id=family_id,
            cipher=cipher,
            keys={
                (chunk.member_id, chunk.metric_type, chunk.custom_metric, chunk.day),
                rollup_key(measurement),
            },
            principal=principal,
        )
        raw_cm = getattr(measurement, "_raw_custom_metric", None)
        if raw_cm:
            from sqlalchemy.orm.attributes import set_committed_value

            await session.flush()
            set_committed_value(measurement, "custom_metric", raw_cm)
    return measurement, reading


@dataclass
class SeriesResult:
    """Merged rows + exploded chunk readings, ascending by time."""

    items: list[tuple[Measurement | ChunkReading, MeasurementValue]]
    exploded_truncated: int = 0  # samples dropped (oldest-first) by the explode cap


def _chunk_stmt(
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    metric_type: MetricType | None,
    custom_metric: str | None,
    start: datetime.datetime | None,
    end: datetime.datetime | None,
    cipher: FamilyCipher | None = None,
):
    stmt = select(MeasurementChunk).where(MeasurementChunk.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(MeasurementChunk.member_id == member_id)
    if metric_type is not None:
        stmt = stmt.where(MeasurementChunk.metric_type == metric_type)
    if custom_metric is not None:
        tokens = _custom_metric_tokens(cipher, custom_metric, include_blind_placeholder=False)
        if len(tokens) == 1:
            stmt = stmt.where(MeasurementChunk.custom_metric == tokens[0])
        else:
            stmt = stmt.where(MeasurementChunk.custom_metric.in_(tokens))
    # Overlap test on the Tier-0 window columns; sample-granularity filtering
    # happens after decryption with the same half-open bounds the row query uses.
    if start is not None:
        stmt = stmt.where(MeasurementChunk.end_at >= start)
    if end is not None:
        stmt = stmt.where(MeasurementChunk.start_at < end)
    return stmt


class MeasurementReadTooLarge(RuntimeError):
    """The conservative decrypt-candidate budget was exceeded (raw reads answer
    422 ``raw_window_too_large``; summaries keep ``measurement_summary_too_large``)."""


def listed_once(*, own_only: bool = False) -> ColumnElement[bool]:
    """Leaves out a copy from another unit when this unit already lists the same phone or device
    reading. Every query that lists or counts ``Measurement`` rows for a person applies it.

    The unit's own reading wins. Of copies from different units one unit's are listed, always
    the same unit's, so that a later upload elsewhere never changes what is listed here. Two
    readings of one unit are both kept. The copy stays stored, so nothing is lost: it is
    listed again when the reading that hid it goes. A packed reading can't be seen here:
    readers compare ``writer_key``, and counts from plain columns include both.

    A copy whose original was deleted (``left_at``) keeps its place, and gives way when its unit
    sends the reading again.

    ``own_only`` leaves out only the copies that the unit's own reading hides."""
    other = aliased(Measurement)
    other_original = aliased(Measurement)
    original = aliased(Measurement)
    writer = (ObservationSource.device, ObservationSource.health_app)
    other_unit = func.coalesce(other_original.family_id, other.left_from)
    unit = func.coalesce(
        select(original.family_id)
        .where(original.id == Measurement.origin_id)
        .correlate(Measurement)
        .scalar_subquery(),
        Measurement.left_from,
    )
    return or_(
        ~Measurement.copied,
        Measurement.source.not_in(writer),
        ~select(1)
        .select_from(other)
        .outerjoin(other_original, other_original.id == other.origin_id)
        .where(
            other.family_id == Measurement.family_id,
            other.member_id == Measurement.member_id,
            other.metric_type == Measurement.metric_type,
            other.measured_at == Measurement.measured_at,
            other.source.in_(writer),
            other.source_app.is_not_distinct_from(Measurement.source_app),
            other.custom_metric.is_not_distinct_from(Measurement.custom_metric),
            # Every sealed name without an index of its own shares this one.
            other.custom_metric.is_distinct_from("h1:v3blind"),
            ~other.copied
            if own_only
            else or_(
                ~other.copied,
                other_unit < unit,
                and_(other_unit == unit, other.created_at > Measurement.left_at),
            ),
        )
        .correlate(Measurement)
        .exists(),
    )


def writer_key(
    m: Measurement | RowReading | ChunkReading, stored_name: str | None
) -> tuple[Any, ...]:
    """What makes a packed reading and a copy from another unit the same reading. ``stored_name``
    is the custom name as stored, because opening a reading replaces it."""
    return (
        m.member_id,
        m.metric_type,
        stored_name,
        measurement_writer_source(m.source),
        m.source_app,
        _utc_us(m.measured_at),
    )


def _row_stmt(family_id, member_id, metric_type, custom_metric, start, end, cipher=None):
    stmt = select(*_ROW_COLUMNS).where(Measurement.family_id == family_id, listed_once())
    if member_id is not None:
        stmt = stmt.where(Measurement.member_id == member_id)
    if metric_type is not None:
        stmt = stmt.where(Measurement.metric_type == metric_type)
    if custom_metric is not None:
        tokens = _custom_metric_tokens(cipher, custom_metric, include_blind_placeholder=True)
        if len(tokens) == 1:
            stmt = stmt.where(Measurement.custom_metric == tokens[0])
        else:
            stmt = stmt.where(Measurement.custom_metric.in_(tokens))
    if start is not None:
        stmt = stmt.where(Measurement.measured_at >= start)
    if end is not None:
        stmt = stmt.where(Measurement.measured_at < end)

    return stmt


async def measurement_candidate_count(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    metric_type: MetricType | None,
    custom_metric: str | None,
    start: datetime.datetime | None,
    end: datetime.datetime | None,
) -> int:
    """Upper bound, including whole overlapping chunks and row/chunk duplicates."""
    from fastapi import HTTPException

    from app.security.tno_metadata import is_blinded, open_tno_grant_cipher

    tc: FamilyCipher | None = None
    if custom_metric is not None and not is_blinded(custom_metric):
        try:
            tc = await open_tno_grant_cipher(session, family_id)
        except HTTPException:
            tc = None
    try:
        args = (family_id, member_id, metric_type, custom_metric, start, end, tc)
        count = int(
            (
                await session.execute(
                    _row_stmt(*args).with_only_columns(func.count(), maintain_column_froms=True)
                )
            ).scalar_one()
        )
        if await chunks_available(session):
            count += int(
                (
                    await session.execute(
                        _chunk_stmt(*args).with_only_columns(
                            func.coalesce(func.sum(MeasurementChunk.count), 0)
                        )
                    )
                ).scalar_one()
            )
        return count
    finally:
        if tc is not None:
            tc.close()


async def read_series(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    cipher: FamilyCipher,
    member_id: uuid.UUID | None = None,
    metric_type: MetricType | None = None,
    custom_metric: str | None = None,
    start: datetime.datetime | None = None,
    end: datetime.datetime | None = None,
    limit: int | None = None,
    offset: int | None = None,
    candidate_cap: int | None = None,
    charge: Callable[[int], None] | None = None,
    unreadable: list[MeasurementChunk | Measurement | ChunkReading] | None = None,
) -> SeriesResult:
    """THE shared series reader: rows + chunks merged, ascending by time, with an
    ALREADY-OPEN cipher (``list_measurements`` opens one for the API; the trigger
    engine and physician report inject theirs, preserving their one-unwrap
    property). ``limit``/``offset`` keep their most-recent-N-of-the-merged-stream
    semantics; work per page is bounded by walking chunks newest-first only until
    enough candidates are gathered (Tier-0 ``count`` bounds the walk only for
    wholly in-window chunks). Bounds are aware UTC instants with an inclusive
    start and exclusive end.

    Stored data that can't be read refuses the whole read, never a partial answer. Only a
    duplicate check of the whole window (no ``custom_metric``) passes ``unreadable``, which
    collects it instead."""
    start_us = _utc_us(start) if start is not None else None
    end_us = _utc_us(end) if end is not None else None
    explode_cap = get_settings().measurement_explode_cap
    chunked = await chunks_available(session)

    def _in_window(us: int) -> bool:
        # Half-open bounds — matching the row query (measured_at >= start / < end).
        return (start_us is None or us >= start_us) and (end_us is None or us < end_us)

    # Core COLUMN select, not ORM entities. The reader only ever READS these rows (no
    # consumer mutates or deletes one — edits/deletes re-query by id), so paying for
    # identity-map registration, instrumented descriptors and change tracking on tens of
    # thousands of rows buys nothing: profiling a 28k-reading window showed ~400k
    # instrumented-attribute reads, roughly 14 per reading. `RowReading` carries exactly
    # the same fields under the same names, so every duck-typed consumer (`_out`, the
    # decimator, the CSV export, the trigger engine, the physician report) is unchanged.
    # Byte-for-byte identical responses — this is a cost change, never a data change.
    # Every read has a candidate budget, charged from Tier-0 metadata BEFORE any
    # ciphertext is selected. A caller may only tighten it; complete copies of record use
    # their own bounded collectors (CSV export, portable archive), never this reader.
    from app.security.tno_metadata import is_blinded

    cap = min(
        RAW_READING_CAP if candidate_cap is None else candidate_cap, RAW_READING_CAP, explode_cap
    )
    args = (family_id, member_id, metric_type, custom_metric, start, end, cipher)
    paginated = limit is not None or offset is not None
    post_filter_custom = bool(
        custom_metric is not None and not is_blinded(custom_metric) and cipher.strict_versioned
    )
    has_v3blind = False
    if post_filter_custom:
        v3blind_probe = select(Measurement.id).where(
            Measurement.family_id == family_id, Measurement.custom_metric == "h1:v3blind"
        )
        if member_id is not None:
            v3blind_probe = v3blind_probe.where(Measurement.member_id == member_id)
        has_v3blind = (await session.execute(v3blind_probe.limit(1))).first() is not None
    needed = (offset or 0) + limit if (limit is not None and not has_v3blind) else None

    # 1. Row metadata probe: ids + times only, LIMIT before the result is consumed.
    probe = _row_stmt(*args).with_only_columns(
        Measurement.id,
        Measurement.measured_at,
        Measurement.copied,
        maintain_column_froms=True,
    )
    if paginated:
        # Newest-first candidate rows. No SQL OFFSET — offset applies to the MERGED
        # stream; a row beyond `needed` can never make the requested page.
        probe = probe.order_by(Measurement.measured_at.desc(), Measurement.id.desc())
    probe = probe.limit(min(needed, cap + 1) if needed is not None else cap + 1)
    row_meta = (await session.execute(probe)).all()
    if len(row_meta) > cap:
        raise MeasurementReadTooLarge()
    charged = len(row_meta)

    # 2. Chunk metadata, walked newest-first in pages of at most METADATA_BATCH_SIZE, each
    # chunk's whole Tier-0 count charged as it is admitted (refusing at once on overrun).
    admitted: list[tuple[uuid.UUID, int]] = []  # (chunk id, admitted count), newest first
    if chunked:
        # Ascending. Not the copies from another unit: one may stand for a packed reading that is
        # still to be read.
        row_us_sorted = sorted(_utc_us(at) for _, at, copied in row_meta if not copied)
        taken: list[tuple[int, int]] = []  # (start_us, count)
        after: tuple[datetime.datetime, uuid.UUID] | None = None
        stop = False
        while not stop:
            page_stmt = (
                _chunk_stmt(*args)
                .with_only_columns(
                    MeasurementChunk.id,
                    MeasurementChunk.start_at,
                    MeasurementChunk.end_at,
                    MeasurementChunk.count,
                )
                .order_by(MeasurementChunk.end_at.desc(), MeasurementChunk.id.desc())
                .limit(METADATA_BATCH_SIZE)
            )
            if after is not None:
                page_stmt = page_stmt.where(
                    tuple_(MeasurementChunk.end_at, MeasurementChunk.id) < tuple_(*after)
                )
            page = (await session.execute(page_stmt)).all()
            for chunk_id, chunk_start, chunk_end, chunk_count in page:
                if paginated and needed is not None:
                    # Stop once `needed` readings are GUARANTEED newer than this chunk's
                    # newest sample (rows >= its end_at, plus already-taken chunks wholly
                    # newer AND wholly in-window). A boundary chunk's count includes
                    # outside samples, so it cannot justify stopping early.
                    ch_end_us = _utc_us(chunk_end)
                    rows_ge = len(row_us_sorted) - bisect.bisect_left(row_us_sorted, ch_end_us)
                    prior = sum(c for s_us, c in taken if s_us >= ch_end_us)
                    if rows_ge + prior >= needed:
                        stop = True
                        break
                    ch_start_us = _utc_us(chunk_start)
                    if _in_window(ch_start_us) and _in_window(ch_end_us):
                        taken.append((ch_start_us, chunk_count))
                charged += max(int(chunk_count), 0)
                if charged > cap or int(chunk_count) < 0:
                    raise MeasurementReadTooLarge()
                admitted.append((chunk_id, int(chunk_count)))
            if len(page) < METADATA_BATCH_SIZE:
                break
            after = (page[-1][2], page[-1][0])

    # 3. Only now select ciphertext, and only for what was admitted.
    row_stmt = _row_stmt(*args)
    if paginated:
        row_stmt = row_stmt.order_by(Measurement.measured_at.desc(), Measurement.id.desc())
    else:
        row_stmt = row_stmt.order_by(Measurement.measured_at.asc())
    row_stmt = row_stmt.limit(min(needed, cap + 1) if needed is not None else cap + 1)
    admitted_rows = {row_id for row_id, _, _ in row_meta}
    # A row inserted after the probe is not admitted: the charged set cannot widen.
    rows = [
        RowReading(*r) for r in (await session.execute(row_stmt)).all() if r[0] in admitted_rows
    ]
    chunks: list[MeasurementChunk] = []
    admitted_counts = dict(admitted)
    for i in range(0, len(admitted), METADATA_BATCH_SIZE):
        ids = [chunk_id for chunk_id, _ in admitted[i : i + METADATA_BATCH_SIZE]]
        by_id = {
            c.id: c
            for c in (
                await session.execute(
                    select(MeasurementChunk)
                    .where(MeasurementChunk.family_id == family_id, MeasurementChunk.id.in_(ids))
                    .options(undefer(MeasurementChunk.payload_ciphertext))
                )
            ).scalars()
        }
        for chunk_id in ids:
            chunk = by_id.get(chunk_id)
            if chunk is None:
                continue  # deleted or replaced since the probe: never widened
            if chunk.count > admitted_counts[chunk_id]:
                raise MeasurementReadTooLarge()
            chunks.append(chunk)  # keep newest-first order

    # Paginated hub reads charge only selected candidates, still before any decryption.
    if charge is not None:
        charge(len(rows) + sum(c.count for c in chunks))
    truncated = 0

    def _work() -> list[tuple[int, str, Measurement | ChunkReading, MeasurementValue | None]]:
        nonlocal truncated
        # Row ownership keys — a chunk sample at an identical compaction-provenance
        # identity and exact timestamp is superseded by the row. Only needed when
        # there are chunks to dedup AGAINST: with compaction off (the default) this
        # set was being built over every row in the window and then never read.
        row_keys = (
            {
                _dedup_key(
                    m.member_id,
                    m.metric_type,
                    m.custom_metric,
                    m.unit,
                    m.source,
                    m.source_id,
                    m.source_app,
                    m.measured_at,
                )
                for m in rows
                if not m.copied
            }
            if chunks
            else frozenset()
        )
        # The unit's own packed reading is listed instead of a copy from another unit.
        copied = bool(chunks) and any(m.copied for m in rows)
        packed: set[tuple[Any, ...]] = set()
        merged: list[tuple[int, str, Measurement | ChunkReading, MeasurementValue | None]] = []
        budget = explode_cap
        for chunk in chunks:  # newest-first: the cap truncates OLDEST data
            if budget <= 0:
                truncated += chunk.count
                continue
            try:
                exploded = explode_chunk(cipher, chunk)
            except MeasurementDataUnreadable:
                if unreadable is None:
                    raise
                unreadable.append(chunk)
                continue
            if len(exploded) > admitted_counts[chunk.id]:
                # Forged/inconsistent Tier-0 count: refuse rather than expand past budget.
                raise MeasurementReadTooLarge()
            for cr, mv in exploded:
                us = _utc_us(cr.measured_at)
                if not _in_window(us):
                    continue
                if (
                    _dedup_key(
                        cr.member_id,
                        cr.metric_type,
                        chunk.custom_metric,
                        cr.unit,
                        cr.source,
                        cr.source_id,
                        cr.source_app,
                        cr.measured_at,
                    )
                    in row_keys
                ):
                    continue
                if post_filter_custom and cr.custom_metric != custom_metric:
                    continue
                if budget <= 0:
                    truncated += 1
                    continue
                budget -= 1
                merged.append((us, str(cr.id), cr, mv))
                if copied:
                    packed.add(writer_key(cr, chunk.custom_metric))
        for m in rows:
            if m.copied and writer_key(m, m.custom_metric) in packed:
                continue
            if has_v3blind and post_filter_custom:
                mv = decrypt_measurement(cipher, m)
                if m.custom_metric != custom_metric:
                    continue
                merged.append((_utc_us(m.measured_at), str(m.id), m, mv))
            else:
                # Rows decrypt lazily after pagination slicing (below) — value None here.
                merged.append((_utc_us(m.measured_at), str(m.id), m, None))
        return merged

    # Completion-waiting offloads: a cancelled public report build (capability_work) keeps
    # its slot, lease and cipher until these decrypt threads actually end.
    merged = await thread_work_to_completion(_work)

    if paginated:
        merged.sort(key=lambda t: (t[0], t[1]), reverse=True)  # newest first
        lo = offset or 0
        hi = lo + limit if limit is not None else None
        merged = merged[lo:hi]
        merged.reverse()  # back to ascending
    else:
        merged.sort(key=lambda t: (t[0], t[1]))

    # Decrypt the row members that made the cut (chunk readings already carry values).
    to_decrypt = [m for _, _, m, v in merged if v is None]

    def _decrypt_rows() -> dict[uuid.UUID, MeasurementValue]:
        found = {}
        for m in to_decrypt:
            try:
                found[m.id] = decrypt_measurement(cipher, m)
            except MeasurementDataUnreadable:
                if unreadable is None:
                    raise
                unreadable.append(m)
        return found

    values = await thread_work_to_completion(_decrypt_rows) if to_decrypt else {}
    items: list[tuple[Measurement | ChunkReading, MeasurementValue]] = [
        (m, v if v is not None else values[m.id])
        for _, _, m, v in merged
        if (v is not None or m.id in values)
        and (not post_filter_custom or m.custom_metric == custom_metric)
    ]
    return SeriesResult(items=items, exploded_truncated=truncated)


# --- Tier-1 per-day rollups (all-time analytics without decrypting raw rows) ---
#
# One MeasurementDailyRollup per (member, metric, custom, day) holds the encrypted
# daily aggregate. The rollup is a derived cache maintained on every write by
# re-aggregating each affected day from its raw rows inside the write's own crypto
# boundary (correct-over-clever: O(readings that day), always consistent, no fragile
# incremental deltas). Wide-window chart reads serve from it (see list_daily_rollups).


async def _rollups_available(session: AsyncSession) -> bool:
    """Whether the rollup table is present. The rollup is a derived cache: if the table
    is absent — e.g. a test harness that doesn't create it — maintenance degrades to a
    no-op rather than failing the write. One cheap catalog check per write request (not
    per row); in production the table always exists after the baseline migration."""

    def _check(sync_session: object) -> bool:
        return sa_inspect(sync_session.connection()).has_table(  # type: ignore[attr-defined]
            MeasurementDailyRollup.__tablename__
        )

    return bool(await session.run_sync(_check))


def _rollup_day(dt: datetime.datetime) -> datetime.date:
    """The calendar day a reading belongs to, normalised to UTC so the write-side key
    and the DB-reread bucketing agree regardless of dialect tz handling."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(datetime.UTC)
    return dt.date()


def rollup_key(m: Measurement) -> RollupKey:
    return (m.member_id, m.metric_type, m.custom_metric, _rollup_day(m.measured_at))


def _bucket_slots(hours: list[int]) -> list[tuple[str, int]]:
    """The buckets one day maps to: the whole day, plus the given UTC hours."""
    return [(GRAIN_DAY, DAY_BUCKET_HOUR), *((GRAIN_HOUR, h) for h in hours)]


def _utc_us_hour(dt: datetime.datetime) -> int:
    """The UTC hour a reading belongs to — derived the same way as its day key."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(datetime.UTC)
    return dt.hour


def _utc_hour(at_us: int) -> int:
    return datetime.datetime.fromtimestamp(at_us / 1_000_000, tz=datetime.UTC).hour


@dataclass(frozen=True, slots=True)
class _RollupSample:
    """One reading feeding an aggregate. Carries the Tier-0 facts the aggregate needs
    beyond the value itself — when it happened (for ``min_at``/``max_at``), the unit it
    was recorded in, and its provenance — so a bucket can answer the questions a chart
    asks without the client having to fall back to raw rows."""

    at_us: int
    value: float | None
    value2: float | None
    unit: str | None
    source: str
    input_unit: str | None
    original_unit: str | None
    status: str
    custom_metric: str | None = None
    source_app: str | None = None
    # False when another source supplies this day's total (`day_total_sources`).
    counted: bool = True


def _canonical_rollup_sample(
    cipher: FamilyCipher, target: Measurement | MeasurementChunk, sample: ChunkSample
) -> _RollupSample:
    """Rollup projection of the same derived value ordinary readers get."""
    from app.security.tno_metadata import is_blinded

    canonical = derive_canonical(target, sample.value, sample.value2)
    ready = canonical.canonical_status == "ready"
    custom = canonical.canonical_status == "custom"
    raw_cm: str | None = None
    if cipher.strict_versioned and target.metric_type == MetricType.other:
        raw_cm = (
            sample.custom_metric
            or getattr(target, "_raw_custom_metric", None)
            or (None if is_blinded(target.custom_metric) else target.custom_metric)
        )
    return _RollupSample(
        at_us=_utc_us(sample.measured_at),
        value=canonical.canonical_value if ready else sample.value if custom else None,
        value2=canonical.canonical_value2 if ready else sample.value2 if custom else None,
        unit=canonical.canonical_unit if ready else target.unit if custom else None,
        source=str(getattr(target.source, "value", target.source)),
        input_unit=target.unit,
        original_unit=sample.original_unit,
        status=canonical.canonical_status,
        custom_metric=raw_cm,
        source_app=target.source_app,
    )


def _count_one_source_per_day(
    samples: list[_RollupSample], metric_type: MetricType, custom_metric: str | None
) -> list[_RollupSample]:
    """Mark what one WHOLE UTC day leaves out of its total, before the hours are cut from it,
    so the day's hour totals always add up to its day total."""
    # A tno_v3 key holds the blinded name; the samples then carry the real one.
    name = next((s.custom_metric for s in samples if s.custom_metric is not None), custom_metric)
    if not is_cumulative_metric(metric_type, name):
        return samples
    usable = [s for s in samples if s.value is not None]
    counted = {id(s) for s in counted_in_day_total(usable, lambda s: s.unit or "")}
    return [s if id(s) in counted else replace(s, counted=False) for s in samples]


def _iso_us(at_us: int) -> str:
    return datetime.datetime.fromtimestamp(at_us / 1_000_000, tz=datetime.UTC).isoformat()


def _merged_rollup_samples(
    cipher: FamilyCipher, rows: list[Measurement], chunks: list[MeasurementChunk]
) -> list[tuple[RollupKey, _RollupSample]]:
    """Canonical samples with the rollup's original-identity, row-wins dedup. Raises
    ``MeasurementDataUnreadable`` when any of them can't be read: never a partial answer."""
    row_keys = {
        _dedup_key(
            m.member_id,
            m.metric_type,
            m.custom_metric,
            m.unit,
            m.source,
            m.source_id,
            m.source_app,
            m.measured_at,
        )
        for m in rows
        if not m.copied
    }
    packed: set[tuple[Any, ...]] = set()

    def _row_sample(m: Measurement) -> _RollupSample:
        try:
            return _canonical_rollup_sample(cipher, m, _measurement_chunk_sample(cipher, m))
        except (InvalidTag, ValueError, KeyError, TypeError):
            logging.getLogger(__name__).error("measurement_data_unreadable row=%s", m.id)
            raise MeasurementDataUnreadable() from None

    samples = []
    for chunk in chunks:
        key = (chunk.member_id, chunk.metric_type, chunk.custom_metric, chunk.day)
        for sample in decode_chunk(cipher, chunk):
            if (
                _dedup_key(
                    chunk.member_id,
                    chunk.metric_type,
                    chunk.custom_metric,
                    chunk.unit,
                    chunk.source,
                    chunk.source_id,
                    chunk.source_app,
                    sample.measured_at,
                )
                not in row_keys
            ):
                samples.append((key, _canonical_rollup_sample(cipher, chunk, sample)))
                packed.add(
                    (
                        chunk.member_id,
                        chunk.metric_type,
                        chunk.custom_metric,
                        measurement_writer_source(chunk.source),
                        chunk.source_app,
                        _utc_us(sample.measured_at),
                    )
                )
    # The unit's own packed reading counts instead of a copy from another unit.
    samples += [
        (rollup_key(m), _row_sample(m))
        for m in rows
        if not m.copied or writer_key(m, m.custom_metric) not in packed
    ]
    return samples


async def _canonical_rollup_window(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    metric_type: MetricType,
    custom_metric: str | None,
    cipher: FamilyCipher,
    start: datetime.datetime,
    end: datetime.datetime,
) -> list[_RollupSample]:
    """Private boundary slices; use exactly the interior rollup's canonical adapter."""
    from app.security.tno_metadata import is_blinded

    stmt = select(Measurement).where(
        Measurement.family_id == family_id,
        Measurement.member_id == member_id,
        Measurement.metric_type == metric_type,
        Measurement.measured_at >= start,
        Measurement.measured_at <= end,
        listed_once(),
    )
    if custom_metric is not None:
        tokens = _custom_metric_tokens(cipher, custom_metric, include_blind_placeholder=True)
        stmt = stmt.where(Measurement.custom_metric.in_(tokens))
    rows = list((await session.scalars(stmt)).all())
    chunks: list[MeasurementChunk] = []
    if await chunks_available(session):
        chunks = list(
            (
                await session.scalars(
                    _chunk_stmt(
                        family_id, member_id, metric_type, custom_metric, start, end, cipher
                    ).options(undefer(MeasurementChunk.payload_ciphertext))
                )
            ).all()
        )
    lo, hi = _utc_us(start), _utc_us(end)
    filter_cm = (
        custom_metric is not None and not is_blinded(custom_metric) and cipher.strict_versioned
    )
    # Reached from the public report's hub tiles under capability_work: wait for the thread.
    return await thread_work_to_completion(
        lambda: sorted(
            (
                sample
                for _, sample in _merged_rollup_samples(cipher, rows, chunks)
                if lo <= sample.at_us <= hi
                and (not filter_cm or sample.custom_metric == custom_metric)
            ),
            key=lambda sample: sample.at_us,
        )
    )


def _moments(vals: list[float]) -> tuple[float, float]:
    """(Σx, Σ(x−mean)²) computed two-pass.

    NOT ``Σx² − n·mean²``: for readings whose spread is tiny next to their magnitude —
    a CGM sitting at 5.5 mmol/L, an INR near 2.5 — that identity subtracts two nearly
    equal large numbers and loses most of the significant digits, so the reported SD/CV
    can come out wildly wrong or negative. Every reading is already in memory here, so
    the numerically stable form costs one extra pass and nothing else.
    """
    total = sum(vals)
    mean = total / len(vals)
    return total, sum((v - mean) ** 2 for v in vals)


def _aggregate(samples: list[_RollupSample]) -> dict[str, Any]:
    """Exact arithmetic over compatible included values; provenance covers all input.

    ``sum`` covers every included value (``mean`` is ``sum / count``). ``total`` is the
    amount the bucket adds to its day: the same number, except that a cumulative metric
    counts one source per day. None when the bucket holds only readings left out of it.
    """
    included = [s for s in samples if s.status != "unconvertible" and s.value is not None]

    def histogram(values: Iterable[str | None]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for value in values:
            key = value or ""
            counts[key] = counts.get(key, 0) + 1
        return counts

    def reduce_same_unit(group: list[_RollupSample]) -> dict[str, Any]:
        vals = [cast(float, s.value) for s in group]
        agg: dict[str, Any] = dict.fromkeys(
            ("sum", "total", "min", "max", "first", "last", "m2", "sum2", "min_at", "max_at")
        )
        agg["count"] = len(vals)
        if not vals:
            return agg
        total, m2 = _moments(vals)
        lo = min(range(len(vals)), key=lambda i: vals[i])
        hi = max(range(len(vals)), key=lambda i: vals[i])
        left_out = any(not s.counted for s in group)
        counted = [cast(float, s.value) for s in group if s.counted]
        agg.update(
            sum=total,
            total=total if not left_out else sum(counted) if counted else None,
            min=vals[lo],
            max=vals[hi],
            first=vals[0],
            last=vals[-1],
            m2=m2,
            sum2=sum(v * v for v in vals),
            min_at=_iso_us(group[lo].at_us),
            max_at=_iso_us(group[hi].at_us),
        )
        paired = [s for s in group if s.value2 is not None]
        if paired:
            # Same reducer, with the secondary's own count and temporal endpoints.
            agg["value2"] = reduce_same_unit(
                [replace(s, value=s.value2, value2=None) for s in paired]
            )
        return agg

    units = histogram(s.unit for s in included)
    mixed_custom = any(s.status == "custom" for s in included) and len(units) > 1
    agg = reduce_same_unit([] if mixed_custom else included)
    agg.update(
        v=ROLLUP_PAYLOAD_VERSION,
        count=len(included),
        n_total=len(samples),
        excluded_unconvertible=sum(s.status == "unconvertible" for s in samples),
        units=units,
        status="custom"
        if any(s.status == "custom" for s in included)
        else "ready"
        if included
        else "unconvertible",
        input_units=histogram(s.input_unit for s in samples),
        original_units=histogram(s.original_unit for s in samples),
        sources=sorted({s.source for s in samples}),
    )
    if mixed_custom:
        groups: dict[str, list[_RollupSample]] = {}
        for sample in included:
            groups.setdefault(sample.unit or "", []).append(sample)
        agg["custom_subseries"] = {u: reduce_same_unit(group) for u, group in groups.items()}
        agg["unavailable_reason"] = "mixed_custom_units"
    cm = next((s.custom_metric for s in samples if s.custom_metric is not None), None)
    if cm is not None:
        agg["custom_metric"] = cm
    return agg


def _rollup_payload_usable(payload: dict[str, Any]) -> bool:
    return bool(payload.get("v") == ROLLUP_PAYLOAD_VERSION)


async def _refresh_rollups(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    cipher: FamilyCipher,
    keys: set[RollupKey],
    principal: Principal,
    strict: bool = False,
) -> None:
    """Recompute the rollups for the given (member, metric, custom, day) buckets by
    re-aggregating each day from THE MERGED VIEW — raw rows unioned with any packed
    chunks covering the day, with the same exact-timestamp row-wins dedup the read
    path applies — using the ALREADY-OPEN ``cipher`` (no extra key_unwrap). A day
    with no remaining readings has its rollup deleted. Called on every measurement
    write/delete; ``keys`` is small (the few days a batch touched).

    A stored reading that can't be read must not stop a write to its day, and a total that
    leaves it out must not be served as whole. So the buckets of ``keys`` are dropped (they may
    still count a reading this write removed) and the family's cache is marked stale.
    ``strict`` (the rebuild) raises ``MeasurementDataUnreadable`` instead."""
    from app.security.boundary import validate_family_cipher

    validate_family_cipher(session, family_id, cipher)
    if not keys or not await _rollups_available(session):
        return
    # Serialize BEFORE reading the merged view, including in-band writes.
    if await _rollup_state_available(session):
        await _locked_rollup_state(session, family_id)
    members = {k[0] for k in keys}
    metrics = {k[1] for k in keys}
    days = {k[3] for k in keys}
    lo = datetime.datetime.combine(min(days), datetime.time.min, tzinfo=datetime.UTC)
    hi = datetime.datetime.combine(
        max(days) + datetime.timedelta(days=1), datetime.time.min, tzinfo=datetime.UTC
    )
    raw = list(
        (
            await session.execute(
                select(Measurement)
                .where(
                    Measurement.family_id == family_id,
                    Measurement.member_id.in_(members),
                    Measurement.metric_type.in_(metrics),
                    Measurement.measured_at >= lo,
                    Measurement.measured_at < hi,
                    listed_once(),
                )
                .order_by(Measurement.measured_at.asc())
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    chunk_rows: list[MeasurementChunk] = []
    if await chunks_available(session):
        chunk_rows = list(
            (
                await session.execute(
                    select(MeasurementChunk)
                    .where(
                        MeasurementChunk.family_id == family_id,
                        MeasurementChunk.member_id.in_(members),
                        MeasurementChunk.metric_type.in_(metrics),
                        MeasurementChunk.day.in_(days),
                    )
                    .options(undefer(MeasurementChunk.payload_ciphertext))
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        )
    existing = {
        (r.member_id, r.metric_type, r.custom_metric, r.day, r.grain, r.hour): r
        for r in (
            await session.execute(
                select(MeasurementDailyRollup)
                .where(
                    MeasurementDailyRollup.family_id == family_id,
                    MeasurementDailyRollup.member_id.in_(members),
                    MeasurementDailyRollup.metric_type.in_(metrics),
                    MeasurementDailyRollup.day.in_(days),
                )
                .execution_options(populate_existing=True)
            )
        ).scalars()
    }
    # Candidate buckets per affected day: the day itself, plus the hours that could hold
    # anything. Ids are pre-assigned so AAD binding needs no per-row flush, and a candidate
    # that ends up with no readings is simply never added (or deleted if it existed).
    #
    # The hour set is narrowed rather than a flat 0-23, because a bulk import touching
    # hundreds of (series, day) keys would otherwise build ~25 throwaway ORM objects per
    # key. It must nevertheless include hours that ALREADY have a bucket row: an hour
    # whose last reading was just deleted has to be visited to be REMOVED, and dropping it
    # from the candidate set would strand a stale aggregate that no longer matches any
    # reading. Raw-row hours come from Tier-0 `measured_at`; a chunk's per-sample times
    # live inside its ciphertext, so a day covered by a chunk falls back to all 24.
    hours_by_key: dict[RollupKey, set[int]] = {k: set() for k in keys}
    for m in raw:
        k = rollup_key(m)
        if k in hours_by_key:
            hours_by_key[k].add(_utc_us_hour(m.measured_at))
    for chunk in chunk_rows:
        k = (chunk.member_id, chunk.metric_type, chunk.custom_metric, chunk.day)
        if k in hours_by_key:
            hours_by_key[k].update(range(24))
    for *ident, grain, hour in existing:
        k = (ident[0], ident[1], ident[2], ident[3])
        if grain == GRAIN_HOUR and k in hours_by_key:
            hours_by_key[k].add(hour)

    new_rows: dict[BucketKey, MeasurementDailyRollup] = {}
    for k in keys:
        for grain, hour in _bucket_slots(sorted(hours_by_key[k])):
            bk = (k[0], k[1], k[2], k[3], grain, hour)
            if bk not in existing:
                new_rows[bk] = MeasurementDailyRollup(
                    id=uuid.uuid4(),
                    family_id=family_id,
                    member_id=k[0],
                    metric_type=k[1],
                    custom_metric=k[2],
                    day=k[3],
                    grain=grain,
                    hour=hour,
                    payload_ciphertext=b"",
                )

    def _work() -> set[BucketKey]:
        # Decrypt + aggregate + encrypt off the event loop (AES-GCM releases the GIL).
        # Samples carry epoch_us so rows and chunk samples merge time-ordered; the
        # row-wins dedup mirrors the read path exactly — that shared rule is what keeps
        # the rollup equal to what GET /measurements serves for the same span.
        by_day: dict[RollupKey, list[_RollupSample]] = {}
        for k, sample in _merged_rollup_samples(
            cipher,
            [m for m in raw if rollup_key(m) in keys],
            [c for c in chunk_rows if (c.member_id, c.metric_type, c.custom_metric, c.day) in keys],
        ):
            by_day.setdefault(k, []).append(sample)
        empty: set[BucketKey] = set()
        for k in keys:
            samples = _count_one_source_per_day(
                sorted(by_day.get(k, []), key=lambda s: s.at_us), k[1], k[2]
            )
            # Fan the day's readings out to their hour buckets. Hour is derived from the
            # SAME UTC instant the day key was derived from, so a reading can never land
            # in an hour outside its own day.
            per_hour: dict[int, list[_RollupSample]] = {}
            for s in samples:
                per_hour.setdefault(_utc_hour(s.at_us), []).append(s)
            for grain, hour in _bucket_slots(sorted(hours_by_key[k])):
                bk = (k[0], k[1], k[2], k[3], grain, hour)
                bucket = samples if grain == GRAIN_DAY else per_hour.get(hour, [])
                row = existing.get(bk) or new_rows[bk]
                if not bucket:
                    empty.add(bk)
                    continue
                row.payload_ciphertext = cipher.encrypt_str(
                    json.dumps(_aggregate(bucket)), context=row.aad_context("payload_ciphertext")
                )
        return empty

    try:
        empty = await asyncio.to_thread(_work)
    except MeasurementDataUnreadable:
        # Raised while the day is read, before any bucket is touched.
        if strict:
            raise
        for bk, row in existing.items():
            if bk[:4] in keys:
                await session.delete(row)
        await mark_rollups_stale(session, family_id, since=min(days))
        return
    for k, row in new_rows.items():
        if k not in empty:
            session.add(row)  # pending rows for empty buckets are simply never added
    for k in empty:
        if k in existing:
            await session.delete(existing[k])
    _ = principal  # attribution rides the surrounding write's audit row


async def recompute_rollups(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    keys: set[RollupKey],
    principal: Principal,
) -> None:
    """Recompute rollups when no boundary is open on the caller (the delete paths):
    opens one boundary for the recompute. No-op when the rollup table is absent."""
    if not keys or not await _rollups_available(session):
        return
    async with open_family_cipher(
        session, family_id, principal, reason="refresh measurement rollups"
    ) as cipher:
        await _refresh_rollups(
            session, family_id=family_id, cipher=cipher, keys=keys, principal=principal
        )


async def mirror_rollup_keys(
    session: AsyncSession,
    primary_ids: Iterable[uuid.UUID] | Select[uuid.UUID],
    *,
    own: bool = False,
) -> dict[uuid.UUID, set[RollupKey]]:
    """The rollup buckets, by family, that hold the mirrors of these primaries (``own``: the
    primaries themselves). Capture them
    BEFORE deleting the primaries: the mirrors go with them (``origin_id`` ON DELETE CASCADE).
    Reads columns, because a row object can carry its hydrated series name instead of the
    stored blind index."""
    rows = await session.execute(
        select(
            Measurement.family_id,
            Measurement.member_id,
            Measurement.metric_type,
            Measurement.custom_metric,
            Measurement.measured_at,
        ).where((Measurement.id if own else Measurement.origin_id).in_(primary_ids))
    )
    keys: dict[uuid.UUID, set[RollupKey]] = {}
    for family_id, member_id, metric_type, custom_metric, at in rows:
        keys.setdefault(family_id, set()).add(
            (member_id, metric_type, custom_metric, _rollup_day(at))
        )
    return keys


async def refresh_mirror_rollups(
    session: AsyncSession, keys: dict[uuid.UUID, set[RollupKey]], principal: Principal
) -> None:
    """Recompute the ``mirror_rollup_keys`` buckets after their mirrors were deleted. The caller
    holds every family's rollup lock. A family whose keys this request lacks cannot be
    recomputed; its cache is marked stale, as when a mirror is written there without keys. So is
    one that cannot be opened (stale keys, a busy KMS) or that holds a damaged reading: nothing
    wrong in this unit may stop a delete made in another one, which was authorised before."""
    for family_id in sorted(keys):
        if not keys[family_id]:
            continue
        since = min(day for *_, day in keys[family_id])
        if await lacks_keys_to_replace(session, family_id):
            await mark_rollups_stale(session, family_id, since=since)
            continue
        if not await _rollups_available(session):
            continue
        try:
            async with open_family_cipher(
                session, family_id, principal, reason="refresh measurement rollups"
            ) as cipher:
                await session.flush()  # the key_unwrap audit row outlives a rolled-back savepoint
                async with session.begin_nested():
                    await _refresh_rollups(
                        session,
                        family_id=family_id,
                        cipher=cipher,
                        keys=keys[family_id],
                        principal=principal,
                    )
        except SQLAlchemyError:
            raise  # the transaction itself failed
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "mirror_rollups_not_refreshed marked stale error=%s", type(exc).__name__
            )
            await mark_rollups_stale(session, family_id, since=since)


async def affected_rollup_keys(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    source: ObservationSource | None = None,
) -> set[RollupKey]:
    """The rollup buckets a member's readings occupy — rows AND packed chunks
    (optionally scoped to one source) — captured BEFORE a bulk delete so the days
    can be recomputed after. Chunk buckets come free from Tier-0 (no decrypt)."""
    stmt = select(
        Measurement.member_id,
        Measurement.metric_type,
        Measurement.custom_metric,
        func.date(Measurement.measured_at),
    ).where(Measurement.family_id == family_id, Measurement.member_id == member_id)
    if source is not None:
        stmt = stmt.where(Measurement.source == source)
    rows = (await session.execute(stmt.distinct())).all()

    def _as_date(v: object) -> datetime.date:
        return v if isinstance(v, datetime.date) else datetime.date.fromisoformat(str(v))

    keys = {(mid, mt, cm, _as_date(d)) for mid, mt, cm, d in rows}
    if await chunks_available(session):
        cstmt = select(
            MeasurementChunk.member_id,
            MeasurementChunk.metric_type,
            MeasurementChunk.custom_metric,
            MeasurementChunk.day,
        ).where(MeasurementChunk.family_id == family_id, MeasurementChunk.member_id == member_id)
        if source is not None:
            cstmt = cstmt.where(MeasurementChunk.source == source)
        keys |= {
            (mid, mt, cm, _as_date(d))
            for mid, mt, cm, d in (await session.execute(cstmt.distinct())).all()
        }
    return keys


# A rebuild that meets an unreadable reading pauses that family's rebuilds under this key. The
# reading may be deleted or replaced later, so the sweep tries the family again after a week.
ROLLUP_REPAIR_KEY = "measurement_rollup_v1"
ROLLUP_PAUSE = datetime.timedelta(days=7)


def _rollup_eligible() -> tuple[ColumnElement[bool], ...]:
    from app.models.family import Family, FamilyMember
    from app.models.family_key import FamilyKey

    return (
        Family.erasure_requested_at.is_(None),
        select(FamilyKey.id).where(FamilyKey.family_id == Family.id).exists(),
        ~select(FamilyMember.id)
        .where(
            FamilyMember.family_id == Family.id,
            FamilyMember.erasure_requested_at.is_not(None),
        )
        .exists(),
    )


async def _day_keys_in_window(
    session: AsyncSession,
    family_id: uuid.UUID,
    lo: datetime.datetime,
    hi: datetime.datetime,
) -> set[RollupKey]:
    """Every (member, metric, custom, UTC day) bucket with data in ``[lo, hi)``.

    Tier-0 only — the value ciphertext is never selected, so discovering what to rebuild
    costs no decryption. The day is computed in PYTHON via ``_rollup_day`` rather than
    SQL ``date()``: the SQL cast resolves against the session's TimeZone setting, so on a
    non-UTC connection it would bucket readings into a different day than the write path
    did, and the rebuilt cache would silently disagree with the live one.
    """
    keys: set[RollupKey] = set()
    rows = await session.execute(
        select(
            Measurement.member_id,
            Measurement.metric_type,
            Measurement.custom_metric,
            Measurement.measured_at,
        ).where(
            Measurement.family_id == family_id,
            Measurement.measured_at >= lo,
            Measurement.measured_at < hi,
        )
    )
    for member_id, metric_type, custom_metric, measured_at in rows:
        keys.add((member_id, metric_type, custom_metric, _rollup_day(measured_at)))
    if await chunks_available(session):
        chunks = await session.execute(
            select(
                MeasurementChunk.member_id,
                MeasurementChunk.metric_type,
                MeasurementChunk.custom_metric,
                MeasurementChunk.day,
            ).where(
                MeasurementChunk.family_id == family_id,
                MeasurementChunk.day >= lo.date(),
                MeasurementChunk.day < hi.date(),
            )
        )
        for member_id, metric_type, custom_metric, day in chunks:
            keys.add((member_id, metric_type, custom_metric, day))
    stored = await session.execute(
        select(
            MeasurementDailyRollup.member_id,
            MeasurementDailyRollup.metric_type,
            MeasurementDailyRollup.custom_metric,
            MeasurementDailyRollup.day,
        ).where(
            MeasurementDailyRollup.family_id == family_id,
            MeasurementDailyRollup.day >= lo.date(),
            MeasurementDailyRollup.day < hi.date(),
        )
    )
    keys.update(stored.all())
    return keys


async def _rollup_span(
    session: AsyncSession, family_id: uuid.UUID
) -> tuple[datetime.date | None, datetime.date | None]:
    """Source AND stored-cache extent: a full walk also removes obsolete buckets."""
    days: list[datetime.date] = []
    for model, column in (
        (Measurement, Measurement.measured_at),
        (MeasurementDailyRollup, MeasurementDailyRollup.day),
    ):
        row = (
            await session.execute(
                select(func.min(column), func.max(column)).where(model.family_id == family_id)
            )
        ).one()
        days.extend(
            _rollup_day(t) if isinstance(t, datetime.datetime) else t for t in row if t is not None
        )
    if await chunks_available(session):
        row = (
            await session.execute(
                select(func.min(MeasurementChunk.day), func.max(MeasurementChunk.day)).where(
                    MeasurementChunk.family_id == family_id
                )
            )
        ).one()
        days.extend(t for t in row if t is not None)
    return (min(days), max(days)) if days else (None, None)


async def backfill_rollups(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    since: datetime.date | None = None,
    window_days: int = 31,
    commit: bool = True,
) -> int:
    """Rebuild derived buckets in atomic windows, with a fresh locked key each time.

    A new full walk conservatively replays the prefix. Only this invocation's committed
    checkpoints certify it; old-version checkpoints and suffix-only walks never do.
    ``commit=False`` keeps every window inside the caller's transaction (demo seeding).
    """
    if window_days < 1:
        raise ValueError("window_days must be positive")
    if not await _rollups_available(session) or not await _rollup_state_available(session):
        return 0
    from app.models.clinical_data_repair import ClinicalDataRepairState
    from app.models.family import Family
    from app.models.family_key import FamilyKey

    done = 0
    cursor = None
    expected = None
    prefix = False
    started = False
    walk_first = None
    while True:
        try:
            if not await acquire_family_crypto_lock(session, family_id, blocking=False):
                if commit:
                    await session.rollback()
                return done
            # Eligibility, key and operational state must be reread AFTER the crypto lock.
            family = await session.scalar(
                select(Family)
                .where(Family.id == family_id, *_rollup_eligible())
                .execution_options(populate_existing=True)
            )
            repair = await session.scalar(
                select(ClinicalDataRepairState)
                .where(
                    ClinicalDataRepairState.family_id == family_id,
                    ClinicalDataRepairState.repair_key == ROLLUP_REPAIR_KEY,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if family is None or repair is not None:
                if commit:
                    await session.rollback()
                return done
            key = await session.scalar(
                select(FamilyKey)
                .where(FamilyKey.family_id == family_id)
                .execution_options(populate_existing=True)
            )
            if key is None:
                if commit:
                    await session.rollback()
                return done
            pg = session.bind is not None and session.bind.dialect.name == "postgresql"
            previous_tag = None
            if pg:
                previous_tag = await session.scalar(
                    text("SELECT current_setting('application_name')")
                )
                await session.execute(
                    text("SELECT set_config('application_name', :tag, true)"),
                    {"tag": f"dm-rollup:{family_id}"},
                )
            state = await _locked_rollup_state(session, family_id)
            first, last = await _rollup_span(session, family_id)
            invalidated = started and (state.version != 0 or state.built_through != expected)
            if not started:
                prefix = (
                    since is None
                    or first is None
                    or since <= first
                    or state.version == ROLLUP_PAYLOAD_VERSION
                )
                cursor = max(first, since) if first is not None and since is not None else first
            elif invalidated or (
                prefix and first is not None and walk_first is not None and first < walk_first
            ):
                # A stale marker clears the checkpoint, so no suffix can certify the old prefix.
                cursor, prefix, expected = first, True, None
            if (
                not started
                or invalidated
                or (first is not None and (walk_first is None or first < walk_first))
            ):
                walk_first = first
            finish = cursor is None or last is None or cursor > last
            failure = None
            try:
                if cursor is None or last is None or cursor > last:
                    async with session.begin_nested():
                        if not started and (
                            state.version != ROLLUP_PAYLOAD_VERSION or first is None
                        ):
                            state.built_through = None
                        state.version = ROLLUP_PAYLOAD_VERSION if prefix else 0
                        state.rebuilding = False
                        state.built_at = datetime.datetime.now(tz=datetime.UTC) if prefix else None
                        await record_audit(
                            session,
                            actor_type=principal.actor_type,
                            actor_id=principal.actor_id,
                            action=AuditAction.measurement_create,
                            family_id=family_id,
                            reason=f"backfill {done} measurement rollup days",
                        )
                else:
                    # The access audit is outside the data savepoint, as in primary repair.
                    async with open_family_cipher(
                        session, family_id, principal, reason="backfill measurement rollups"
                    ) as cipher:
                        await session.flush()
                        async with session.begin_nested():
                            if not started or invalidated:
                                state.version, state.built_through, state.built_at = 0, None, None
                            state.rebuilding = True
                            window_end = min(
                                cursor + datetime.timedelta(days=window_days),
                                last + datetime.timedelta(days=1),
                            )
                            lo = datetime.datetime.combine(
                                cursor, datetime.time.min, tzinfo=datetime.UTC
                            )
                            hi = datetime.datetime.combine(
                                window_end, datetime.time.min, tzinfo=datetime.UTC
                            )
                            keys = await _day_keys_in_window(session, family_id, lo, hi)
                            await _refresh_rollups(
                                session,
                                family_id=family_id,
                                cipher=cipher,
                                keys=keys,
                                principal=principal,
                                strict=True,
                            )
                            state.built_through = (
                                window_end - datetime.timedelta(days=1) if prefix else None
                            )
                            state.rebuilding = False
                            await session.flush()
            except BaseException as exc:
                if not session.is_active or (
                    isinstance(exc, DBAPIError) and exc.connection_invalidated
                ):
                    raise
                failure = exc
                await session.refresh(state)
                state.rebuilding = False
                integrity = isinstance(
                    exc,
                    (
                        InvalidTag,
                        MeasurementDataUnreadable,
                        ValueError,
                        TypeError,
                        KeyError,
                        AttributeError,
                    ),
                )
                if integrity:
                    state.version, state.built_through, state.built_at = 0, None, None
                    if repair is None:
                        repair = ClinicalDataRepairState(
                            family_id=family_id,
                            repair_key=ROLLUP_REPAIR_KEY,
                        )
                        session.add(repair)
                    repair.phase = "paused"
                await record_audit(
                    session,
                    actor_type=principal.actor_type,
                    actor_id=principal.actor_id,
                    action=AuditAction.measurement_canonical_repair,
                    family_id=family_id,
                    reason="rollup integrity failure" if integrity else "rollup window interrupted",
                )
            if pg:
                await session.execute(
                    text("SELECT set_config('application_name', :tag, true)"), {"tag": previous_tag}
                )
            if commit:
                await session.commit()  # every cipher has closed before releasing the lock
            if failure is not None:
                if isinstance(failure, asyncio.CancelledError):
                    raise failure
                if integrity:
                    return done
                raise RuntimeError("measurement_rollup_rebuild_failed") from None
            if finish:
                return done
            done += len(keys)
            cursor, expected, started = window_end, state.built_through, True
        except BaseException as exc:
            if commit:
                try:
                    await session.rollback()
                except SQLAlchemyError:
                    pass
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, Exception):
                raise RuntimeError("measurement_rollup_rebuild_failed") from None
            raise


# One window of a request's rebuild holds about this many readings, and no window starts after
# this many seconds: a chart that opens a long unbuilt history builds part of it each time.
_SEALED_WINDOW_READINGS = 2000
_SEALED_REBUILD_SECONDS = 1.0


def _aware(at: datetime.datetime) -> datetime.datetime:
    return at if at.tzinfo is not None else at.replace(tzinfo=datetime.UTC)


async def _sealed_window_end(
    session: AsyncSession, family_id: uuid.UUID, cursor: datetime.date, last: datetime.date
) -> datetime.date:
    """The day after the last one of a window from ``cursor`` that holds about
    ``_SEALED_WINDOW_READINGS`` readings, and at least one whole day."""
    ends = [last]
    nth = await session.scalar(
        select(Measurement.measured_at)
        .where(
            Measurement.family_id == family_id,
            Measurement.measured_at
            >= datetime.datetime.combine(cursor, datetime.time.min, tzinfo=datetime.UTC),
        )
        .order_by(Measurement.measured_at)
        .offset(_SEALED_WINDOW_READINGS)
        .limit(1)
    )
    if nth is not None:
        ends.append(_rollup_day(nth))
    if await chunks_available(session):
        packed = 0
        for day, count in await session.execute(
            select(MeasurementChunk.day, func.sum(MeasurementChunk.count))
            .where(MeasurementChunk.family_id == family_id, MeasurementChunk.day >= cursor)
            .group_by(MeasurementChunk.day)
            .order_by(MeasurementChunk.day)
            .limit(_SEALED_WINDOW_READINGS)
        ):
            packed += count
            if packed >= _SEALED_WINDOW_READINGS:
                ends.append(day)
                break
    return min(ends) + datetime.timedelta(days=1)


async def _rebuild_sealed_window(
    session: AsyncSession, family_id: uuid.UUID, principal: Principal
) -> bool | None:
    """One window of ``rebuild_sealed_rollups``. Whether there is another one to build; ``None``
    when a write or another rebuild holds the family, so a later read has to look again."""
    from app.models.clinical_data_repair import ClinicalDataRepairState
    from app.models.family import Family
    from app.security.boundary import require_ingest_seed
    from app.services.connector_ingest import UNNAMED_SERIES

    # Never waits: another request that rebuilds or writes now holds this lock.
    if not await acquire_family_crypto_lock(session, family_id, blocking=False):
        return None
    if not await session.scalar(
        select(Family.id).where(Family.id == family_id, *_rollup_eligible())
    ):
        return False
    paused = await session.scalar(
        select(ClinicalDataRepairState)
        .where(
            ClinicalDataRepairState.family_id == family_id,
            ClinicalDataRepairState.repair_key == ROLLUP_REPAIR_KEY,
        )
        .execution_options(populate_existing=True)
    )
    if paused is not None:
        if _aware(paused.updated_at) > datetime.datetime.now(tz=datetime.UTC) - ROLLUP_PAUSE:
            return False
        await session.delete(paused)
    await require_ingest_seed(session, family_id)
    # Opening the keys also names the pending keyless readings, so the state is read after it.
    async with open_family_cipher(
        session, family_id, principal, reason="rebuild measurement rollups"
    ) as cipher:
        state = await _locked_rollup_state(session, family_id)
        if state.version == ROLLUP_PAYLOAD_VERSION:
            return False
        first, last = await _rollup_span(session, family_id)
        cursor = first
        if state.version == -ROLLUP_PAYLOAD_VERSION and state.built_through is not None:
            cursor = state.built_through + datetime.timedelta(days=1)
        if cursor is None or last is None or cursor > last:
            state.version = ROLLUP_PAYLOAD_VERSION
            state.built_at = datetime.datetime.now(tz=datetime.UTC)
            return False
        end = await _sealed_window_end(session, family_id, cursor, last)
        lo, hi = (
            datetime.datetime.combine(day, datetime.time.min, tzinfo=datetime.UTC)
            for day in (cursor, end)
        )
        try:
            if await session.scalar(
                select(Measurement.id)
                .where(
                    Measurement.family_id == family_id,
                    Measurement.custom_metric == UNNAMED_SERIES,
                    Measurement.measured_at >= lo,
                    Measurement.measured_at < hi,
                )
                .limit(1)
            ):
                # The seed was there and the reading still has no name: no chart would hold it.
                raise MeasurementDataUnreadable
            await _refresh_rollups(
                session,
                family_id=family_id,
                cipher=cipher,
                keys=await _day_keys_in_window(session, family_id, lo, hi),
                principal=principal,
                strict=True,
            )
        except MeasurementDataUnreadable:
            # Raised before any bucket changes.
            session.add(
                ClinicalDataRepairState(
                    family_id=family_id, repair_key=ROLLUP_REPAIR_KEY, phase="paused"
                )
            )
            return False
        state.version = -ROLLUP_PAYLOAD_VERSION
        state.built_through = end - datetime.timedelta(days=1)
        return True


async def rebuild_sealed_rollups(
    session: AsyncSession, family_id: uuid.UUID, principal: Principal
) -> bool:
    """Rebuild a family's stale rollup cache with the keys of this request.

    No job holds a family's key, so a chart read rebuilds the cache, for about
    ``_SEALED_REBUILD_SECONDS``, from the first day that may be wrong. What is left goes on with
    the next read. Only for a login that may write to the family, under the same rule as folding
    on a read. The read goes on whatever happens here, except that the client is asked for the
    ingest seed when readings stored without keys wait for it.

    Returns whether another read would get further, so a client knows to ask again.

    Ends the caller's transaction: call it before the request takes any lock or opens a cipher."""
    from fastapi import HTTPException

    from app.security.boundary import may_write_on_read

    if not await may_write_on_read(session, family_id, principal):
        return False
    if not await _rollups_available(session) or not await _rollup_state_available(session):
        return False
    deadline = time.monotonic() + _SEALED_REBUILD_SECONDS
    more: bool | None = True
    try:
        await session.commit()
        while more and time.monotonic() < deadline:
            more = await _rebuild_sealed_window(session, family_id, principal)
            await session.commit()
    except Exception as exc:
        await session.rollback()
        detail = exc.detail if isinstance(exc, HTTPException) else None
        if isinstance(detail, dict) and detail.get("code") == "vault_pending_batches":
            raise
        logging.getLogger(__name__).warning(
            "sealed_rollups_not_rebuilt family=%s error=%s", family_id, type(exc).__name__
        )
        return False
    return more is not False


async def list_daily_rollups(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    metric_type: MetricType | None,
    principal: Principal,
    *,
    start: datetime.date | None = None,
    end: datetime.date | None = None,
    custom_metric: str | None = None,
    grain: str = GRAIN_DAY,
    limit: int | None = None,
) -> list[tuple[MeasurementDailyRollup, dict]]:
    """Decrypted bucketed aggregates for wide-window charting — one point per bucket per
    series, served from the rollup table so a wide chart never decrypts raw rows.
    Returns ``(rollup_row, payload_dict)`` ascending by bucket.

    ``limit`` caps the OLDEST-dropped rows: a family with a decade of hourly buckets must
    not be able to turn one request into a million decrypts, and silently truncating the
    NEWEST end would hide today's data. The caller reports truncation via ``coverage``.
    """
    from sqlalchemy.orm.attributes import set_committed_value

    from app.security.tno_metadata import is_blinded

    probe = (
        select(MeasurementDailyRollup.id)
        .where(
            MeasurementDailyRollup.family_id == family_id,
            MeasurementDailyRollup.grain == grain,
        )
        .limit(1)
    )
    if (await session.execute(probe)).first() is None:
        return []

    async with open_family_cipher(
        session, family_id, principal, reason="read measurement rollups", for_write=False
    ) as cipher:
        stmt = select(MeasurementDailyRollup).where(
            MeasurementDailyRollup.family_id == family_id,
            MeasurementDailyRollup.grain == grain,
        )
        if member_id is not None:
            stmt = stmt.where(MeasurementDailyRollup.member_id == member_id)
        if metric_type is not None:
            stmt = stmt.where(MeasurementDailyRollup.metric_type == metric_type)
        if custom_metric is not None:
            tokens = _custom_metric_tokens(cipher, custom_metric, include_blind_placeholder=False)
            if len(tokens) == 1:
                stmt = stmt.where(MeasurementDailyRollup.custom_metric == tokens[0])
            else:
                stmt = stmt.where(MeasurementDailyRollup.custom_metric.in_(tokens))
        if start is not None:
            stmt = stmt.where(MeasurementDailyRollup.day >= start)
        if end is not None:
            stmt = stmt.where(MeasurementDailyRollup.day <= end)
        if limit is not None:
            # Newest-first for the cap, then flip back to ascending for the caller.
            newest = stmt.order_by(
                MeasurementDailyRollup.day.desc(), MeasurementDailyRollup.hour.desc()
            ).limit(limit)
            rows = sorted(
                (await session.execute(newest)).scalars(),
                key=lambda r: (r.day, r.hour),
            )
        else:
            rows = list(
                (
                    await session.execute(
                        stmt.order_by(
                            MeasurementDailyRollup.day.asc(), MeasurementDailyRollup.hour.asc()
                        )
                    )
                ).scalars()
            )
        if not rows:
            return []
        out = await asyncio.to_thread(
            lambda: [
                (
                    r,
                    json.loads(
                        cipher.decrypt_str(
                            r.payload_ciphertext, context=r.aad_context("payload_ciphertext")
                        )
                    ),
                )
                for r in rows
            ]
        )
        for r, payload in out:
            if is_blinded(r.custom_metric) and isinstance(payload.get("custom_metric"), str):
                set_committed_value(r, "custom_metric", payload["custom_metric"])
        if custom_metric is not None and not is_blinded(custom_metric) and cipher.strict_versioned:
            out = [(r, payload) for r, payload in out if r.custom_metric == custom_metric]
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.measurement_read,
        family_id=family_id,
        reason=f"read {len(out)} daily rollups",
    )
    return out


async def _rollup_state_available(session: AsyncSession) -> bool:
    def _check(sync_session) -> bool:
        return sa_inspect(sync_session.connection()).has_table(  # type: ignore[attr-defined]
            MeasurementRollupState.__tablename__
        )

    return bool(await session.run_sync(_check))


async def get_rollup_state(
    session: AsyncSession, family_id: uuid.UUID
) -> MeasurementRollupState | None:
    if not await _rollup_state_available(session):
        return None
    return (
        await session.execute(
            select(MeasurementRollupState)
            .where(MeasurementRollupState.family_id == family_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def _locked_rollup_state(
    session: AsyncSession, family_id: uuid.UUID
) -> MeasurementRollupState:
    """Serialize cache mutations, refreshing identity-map state after any lock wait."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    await session.execute(
        insert(MeasurementRollupState)
        .values(
            id=uuid.uuid4(),
            family_id=family_id,
            version=0,
            rebuilding=False,
        )
        .on_conflict_do_nothing(index_elements=["family_id"])
    )
    return (
        await session.execute(
            select(MeasurementRollupState)
            .where(MeasurementRollupState.family_id == family_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def lock_rollup_families(session: AsyncSession, family_ids: Iterable[uuid.UUID]) -> None:
    """Lock a multi-family write's complete destination set before its first refresh.

    Call before measurement row locks, and after any source crypto lock needed by
    a chunk overwrite. Keep refreshes in this transaction so coverage stays truthful.
    """
    families = set(family_ids)
    await acquire_family_crypto_locks(session, families)
    if await _rollup_state_available(session):
        for family_id in sorted(families):
            await _locked_rollup_state(session, family_id)


async def _rollup_rebuild_active(session: AsyncSession, family_id: uuid.UUID) -> bool | None:
    """True for a rebuild, False for inactivity, None for an unidentified lock owner."""
    if session.bind is None or session.bind.dialect.name != "postgresql":
        state = await get_rollup_state(session, family_id)
        return bool(state and state.rebuilding)
    # PostgreSQL exposes application_name to every role. A NULL owner/tag can mean
    # the activity row vanished between catalog reads or the lock holder set no tag;
    # neither proves inactivity, so fail certification closed.
    active = await session.scalar(
        text("""
        SELECT CASE
          WHEN bool_or(a.application_name = :tag) THEN TRUE
          WHEN bool_or(a.application_name IS NULL) THEN NULL
          ELSE FALSE
        END
          FROM pg_locks l LEFT JOIN pg_stat_activity a ON a.pid = l.pid
          WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 1
            AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
            AND l.classid::bigint = ((hashtext(:key)::bigint >> 32) & 4294967295)
            AND l.objid::bigint = (hashtext(:key)::bigint & 4294967295)
    """),
        {"key": f"dm_family_crypto:{family_id}", "tag": f"dm-rollup:{family_id}"},
    )
    return None if active is None else bool(active)


async def mark_rollups_stale(
    session: AsyncSession, family_id: uuid.UUID, *, since: datetime.date | None = None
) -> None:
    """Declare a family's rollup cache untrustworthy until a backfill rebuilds it.

    Call this from every path that writes measurements WITHOUT going through
    ``_refresh_rollups`` — archive import, backup restore, the demo bulk seeder,
    mirror-cascade deletes. ``_refresh_rollups`` itself calls it for a day it can't read.
    Those paths leave real readings with no aggregate, and the
    difference between "no rollup" and "no data" is invisible at read time: without this
    the client would render a confidently empty chart over data that exists. Marking
    stale makes ``coverage.complete`` false, which routes the clients back to raw rows
    until the rebuild lands. Idempotent; a no-op before the table exists.

    ``since``: the first UTC day the write touched, when it is known. The days before it stay
    trusted (``built_through`` under the negated version), so ``rebuild_sealed_rollups`` resumes
    there. The caller's rows commit in the same transaction as this row lock, so a rebuild sees
    either both or neither.
    """
    if not await _rollup_state_available(session):
        return
    state = await _locked_rollup_state(session, family_id)
    before = None
    if since is not None and since > datetime.date.min:
        before = since - datetime.timedelta(days=1)
    if before is not None and state.version == ROLLUP_PAYLOAD_VERSION:
        state.version, state.built_through = -ROLLUP_PAYLOAD_VERSION, before
    elif (
        before is not None
        and state.version == -ROLLUP_PAYLOAD_VERSION
        and state.built_through is not None
    ):
        state.built_through = min(state.built_through, before)
    else:
        state.version, state.built_through = 0, None
    state.built_at = None
    state.rebuilding = False


async def mark_rollups_current(session: AsyncSession, family_id: uuid.UUID) -> None:
    """Record that a family's rollup cache is trustworthy at the current payload version.

    The counterpart to ``mark_rollups_stale``. Called at unit creation, when the family
    has no readings at all and its (empty) cache is therefore trivially complete — from
    there every in-band write maintains its own buckets synchronously, so the cache stays
    current by construction and needs no backfill to say so.

    Without this a brand-new family had no state row, ``coverage.complete`` was false
    forever (nothing but ``backfill_rollups`` ever created one), so every client clamped
    its 90D/1Y/All windows to a 30-day raw fallback captioned "Rebuilding history" until
    the default-on paced backfill visited it.
    Idempotent; a no-op before the table exists.
    """
    if not await _rollup_state_available(session):
        return
    state = await _locked_rollup_state(session, family_id)
    now = datetime.datetime.now(tz=datetime.UTC)
    state.version = ROLLUP_PAYLOAD_VERSION
    state.rebuilding = False
    state.built_at = now


async def _family_has_measurements(session: AsyncSession, family_id: uuid.UUID) -> bool:
    """Any readings at all in this family? Tier-0 — no ciphertext selected, no DEK."""
    row = (
        await session.execute(
            select(Measurement.id).where(Measurement.family_id == family_id).limit(1)
        )
    ).first()
    if row is not None:
        return True
    if not await chunks_available(session):
        return False
    packed = (
        await session.execute(
            select(MeasurementChunk.id).where(MeasurementChunk.family_id == family_id).limit(1)
        )
    ).first()
    return packed is not None


async def rollup_coverage(session: AsyncSession, family_id: uuid.UUID) -> dict:
    """What the client needs to decide whether the aggregate cache may be drawn.

    ``complete`` is deliberately NOT "built_through >= the newest reading": every
    in-band write maintains its own buckets synchronously, so once a family is known to
    be current at the payload version its cache stays current by construction.
    ``built_through`` records how far the last backfill reached and is informational.

    A family becomes known-current either at unit creation (``mark_rollups_current`` —
    an empty cache is trivially complete) or when a backfill finishes. It is knocked
    back to incomplete by ``mark_rollups_stale``, called from every path that writes
    readings WITHOUT maintaining buckets (restore, archive import, bulk demo seed).

    No state row is the pre-``mark_rollups_current`` case: a family predating that call.
    Those are complete only while they hold nothing to aggregate — otherwise they need
    the rebuild (``rebuild_sealed_rollups``).
    """
    state = await get_rollup_state(session, family_id)
    rebuilding = await _rollup_rebuild_active(session, family_id)
    if state is None:
        return {
            "version": 0,
            "built_through": None,
            "built_at": None,
            "rebuilding": bool(rebuilding),
            # Nothing recorded and no live builder ⇒ nothing that could be missing.
            "complete": rebuilding is False
            and not await _family_has_measurements(session, family_id),
        }
    return {
        "version": max(state.version, 0),
        "built_through": state.built_through,
        "built_at": state.built_at,
        "rebuilding": bool(rebuilding),
        "complete": bool(state.version == ROLLUP_PAYLOAD_VERSION and rebuilding is False),
    }


def rollup_stats(payload: dict) -> dict:
    """Derive mean + SD from a stored aggregate, for the bucketed chart response.

    Reads ``m2`` for v2/v3 payloads and falls back to the v1 ``Σx²`` identity
    otherwise for legacy inspection. Numeric consumers refuse pre-v3 payloads. BOTH SDs
    are returned and named, because they are different
    statistics and conflating them is how a "spread" number silently changes meaning:
    ``sd`` is the POPULATION SD of the bucket's readings (the bucket IS the population),
    ``sd_sample`` is the sample SD the measurement summary reports. ``None`` for
    a single reading.
    """

    def _mean_sd(agg: dict) -> tuple[float | None, float | None, float | None]:
        count, total = agg["count"], agg["sum"]
        if not count or total is None:
            return None, None, None
        mean = total / count
        if count < 2:
            return mean, None, None
        m2 = agg.get("m2")
        if m2 is None:  # v1 payload — cancellation-prone, but better than nothing
            m2 = max(0.0, agg["sum2"] - count * mean * mean)
        return mean, math.sqrt(m2 / count), math.sqrt(m2 / (count - 1))

    mean, sd, sd_sample = _mean_sd(payload)
    stats: dict = {"mean": mean, "sd": sd, "sd_sample": sd_sample}
    v2 = payload.get("value2")
    if v2:
        v2_mean, v2_sd, _ = _mean_sd(v2)
        stats["value2_mean"] = v2_mean
        stats["value2_min"] = v2["min"]
        stats["value2_max"] = v2["max"]
        stats["value2_sd"] = v2_sd
        # first/last were computed and then dropped by v1's stats. The dashboard's
        # "latest BP" tile needs the day's LAST systolic paired with the day's LAST
        # diastolic — pairing a real systolic against a MEAN diastolic invents a reading.
        stats["value2_first"] = v2.get("first")
        stats["value2_last"] = v2.get("last")
        stats["value2_count"] = v2.get("count")
    units: dict[str, int] = payload.get("units") or {}
    modal = max(units, key=lambda u: units[u]) if units else None
    stats["unit"] = modal if len(units) <= 1 else None  # "" is how a unit-less reading is stored
    stats["canonical_version"] = measurement_units.MEASUREMENT_REGISTRY_VERSION
    stats["n_total"] = payload.get("n_total", payload["count"])
    stats["excluded_unconvertible"] = payload.get("excluded_unconvertible", 0)
    stats["unavailable_reason"] = payload.get("unavailable_reason") or (
        "no_convertible_values" if not payload["count"] else None
    )
    stats["input_units"] = payload.get("input_units") or {}
    stats["original_units"] = payload.get("original_units") or {}
    stats["mixed_units"] = len(units) > 1
    stats["sources"] = payload.get("sources") or []
    stats["min_at"] = payload.get("min_at")
    stats["max_at"] = payload.get("max_at")
    return stats


def _minmax_decimate(
    points: list[tuple[Measurement, MeasurementValue]], threshold: int
) -> list[tuple[Measurement, MeasurementValue]]:
    """Downsample one time-ordered series to ~``threshold`` points, keeping BOTH
    extremes of every bucket.

    This replaced Largest-Triangle-Three-Buckets. LTTB keeps one point per bucket,
    chosen by triangle area — a *visual* heuristic with no guarantee that the bucket's
    extreme is the point it keeps. Measured on realistic noisy series it drops the
    series' global maximum outright (``tests/test_measurement_downsample.py`` pins
    this). For medical data that is not a rendering nuance: the dropped point is
    exactly the hyper/hypo excursion the chart exists to show.

    Min/max decimation emits, per bucket, the minimum-value and maximum-value
    readings in their true time order (plus both window endpoints). A paired series (blood
    pressure) also keeps the readings holding each bucket's minimum and maximum second
    value, from fewer, wider buckets so the budget still holds. So every local
    excursion survives at whatever resolution the caller asked for, the global
    extremes always survive, and the line renders as a range envelope rather than a
    sample. Cost is O(n) — cheaper than LTTB's per-bucket area arithmetic.

    Whole readings are emitted, never synthesised values, so ``value2`` stays paired
    with its own systolic and per-reading unit/provenance/id remain truthful.
    """
    n = len(points)
    if threshold >= n:
        return points
    seconds = [p[1].value2 for p in points]
    per_bucket = 4 if any(v is not None for v in seconds) else 2
    # Correctness floor: below 4 points (6 when paired) a bucket can't carry two
    # endpoints AND its extremes. Charting an honest extreme beats honouring a
    # pathological budget, and the API floor for max_points is 10, so this only guards
    # internal callers.
    buckets = max(1, (threshold - 2) // per_bucket)
    keep = {0, n - 1}
    for b in range(buckets):
        # Contiguous, near-equal index ranges over the interior (endpoints are already
        # kept). Integer arithmetic — no float drift accumulating across buckets.
        start = 1 + (b * (n - 2)) // buckets
        end = 1 + ((b + 1) * (n - 2)) // buckets
        if start >= end:
            continue
        lo = hi = start
        for j in range(start + 1, end):
            v = points[j][1].value
            if v < points[lo][1].value:
                lo = j
            if v > points[hi][1].value:
                hi = j
        keep.add(lo)
        keep.add(hi)
        paired = [(s2, j) for j in range(start, end) if (s2 := seconds[j]) is not None]
        if paired:
            keep.add(min(paired)[1])
            keep.add(max(paired)[1])
    return [points[i] for i in sorted(keep)]


def _downsample_per_series(
    out: list[tuple[Measurement, MeasurementValue]], max_points: int
) -> list[tuple[Measurement, MeasurementValue]]:
    """Cap EACH metric series (keyed by metric_type + custom_metric) at ``max_points``
    via min/max decimation, so one dense series (e.g. CGM glucose) can't blow up the
    payload while a sparse one stays intact. Recombined in time order.

    Readings excluded from calculations have no checked value to decimate by. They pass
    through whole, as they do when the list is under the cap: a dense window must not
    under-count the chart's exclusion note, or show "No readings" over originals that
    need review."""
    groups: dict[tuple, list] = {}
    originals = {}
    result: list[tuple[Measurement, MeasurementValue]] = []
    for row, reading in out:
        projected = measurement_computation(row, reading)
        if projected is None:
            result.append((row, reading))
            continue
        key = (
            row.member_id,
            row.metric_type,
            row.custom_metric,
            row.unit if row.metric_type == MetricType.other else None,
        )
        groups.setdefault(key, []).append((row, projected))
        originals[row.id] = (row, reading)
    for series in groups.values():
        result.extend(originals[row.id] for row, _ in _minmax_decimate(series, max_points))
    # Normalised sort key: chunk readings are tz-aware UTC while SQLite-lane rows are
    # naive — comparing the datetimes directly would TypeError on the mixed stream.
    result.sort(key=lambda it: _utc_us(it[0].measured_at))
    return result


async def list_measurements(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    metric_type: MetricType | None,
    principal: Principal,
    *,
    start: datetime.datetime | None = None,
    end: datetime.datetime | None = None,
    limit: int | None = None,
    offset: int | None = None,
    max_points: int | None = None,
    custom_metric: str | None = None,
) -> list[tuple[Measurement | ChunkReading, MeasurementValue]]:
    """Decrypted readings for charting, merged from raw rows AND packed chunks (the
    caller can't tell which store a reading came from). ``start``/``end`` window by
    time; ``limit`` caps most-recent-N of the merged stream and ``offset`` skips the
    newest first (server-side table pagination — page 2 is older data);
    ``max_points`` min/max-downsamples each metric series after decryption so long
    histories scale (downsampling must happen after decryption — values are Tier-1).
    ``custom_metric`` narrows to ONE custom series (a Tier-0 column, filtered in SQL
    before anything is decrypted), so ``limit`` means "newest N of this series" rather
    than "newest N of every custom series"."""
    # Cheap existence probe first so an empty family never opens the boundary.
    probe = select(Measurement.id).where(Measurement.family_id == family_id).limit(1)
    has_rows = (await session.execute(probe)).first() is not None
    has_chunks = False
    if not has_rows and await chunks_available(session):
        chunk_probe = (
            select(MeasurementChunk.id).where(MeasurementChunk.family_id == family_id).limit(1)
        )
        has_chunks = (await session.execute(chunk_probe)).first() is not None
    if not has_rows and not has_chunks:
        return []

    async with open_family_cipher(
        session, family_id, principal, reason="read measurements", for_write=False
    ) as cipher:
        result = await read_series(
            session,
            family_id=family_id,
            cipher=cipher,
            member_id=member_id,
            metric_type=metric_type,
            custom_metric=custom_metric,
            start=start,
            end=end,
            limit=limit,
            offset=offset,
        )
    out = result.items
    if out:
        if max_points is not None and len(out) > max_points:
            out = _downsample_per_series(out, max_points)
        reason = f"read {len(out)} measurements"
        if result.exploded_truncated:
            reason += f" (explode cap dropped {result.exploded_truncated} oldest)"
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.measurement_read,
            family_id=family_id,
            reason=reason,
        )
    return out


# One request answering "what is every series' current value" is the natural shape for a
# dashboard / home-automation client (Home Assistant, Homey) that polls on a timer. The
# alternatives are both bad: an unfiltered window read decrypts a CGM's whole history every
# poll, and a `limit=N` read is dominated by the densest series (a CGM buries weight/BP).
# Bound the fan-out so a family with pathologically many custom metrics can't turn one
# request into unbounded work.
LATEST_SERIES_CAP = 200
# Safety-net window for series discovery over the raw table (see latest_per_series).
LATEST_RECENT_DAYS = 7


async def latest_per_series(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    member_id: uuid.UUID | None = None,
    active_days: int = 365,
    cipher: FamilyCipher | None = None,
) -> list[tuple[Measurement | ChunkReading, MeasurementValue]]:
    """The most recent reading of every *active* series in a family, ascending by time.

    Series discovery is Tier-0 and cheap: the daily-rollup table holds one row per
    ``(member, metric_type, custom_metric, day)``, so a DISTINCT over a bounded day window
    enumerates the series without reading — let alone decrypting — any raw reading. A short
    recent-window DISTINCT over ``measurements`` is unioned in as a safety net for an
    instance whose rollups were never backfilled (the baseline migration creates the table
    empty), so a freshly-upgraded self-host still sees its live series.

    Each series' newest reading then comes from ``read_series(limit=1)`` — THE shared reader,
    so compacted chunk history counts — with all of them inside a SINGLE boundary open (one
    ``key_unwrap`` audit row), never one open per series.
    """
    now = datetime.datetime.now(tz=datetime.UTC)
    recent_stmt = (
        select(Measurement.member_id, Measurement.metric_type, Measurement.custom_metric)
        .where(
            Measurement.family_id == family_id,
            or_(
                Measurement.measured_at >= now - datetime.timedelta(days=LATEST_RECENT_DAYS),
                and_(
                    Measurement.custom_metric == "h1:v3blind",
                    Measurement.measured_at >= now - datetime.timedelta(days=active_days),
                ),
            ),
        )
        .distinct()
    )
    if member_id is not None:
        recent_stmt = recent_stmt.where(Measurement.member_id == member_id)
    stmts = [recent_stmt]
    # Same degrade-gracefully rule the rest of this module follows: a harness or a
    # half-migrated deployment without the rollup table falls back to the raw window.
    if await _rollups_available(session):
        rollup_stmt = (
            select(
                MeasurementDailyRollup.member_id,
                MeasurementDailyRollup.metric_type,
                MeasurementDailyRollup.custom_metric,
            )
            .where(
                MeasurementDailyRollup.family_id == family_id,
                MeasurementDailyRollup.day >= now.date() - datetime.timedelta(days=active_days),
            )
            .distinct()
        )
        if member_id is not None:
            rollup_stmt = rollup_stmt.where(MeasurementDailyRollup.member_id == member_id)
        stmts.insert(0, rollup_stmt)

    series: list[tuple[uuid.UUID, MetricType, str | None]] = []
    seen: set[tuple[uuid.UUID, MetricType, str | None]] = set()
    for stmt in stmts:
        for row in (await session.execute(stmt)).all():
            key = (row[0], row[1], row[2])
            if key not in seen:
                seen.add(key)
                series.append(key)
    if not series:
        return []

    newest: dict[
        tuple[uuid.UUID, MetricType, str | None],
        tuple[Measurement | ChunkReading, MeasurementValue],
    ] = {}
    # Read-only: the assistant's structured snapshot hands in its read-only boundary.
    async with family_cipher_scope(
        session,
        family_id,
        principal,
        reason="read latest measurements",
        cipher=cipher,
        for_write=False,
    ) as cipher:
        for series_member_id, metric_type, custom_metric in series[:LATEST_SERIES_CAP]:
            is_unfolded_blind = custom_metric == "h1:v3blind"
            result = await read_series(
                session,
                family_id=family_id,
                cipher=cipher,
                member_id=series_member_id,
                metric_type=metric_type,
                custom_metric=custom_metric,
                limit=None if is_unfolded_blind else 1,
            )
            if not result.items:
                continue
            candidates = result.items if is_unfolded_blind else [result.items[-1]]
            for row, reading in candidates:
                # Key on the READING's own identity, not the discovery key: a discovery key
                # with a NULL custom_metric or unfolded "h1:v3blind" spans multiple series.
                key = (row.member_id, row.metric_type, row.custom_metric)
                previous = newest.get(key)
                if previous is None or _utc_us(row.measured_at) > _utc_us(previous[0].measured_at):
                    newest[key] = (row, reading)

    out = sorted(newest.values(), key=lambda pair: _utc_us(pair[0].measured_at))
    if out:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.measurement_read,
            family_id=family_id,
            reason=f"read the latest reading of {len(out)} series",
        )
    return out


async def satisfied_measurement_days(
    session: AsyncSession,
    quads: set[tuple[uuid.UUID, MetricType, str | None, datetime.date]],
    family_id: uuid.UUID | None = None,
    *,
    tz: str | None = None,
) -> set[tuple[uuid.UUID, MetricType, str | None, datetime.date]]:
    """Of the given ``(member_id, metric_type, custom_metric, date)`` quads, the subset
    where a matching reading already exists on that date — i.e. the measurement reminder
    is "done" for the day. A reminder that names a custom series (metric_type='other' +
    custom_metric) is satisfied ONLY by readings of that exact series — logging water
    never clears an INR reminder; a NULL custom_metric keeps the legacy any-custom
    behaviour. Decoupled model: doneness comes from the logged readings, never from
    completing the reminder event (mirrors ``satisfied_supplement_days``). A day runs from
    midnight to midnight in ``tz``, the reminder's zone (UTC when it has none)."""
    if not quads:
        return set()
    members = {m for m, _, _, _ in quads}
    metrics = {mt for _, mt, _, _ in quads}
    days = {d for _, _, _, d in quads}
    # One index-friendly range per day, so a dense series is never scanned on a poll. The
    # matched day comes back as its position in ``ordered``: SQL needs no timezone support.
    ordered = sorted(days)
    in_day = [
        and_(
            Measurement.measured_at >= due_at(day, "00:00", tz),
            Measurement.measured_at < due_at(day + datetime.timedelta(days=1), "00:00", tz),
        )
        for day in ordered
    ]
    stmt = (
        select(
            Measurement.member_id,
            Measurement.metric_type,
            Measurement.custom_metric,
            case(*((cond, literal(i)) for i, cond in enumerate(in_day))).label("day"),
        )
        .where(
            Measurement.member_id.in_(members),
            Measurement.metric_type.in_(metrics),
            or_(*in_day),
        )
        .distinct()
    )
    if family_id is not None:
        stmt = stmt.where(Measurement.family_id == family_id)
    rows = (await session.execute(stmt)).all()

    def _norm(c: str | None) -> str | None:
        return c.strip().lower() if c else None

    have = {(mid, mt, _norm(cm), ordered[day]) for mid, mt, cm, day in rows}
    have_any = {(mid, mt, ordered[day]) for mid, mt, _cm, day in rows}
    out: set[tuple[uuid.UUID, MetricType, str | None, datetime.date]] = set()
    for q in quads:
        mid, mt, cm, day = q
        if cm is None:
            if (mid, mt, day) in have_any:
                out.add(q)
        elif (mid, mt, _norm(cm), day) in have:
            out.add(q)
    return out
