"""Streaming CSV export of a member's measurements at scale.

Builds the CSV into a spooled temp file with **constant memory** — keyset-paginates the raw rows
AND the compacted day-chunks in bounded batches instead of materializing a decades-long series in
RAM (the failure the client-side table export had). Reinserted rows supersede matching chunk
samples, using a bounded Tier-0 lookup per chunk batch. One crypto-boundary open for the whole
build; the per-row decrypt runs off the event loop. Mirrors the archive's build-to-spool-then-stream
pattern (``app/api/data.py``).
"""

from __future__ import annotations

import asyncio
import csv
import datetime
import io
import tempfile
import uuid
from typing import IO, Any

from sqlalchemy import and_, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MetricType,
    ObservationSource,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.principal import Principal
from app.security.tno_metadata import is_blinded
from app.services.measurement import (
    MeasurementDataUnreadable,
    _custom_metric_tokens,
    _dedup_key,
    _rollup_day,
    chunks_available,
    decrypt_measurement,
    explode_chunk,
    listed_once,
    measurement_computation,
    writer_key,
)
from app.services.measurement_units import measurement_original_unit
from app.services.output_encoding import csv_cell

_SPOOL_MEMORY_CAP = 16 << 20  # spill to disk past 16 MB — never buffer the whole CSV in RAM
_ROW_BATCH = 5000
_CHUNK_BATCH = 200
_HEADER = ["measured_at", "metric", "value", "value2", "unit", "source", "source_app", "notes"]
_HEADER += [
    "entered_value",
    "entered_value2",
    "entered_unit",
    "canonical_status",
    "canonical_version",
]


def _metric_label(metric_type: MetricType, custom_metric: str | None) -> str:
    return custom_metric or metric_type.value


def _csv_reading(row, reading) -> list:
    computed = measurement_computation(row, reading)
    spelling = measurement_original_unit(row.metric_type, row.unit, row.original_unit)
    cm = getattr(row, "_raw_custom_metric", None) or row.custom_metric
    return [
        row.measured_at.isoformat(),
        _metric_label(row.metric_type, cm),
        computed.value if computed else "",
        computed.value2 if computed and computed.value2 is not None else "",
        (computed.unit or "") if computed else "",
        row.source.value,
        row.source_app or "",
        reading.notes or "",
        reading.value,
        reading.value2 if reading.value2 is not None else "",
        spelling if spelling is not None else row.unit or "",
        reading.canonical_status,
        reading.canonical_version,
    ]


async def build_measurements_csv(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    principal: Principal,
    member_id: uuid.UUID | None = None,
    metric_type: MetricType | None = None,
    custom_metric: str | None = None,
    source: ObservationSource | None = None,
    start: datetime.datetime | None = None,
    end: datetime.datetime | None = None,
) -> IO[bytes]:
    """Return a rewound spooled binary temp file holding the CSV.
    Caller provides a consistent snapshot, commits the audit row, streams + closes it."""
    spool = tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_CAP)
    text = io.TextIOWrapper(spool, encoding="utf-8", newline="")
    writer = csv.writer(text)
    writer.writerow(_HEADER)

    def _row_filters(stmt, cipher: FamilyCipher):
        stmt = stmt.where(Measurement.family_id == family_id, listed_once())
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
        if source is not None:
            stmt = stmt.where(Measurement.source == source)
        if start is not None:
            stmt = stmt.where(Measurement.measured_at >= start)
        if end is not None:
            stmt = stmt.where(Measurement.measured_at < end)
        return stmt

    try:
        async with open_family_cipher(
            session, family_id, principal, reason="measurements CSV export", for_write=False
        ) as cipher:
            await _write_rows(session, cipher, writer, _row_filters, custom_metric)
            if await chunks_available(session):
                await _write_chunks(
                    session,
                    cipher,
                    writer,
                    family_id,
                    member_id,
                    metric_type,
                    custom_metric,
                    source,
                    start,
                    end,
                )

        text.flush()
        text.detach()  # disconnect the wrapper WITHOUT closing the underlying spool
        spool.seek(0)
    except BaseException:
        spool.close()
        raise
    return spool


async def _packed_copies(
    session: AsyncSession, cipher: FamilyCipher, rows: list[Measurement]
) -> set[uuid.UUID]:
    """The copies in ``rows``, all of one unit, whose reading that unit holds packed.
    ``listed_once`` can't see inside a packed day."""
    copies = {m.id: writer_key(m, m.custom_metric) for m in rows if m.copied}
    if not copies or not await chunks_available(session):
        return set()
    slots = {
        (m.member_id, m.metric_type, _rollup_day(m.measured_at)) for m in rows if m.id in copies
    }
    chunks = list(
        await session.scalars(
            select(MeasurementChunk)
            .where(
                MeasurementChunk.family_id == rows[0].family_id,
                tuple_(
                    MeasurementChunk.member_id, MeasurementChunk.metric_type, MeasurementChunk.day
                ).in_(slots),
            )
            .options(undefer(MeasurementChunk.payload_ciphertext))
        )
    )

    def _packed() -> set[tuple[Any, ...]]:
        found = set()
        for chunk in chunks:
            try:
                found.update(
                    writer_key(cr, chunk.custom_metric) for cr, _ in explode_chunk(cipher, chunk)
                )
            except MeasurementDataUnreadable:
                continue  # ``_write_chunks`` refuses it when the export covers that day
        return found

    packed = await asyncio.to_thread(_packed)
    return {row_id for row_id, key in copies.items() if key in packed}


