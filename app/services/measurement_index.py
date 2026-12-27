"""One person's measurement series, named from a few readings each.

The Measurements page and the person page need to know which series a person has, which one is
newest, its latest figure and last few readings, and the body measurements. Reading 90 days in
full for that decrypts thousands of readings of a dense series to show a handful.

``measurement_index`` answers with a part of that window from which each of those comes out the
same as from the whole:

* the first reading of every series, because the picker lists the series in that order;
* the newest ``NEWEST`` of every series, and the newest in each unit of a custom one;
* every weight, height, waist and hip reading that needs review, because they are counted.

A window of at most ``COMPLETE_READINGS`` comes back whole (``complete``), so a sparse person's
charts need no second read.
"""

from __future__ import annotations

import datetime
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.audit.log import record_audit
from app.config import get_settings
from app.models.audit import AuditAction
from app.models.measurement import Measurement, MeasurementChunk, MetricType
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.principal import Principal
from app.security.tno_metadata import BLIND_PREFIX, is_blinded
from app.services.cost_admission import thread_work_to_completion
from app.services.measurement import (
    _ROW_COLUMNS,
    ChunkReading,
    MeasurementReadTooLarge,
    MeasurementValue,
    RowReading,
    _chunk_stmt,
    _dedup_key,
    _utc_us,
    chunks_available,
    decrypt_measurement,
    explode_chunk,
    listed_once,
    measurement_computation,
    read_series,
    writer_key,
)
from app.services.read_budgets import METADATA_BATCH_SIZE, RAW_READING_CAP

# The web's RAW_PROMOTE_MAX_READINGS: at most this many readings are drawn one by one.
COMPLETE_READINGS = 1000
# The person page lists eight and says when there are more.
NEWEST = 9
BODY_METRICS = (MetricType.weight, MetricType.height, MetricType.waist, MetricType.hip)

Reading = tuple[RowReading | ChunkReading, MeasurementValue]
_Series = tuple[MetricType, str | None]


@dataclass(frozen=True, slots=True)
class MeasurementIndex:
    # True when ``readings`` is the whole window.
    complete: bool
    # Ascending by time, then id, like every other measurement read.
    readings: list[Reading]


async def measurement_index(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    principal: Principal,
    *,
    start: datetime.datetime,
) -> MeasurementIndex:
    count = await _count(session, family_id, member_id, start)
    if count == 0:
        return MeasurementIndex(complete=True, readings=[])
    complete = count <= COMPLETE_READINGS
    async with open_family_cipher(
        session, family_id, principal, reason="read measurement index", for_write=False
    ) as cipher:
        if complete:
            result = await read_series(
                session, family_id=family_id, cipher=cipher, member_id=member_id, start=start
            )
            readings = cast("list[Reading]", result.items)
        else:
            readings = await _read_part(session, family_id, member_id, cipher, start)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.measurement_read,
        family_id=family_id,
        reason=f"read the measurement index ({len(readings)} readings)",
    )
    return MeasurementIndex(complete=complete, readings=readings)


async def _count(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    start: datetime.datetime,
) -> int:
    """At least the readings of the window. Every row is ranked below, so more rows than a raw
    read takes are refused before that, and counted no further. Packed days are a row each."""
    rows = (
        select(Measurement.id)
        .where(
            Measurement.family_id == family_id,
            Measurement.member_id == member_id,
            Measurement.measured_at >= start,
            listed_once(),
        )
        .limit(RAW_READING_CAP + 1)
        .subquery()
    )
    count = (await session.execute(select(func.count()).select_from(rows))).scalar_one()
    if count > RAW_READING_CAP:
        raise MeasurementReadTooLarge()
    if await chunks_available(session):
        count += int(
            (
                await session.execute(
                    _chunk_stmt(family_id, member_id, None, None, start, None).with_only_columns(
                        func.coalesce(func.sum(MeasurementChunk.count), 0)
                    )
                )
            ).scalar_one()
        )
    return count