async def _write_rows(
    session, cipher: FamilyCipher, writer, row_filters, custom_metric: str | None = None
) -> None:
    """Keyset-paginate raw measurement rows ascending by (measured_at, id); decrypt each batch
    off the event loop and write CSV. Constant memory regardless of series length."""
    post_filter = bool(
        custom_metric is not None and not is_blinded(custom_metric) and cipher.strict_versioned
    )
    last: tuple[datetime.datetime, uuid.UUID] | None = None
    while True:
        stmt = row_filters(select(Measurement), cipher)
        if last is not None:
            stmt = stmt.where(tuple_(Measurement.measured_at, Measurement.id) > last)
        stmt = stmt.order_by(Measurement.measured_at, Measurement.id).limit(_ROW_BATCH)
        rows = list((await session.execute(stmt)).scalars())
        if not rows:
            return
        packed = await _packed_copies(session, cipher, rows)

        def _decode(rows: list[Measurement] = rows, packed: set[uuid.UUID] = packed) -> list[list]:
            out = []
            for m in rows:
                if m.id in packed:
                    continue
                v = decrypt_measurement(cipher, m)
                cm = getattr(m, "_raw_custom_metric", None) or m.custom_metric
                if post_filter and cm != custom_metric:
                    continue
                out.append(_csv_reading(m, v))
            return out

        for line in await asyncio.to_thread(_decode):
            writer.writerow([csv_cell(cell) for cell in line])
        last = (rows[-1].measured_at, rows[-1].id)
        if len(rows) < _ROW_BATCH:
            return


async def _write_chunks(
    session,
    cipher: FamilyCipher,
    writer,
    family_id,
    member_id,
    metric_type,
    custom_metric,
    source,
    start,
    end,
) -> None:
    """Keyset-paginate compacted day-chunks ascending by (start_at, id), explode each into
    readings off the event loop, and write CSV. Re-pulls can reinsert packed readings as rows;
    skip the matching chunk samples so the row wins, just like the merged read path."""
    post_filter = bool(
        custom_metric is not None and not is_blinded(custom_metric) and cipher.strict_versioned
    )
    last: tuple[datetime.datetime, uuid.UUID] | None = None
    while True:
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
        if source is not None:
            stmt = stmt.where(MeasurementChunk.source == source)
        # Overlap the [start, end) window: a chunk is relevant if its span intersects it.
        if start is not None:
            stmt = stmt.where(MeasurementChunk.end_at >= start)
        if end is not None:
            stmt = stmt.where(MeasurementChunk.start_at < end)
        if last is not None:
            stmt = stmt.where(tuple_(MeasurementChunk.start_at, MeasurementChunk.id) > last)
        stmt = (
            stmt.options(undefer(MeasurementChunk.payload_ciphertext))
            .order_by(MeasurementChunk.start_at, MeasurementChunk.id)
            .limit(_CHUNK_BATCH)
        )
        chunks = list((await session.execute(stmt)).scalars())
        if not chunks:
            return

        def _decode(chunks: list[MeasurementChunk] = chunks) -> list[tuple[tuple, list]]:
            out = []
            for ch in chunks:
                for reading, v in explode_chunk(cipher, ch):
                    if start is not None and reading.measured_at < start:
                        continue
                    if end is not None and reading.measured_at >= end:
                        continue
                    if post_filter and reading.custom_metric != custom_metric:
                        continue
                    key = _dedup_key(
                        reading.member_id,
                        reading.metric_type,
                        ch.custom_metric,
                        reading.unit,
                        reading.source,
                        reading.source_id,
                        reading.source_app,
                        reading.measured_at,
                    )
                    out.append((key, _csv_reading(reading, v)))
            return out

        lines = await asyncio.to_thread(_decode)
        # Only Tier-0 keys for this batch's exact identities and inclusive spans — never
        # decrypt rows again. Any number of rows can lie in a span, so they are streamed and
        # only the keys of this batch's own samples are kept.
        row_stmt = select(
            Measurement.member_id,
            Measurement.metric_type,
            Measurement.custom_metric,
            Measurement.unit,
            Measurement.source,
            Measurement.source_id,
            Measurement.source_app,
            Measurement.measured_at,
        ).where(
            Measurement.family_id == family_id,
            ~Measurement.copied,
            or_(
                *[
                    and_(
                        Measurement.member_id == ch.member_id,
                        Measurement.metric_type == ch.metric_type,
                        Measurement.custom_metric == ch.custom_metric,
                        Measurement.unit == ch.unit,
                        Measurement.source == ch.source,
                        Measurement.source_id == ch.source_id,
                        Measurement.source_app == ch.source_app,
                        Measurement.measured_at >= ch.start_at,
                        Measurement.measured_at <= ch.end_at,
                    )
                    for ch in chunks
                ]
            ),
        )
        samples = {key for key, _ in lines}
        row_keys: set[tuple] = set()
        async for row in await session.stream(row_stmt.execution_options(yield_per=_ROW_BATCH)):
            if (key := _dedup_key(*row)) in samples:
                row_keys.add(key)

        for key, line in lines:
            if key not in row_keys:
                writer.writerow([csv_cell(cell) for cell in line])
        last = (chunks[-1].start_at, chunks[-1].id)
        if len(chunks) < _CHUNK_BATCH:
            return