def _read_in_full(metric_type: MetricType, custom_metric: str | None) -> bool:
    """Only opening a reading tells whether it needs review, or which of the names behind one
    blind index it carries."""
    return metric_type in BODY_METRICS or is_blinded(custom_metric)


async def _read_part(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    cipher: FamilyCipher,
    start: datetime.datetime,
) -> list[Reading]:
    cap = min(RAW_READING_CAP, get_settings().measurement_explode_cap)
    series = (Measurement.metric_type, Measurement.custom_metric)
    # rank(), not row_number(): readings at the same instant stay together, so a tie at the edge
    # is settled after the packed readings have joined.
    ranked = (
        select(
            Measurement.id,
            func.rank()
            .over(partition_by=series, order_by=Measurement.measured_at.desc())
            .label("newest"),
            func.rank().over(partition_by=series, order_by=Measurement.measured_at).label("oldest"),
            func.rank()
            .over(partition_by=(*series, Measurement.unit), order_by=Measurement.measured_at.desc())
            .label("newest_in_unit"),
        )
        .where(
            Measurement.family_id == family_id,
            Measurement.member_id == member_id,
            Measurement.measured_at >= start,
            listed_once(),
        )
        .subquery()
    )
    found = await session.execute(
        select(*_ROW_COLUMNS)
        .join(ranked, ranked.c.id == Measurement.id)
        .where(
            Measurement.family_id == family_id,
            or_(
                ranked.c.newest <= NEWEST,
                ranked.c.oldest == 1,
                ranked.c.newest_in_unit == 1,
                Measurement.metric_type.in_(BODY_METRICS),
                Measurement.custom_metric.startswith(BLIND_PREFIX, autoescape=True),
            ),
        )
        .limit(cap + 1)
    )
    rows = [RowReading(*cast("tuple[Any, ...]", r)) for r in found.all()]
    if len(rows) > cap:
        raise MeasurementReadTooLarge()
    chunks = await _chunks_for(session, family_id, member_id, start, rows, cap - len(rows))

    def _open() -> list[Reading]:
        # A row replaces the packed reading it was written over. Every row such a reading could
        # have is here: it ranks as high as the reading does.
        row_keys = {_identity(m, m.custom_metric) for m in rows if m.origin_id is None}
        packed: set[tuple[Any, ...]] = set()
        opened: list[Reading] = []
        for chunk in chunks:
            exploded = explode_chunk(cipher, chunk)
            if len(exploded) > chunk.count:
                raise MeasurementReadTooLarge()
            kept = [
                (m, value)
                for m, value in exploded
                if _utc_us(m.measured_at) >= _utc_us(start)
                and _identity(m, chunk.custom_metric) not in row_keys
            ]
            opened.extend(kept)
            packed.update(writer_key(m, chunk.custom_metric) for m, _ in kept)
        # After ``row_keys``: opening a row puts its real name in place of its blind index.
        # The unit's own packed reading is listed instead of a copy from another unit.
        opened.extend(
            (m, decrypt_measurement(cipher, m))
            for m in rows
            if m.origin_id is None or writer_key(m, m.custom_metric) not in packed
        )
        return _part_of(opened)

    return await thread_work_to_completion(_open)


def _identity(m: RowReading | ChunkReading, stored_name: str | None) -> tuple[object, ...]:
    return _dedup_key(
        m.member_id,
        m.metric_type,
        stored_name,
        m.unit,
        m.source,
        m.source_id,
        m.source_app,
        m.measured_at,
    )


async def _chunks_for(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    start: datetime.datetime,
    rows: list[RowReading],
    budget: int,
) -> list[MeasurementChunk]:
    """The packed days that can hold a reading ``_part_of`` keeps, picked by their times alone."""
    if not await chunks_available(session):
        return []
    packed = (
        await session.execute(
            _chunk_stmt(family_id, member_id, None, None, start, None)
            .with_only_columns(
                MeasurementChunk.id,
                MeasurementChunk.metric_type,
                MeasurementChunk.custom_metric,
                MeasurementChunk.unit,
                MeasurementChunk.start_at,
                MeasurementChunk.end_at,
                MeasurementChunk.count,
            )
            .order_by(MeasurementChunk.end_at.desc(), MeasurementChunk.id)
        )
    ).all()
    row_times: dict[_Series, list[int]] = defaultdict(list)
    newest_row: dict[tuple[_Series, str | None], int] = {}
    for m in rows:
        series, at = (m.metric_type, m.custom_metric), _utc_us(m.measured_at)
        if m.origin_id is None:  # a copy may stand for a packed reading that is still to be read
            row_times[series].append(at)
        newest_row[(series, m.unit)] = max(at, newest_row.get((series, m.unit), at))
    by_series: dict[_Series, list[Any]] = defaultdict(list)
    for c in packed:
        by_series[(c.metric_type, c.custom_metric)].append(c)

    start_us = _utc_us(start)
    wanted: dict[uuid.UUID, int] = {}
    for key, days in by_series.items():
        if _read_in_full(*key):
            wanted.update((c.id, c.count) for c in days)
            continue
        # A day the window cuts through: where its first reading inside lies is not known.
        cut = [c for c in days if _utc_us(c.start_at) < start_us]
        whole = [c for c in days if _utc_us(c.start_at) >= start_us]
        first = min((_utc_us(c.start_at) for c in whole), default=None)
        keep = [*cut, *(c for c in whole if _utc_us(c.start_at) == first)]
        last_in_unit: dict[str | None, int] = {}
        filling = True
        for c in days:  # newest first
            end = _utc_us(c.end_at)
            newest = max(end, newest_row.get((key, c.unit), end))
            if last_in_unit.setdefault(c.unit, newest) == end:
                keep.append(c)
            if filling:
                # Rows and packed days may hold the same reading, so they are never added up.
                newer_rows = sum(at > end for at in row_times[key])
                newer_packed = sum(d.count for d in whole if _utc_us(d.start_at) > end)
                filling = max(newer_rows, newer_packed) < NEWEST
            if filling:
                keep.append(c)
        wanted.update((c.id, c.count) for c in keep)
    if sum(wanted.values()) > budget:
        raise MeasurementReadTooLarge()

    chunks: list[MeasurementChunk] = []
    ids = list(wanted)
    for i in range(0, len(ids), METADATA_BATCH_SIZE):
        chunks.extend(
            (
                await session.execute(
                    select(MeasurementChunk)
                    .where(
                        MeasurementChunk.family_id == family_id,
                        MeasurementChunk.id.in_(ids[i : i + METADATA_BATCH_SIZE]),
                    )
                    .options(undefer(MeasurementChunk.payload_ciphertext))
                )
            ).scalars()
        )
    # A day rewritten since its count was charged is never read past that charge.
    if any(c.count > wanted[c.id] for c in chunks):
        raise MeasurementReadTooLarge()
    return chunks


def _part_of(readings: list[Reading]) -> list[Reading]:
    """The part of a window the pages use, whether given all of it or only what can matter.
    Readings at one instant are kept or left out together."""
    times: dict[_Series, list[int]] = defaultdict(list)
    newest_in_unit: dict[tuple[_Series, str | None], int] = {}
    ordered = sorted(
        ((_utc_us(m.measured_at), str(m.id), m, value) for m, value in readings),
        key=lambda r: r[:2],
    )
    for at, _, m, _ in ordered:
        key = (m.metric_type, m.custom_metric)
        times[key].append(at)
        newest_in_unit[(key, m.unit)] = at
    kept: list[Reading] = []
    for at, _, m, value in ordered:
        key = (m.metric_type, m.custom_metric)
        if (
            at >= times[key][-NEWEST:][0]
            or at == times[key][0]
            or at == newest_in_unit[(key, m.unit)]
            or (m.metric_type in BODY_METRICS and measurement_computation(m, value) is None)
        ):
            kept.append((m, value))
    return kept
