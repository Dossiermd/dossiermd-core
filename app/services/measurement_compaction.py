"""Measurement chunk compaction — the nightly packer.

Packs closed UTC days of device/health_app readings older than the watermark into
one immutable :class:`MeasurementChunk` per (member, metric, custom_metric, unit,
source, source_id, day), then deletes the packed rows — cutting per-reading storage
~50-100x and read-path GCM ops ~100x. Recent data (the trailing
``DM_MEASUREMENT_COMPACT_AFTER_DAYS``, default 90) always stays as editable rows,
which is what keeps reminders, connector dedup, and the default chart window
row-only with zero new code.

Safety properties (each has a regression test):

* **Full candidate predicate at claim time** — the ``FOR UPDATE SKIP LOCKED`` select
  re-applies every scope rule (device-ish source, watermark, settle window, no
  notes, not a mirror, no live mirrors), not just the group key: a note added or a
  mirror created between discovery and claim must exclude the row, or packing would
  destroy the note / cascade-delete another family's mirror.
* **Verify before write** — the freshly built chunk is decrypted, decompressed and
  compared sample-by-sample against the claimed source readings in memory; any
  mismatch rolls the group back and is counted, never committed.
* **Audit durability** — the boundary-open ``key_unwrap`` row is committed BEFORE
  any group runs and the per-family ``measurement_compact`` row after the loop, in
  their own transactions, so group rollbacks (all of shadow mode) can never erase
  the decryption trail. "Write nothing" != "commit nothing".
* **Crypto mutual exclusion** — every group transaction takes the per-family
  advisory try-lock that ``rotate_family_dek`` also takes, plus a ``FamilyKey.
  key_version`` re-check (column select — an entity select would return the
  identity-mapped stale object), so a chunk can never commit under a retiring DEK.
* **Idempotent by construction** — committed groups vanish from the candidate
  query; a crash mid-family resumes next run; late rows for an already-chunked day
  become rows the next run coalesces into the chunk (exact-timestamp dedup,
  row wins — the same rule the read merge and rollup maintenance apply).

The worker holds no key for a ``tno_v3`` family, so ``pack_on_read`` packs that family's days
inside a keyed request instead, a second's work at a time.

Shadow mode (``DM_MEASUREMENT_COMPACTION=shadow``) runs the full pipeline — claim,
pack, encrypt, verify — then rolls every group back, logging Tier-0 stats only
(never values, never custom_metric free text: DB-Tier-0 does not imply log-safe).
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import time
import uuid
from dataclasses import dataclass, field, replace

from cryptography.exceptions import InvalidTag
from sqlalchemy import delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import undefer

import app.db as db
from app.audit.log import record_audit
from app.config import get_settings
from app.db import RestoreGuardedSession
from app.models.audit import AuditAction
from app.models.family_key import FamilyKey
from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
from app.security.boundary import CUSTODY_TNO_V3, may_write_on_read, open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.instance_settings import get_demo_state
from app.services.measurement import (
    MeasurementDataUnreadable,
    _measurement_chunk_sample,
    _rollup_day,
    _utc_us,
    chunks_available,
    decode_chunk,
    write_measurement_value,
)
from app.services.measurement_codec import ChunkSample

log = logging.getLogger("mm.worker")

COMPACTION_PRINCIPAL = Principal.worker("measurement-compaction")

# Sources that compact. Manual / home_test / lab_import readings stay rows forever.
COMPACT_SOURCES = (ObservationSource.device, ObservationSource.health_app)

# Groups smaller than this are skipped unless a sibling chunk already exists to
# coalesce into — tiny chunks are negative-value, and the floor caps the nightly
# work an adversarial high-cardinality custom_metric spray could manufacture.
MIN_READINGS_PER_CHUNK = 24

# ``pack_on_read``: no group starts after this many seconds, the next read that goes on waits this
# long, and one look for groups covers about this many readings.
_ON_READ_SECONDS = 1.0
_ON_READ_PAUSE = datetime.timedelta(minutes=1)
_ON_READ_WINDOW = 20_000
# A chart page reads several things at once, and each read shares the family's lock for a moment.
_ON_READ_BUSY_WAIT = 0.02
# Per family: when this process looks again, and from which day.
_ON_READ_NEXT: dict[uuid.UUID, tuple[datetime.datetime, datetime.date]] = {}


class FamilyBusy(Exception):
    """Another crypto-state writer (rotation, a concurrent run) holds the family."""


@dataclass
class CompactionStats:
    groups: int = 0
    rows_packed: int = 0
    chunks_written: int = 0
    coalesced: int = 0
    verify_failures: int = 0
    skipped_small: int = 0
    packed_bytes: int = 0
    per_metric: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class _Group:
    member_id: uuid.UUID
    metric_type: MetricType
    custom_metric: str | None
    unit: str | None
    source: ObservationSource
    source_id: uuid.UUID | None
    # Origin app is part of the chunk key: a day mixing origin apps packs into one chunk per
    # origin, so exploded readings keep their source_app (no silent provenance loss on packing).
    source_app: str | None
    day: datetime.date


def _cutoffs(now: datetime.datetime) -> tuple[datetime.datetime, datetime.datetime]:
    """(watermark, settle): pack only rows measured before UTC-midnight minus the
    configured days AND created at least 24h ago (an in-flight import/backfill's
    just-written rows with old timestamps must settle before packing)."""
    settings = get_settings()
    midnight = datetime.datetime.combine(now.date(), datetime.time.min, tzinfo=datetime.UTC)
    watermark = midnight - datetime.timedelta(days=settings.measurement_compact_after_days)
    settle = now - datetime.timedelta(hours=24)
    return watermark, settle


def _midnight(day: datetime.date) -> datetime.datetime:
    return datetime.datetime.combine(day, datetime.time.min, tzinfo=datetime.UTC)


def _candidate_filter(stmt, watermark: datetime.datetime, settle: datetime.datetime):
    """The FULL candidate predicate — used by
    discovery AND re-applied verbatim inside every claim select."""
    return stmt.where(
        Measurement.source.in_(COMPACT_SOURCES),
        Measurement.measured_at < watermark,
        Measurement.created_at < settle,
        Measurement.origin_id.is_(None),  # never pack a mirror
        Measurement.left_behind.is_(False),  # a chunk has no room for the mark
        Measurement.notes_ciphertext.is_(None),  # a noted reading stays a row
        Measurement.document_id.is_(None),  # a chunk has no room for the document link
        or_(Measurement.custom_metric.is_(None), Measurement.custom_metric != "h1:v3blind"),
        # ...and never pack a primary that has live mirrors: deleting it would
        # CASCADE-delete the sibling family's copies (origin_id FK).
        ~exists(
            select(1).where(Measurement.__table__.alias("mirror").c.origin_id == Measurement.id)
        ),
    )


async def demo_family_ids(session: AsyncSession) -> set[uuid.UUID]:
    """Demo families are excluded outright: the tick's raw-row prune and
    reading_count recount assume rows, and compacting a dataset the tick re-seeds
    is wasted churn."""
    state = await get_demo_state(session)
    out: set[uuid.UUID] = set()
    for raw in state.get("family_ids", []):
        try:
            out.add(uuid.UUID(str(raw)))
        except ValueError:
            continue
    return out


async def families_with_compaction_work(
    session: AsyncSession, now: datetime.datetime
) -> list[uuid.UUID]:
    """Tier-0 pre-filter (the ``families_with_reminder_work`` pattern): only families
    holding candidate rows are visited, so an idle family's DEK is never unwrapped. A
    ``tno_v3`` family is left out: no job holds its key (see ``pack_on_read``)."""
    watermark, settle = _cutoffs(now)
    stmt = _candidate_filter(
        select(Measurement.family_id)
        .where(
            ~exists().where(
                FamilyKey.family_id == Measurement.family_id,
                FamilyKey.custody_mode == CUSTODY_TNO_V3,
            )
        )
        .distinct(),
        watermark,
        settle,
    )
    fids = set((await session.execute(stmt)).scalars())
    if not fids:
        return []
    fids -= await demo_family_ids(session)
    return sorted(fids)


def _group_key_filter(stmt, group: _Group):
    """NULL-safe equality on every group-key column + the group's UTC-day bounds."""

    def _eq(col, val):  # noqa: ANN001, ANN202
        return col.is_(None) if val is None else col == val

    lo = datetime.datetime.combine(group.day, datetime.time.min, tzinfo=datetime.UTC)
    hi = lo + datetime.timedelta(days=1)
    return stmt.where(
        Measurement.member_id == group.member_id,
        Measurement.metric_type == group.metric_type,
        _eq(Measurement.custom_metric, group.custom_metric),
        _eq(Measurement.unit, group.unit),
        Measurement.source == group.source,
        _eq(Measurement.source_id, group.source_id),
        _eq(Measurement.source_app, group.source_app),
        Measurement.measured_at >= lo,
        Measurement.measured_at < hi,
    )


async def _candidate_groups(
    session: AsyncSession,
    family_id: uuid.UUID,
    watermark: datetime.datetime,
    settle: datetime.datetime,
    max_groups: int | None,
    *,
    since: datetime.date | None = None,
    until: datetime.date | None = None,
    stats: CompactionStats | None = None,
) -> list[_Group]:
    """Discover (chunk key, day) groups from Tier-0 columns, oldest days first (the
    historical backfill drains oldest-first across nights). Discovery bucketing uses
    Python-side UTC-day normalisation of each candidate's timestamp — never SQL
    ``date()``, whose bucketing is dialect/TZ-dependent; the per-group claim select
    re-bounds the exact UTC day, so discovery only has to find keys, not be exact.
    ``since`` and ``until`` bound the days, the second one excluded.

    A group too small to pack is left out here: its rows stay, so at the front of every run
    they would use up ``max_groups`` and the newer days would never be packed."""
    stmt = _candidate_filter(
        select(
            Measurement.member_id,
            Measurement.metric_type,
            Measurement.custom_metric,
            Measurement.unit,
            Measurement.source,
            Measurement.source_id,
            Measurement.source_app,
            Measurement.measured_at,
        ).where(Measurement.family_id == family_id),
        watermark,
        settle,
    )
    if since is not None:
        stmt = stmt.where(Measurement.measured_at >= _midnight(since))
    if until is not None:
        stmt = stmt.where(Measurement.measured_at < _midnight(until))
    seen: dict[_Group, int] = {}
    for (
        member_id,
        metric,
        custom,
        unit,
        source,
        source_id,
        source_app,
        measured_at,
    ) in (await session.execute(stmt)).all():
        g = _Group(
            member_id=member_id,
            metric_type=metric,
            custom_metric=custom,
            unit=unit,
            source=source,
            source_id=source_id,
            source_app=source_app,
            day=_rollup_day(measured_at),
        )
        seen[g] = seen.get(g, 0) + 1
    small = {g for g, count in seen.items() if count < MIN_READINGS_PER_CHUNK}
    if small:
        days = [g.day for g in small]
        small -= {
            _Group(*key)
            for key in await session.execute(
                select(
                    MeasurementChunk.member_id,
                    MeasurementChunk.metric_type,
                    MeasurementChunk.custom_metric,
                    MeasurementChunk.unit,
                    MeasurementChunk.source,
                    MeasurementChunk.source_id,
                    MeasurementChunk.source_app,
                    MeasurementChunk.day,
                ).where(
                    MeasurementChunk.family_id == family_id,
                    MeasurementChunk.day >= min(days),
                    MeasurementChunk.day <= max(days),
                )
            )
        }
        if stats is not None:
            stats.skipped_small += len(small)
    ordered = sorted(
        seen.keys() - small, key=lambda g: (g.day, str(g.member_id), g.metric_type.value)
    )
    return ordered[:max_groups]


async def _sibling_chunks(
    session: AsyncSession, family_id: uuid.UUID, group: _Group
) -> list[MeasurementChunk]:
    def _eq(col, val):  # noqa: ANN001, ANN202
        return col.is_(None) if val is None else col == val

    stmt = (
        select(MeasurementChunk)
        .where(
            MeasurementChunk.family_id == family_id,
            MeasurementChunk.member_id == group.member_id,
            MeasurementChunk.metric_type == group.metric_type,
            _eq(MeasurementChunk.custom_metric, group.custom_metric),
            _eq(MeasurementChunk.unit, group.unit),
            MeasurementChunk.source == group.source,
            _eq(MeasurementChunk.source_id, group.source_id),
            _eq(MeasurementChunk.source_app, group.source_app),
            MeasurementChunk.day == group.day,
        )
        .options(undefer(MeasurementChunk.payload_ciphertext))
        .with_for_update(skip_locked=True)
        .order_by(MeasurementChunk.created_at.desc())  # newest sibling wins dup timestamps
        .execution_options(populate_existing=True)
    )
    return list((await session.execute(stmt)).scalars())


async def _compact_group(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    group: _Group,
    watermark: datetime.datetime,
    settle: datetime.datetime,
    stats: CompactionStats,
) -> bool:
    """One group = one transaction's worth of work (the caller commits/rolls back).
    Returns True when a chunk was built (commit-worthy). Raises FamilyBusy when
    rotation (or another run) holds the family — abort the family, retry tomorrow."""
    # Crypto mutual exclusion FIRST (xact-scoped): never blocking — skip, don't queue.
    if not await acquire_family_crypto_lock(session, family_id):
        raise FamilyBusy
    bind = session.bind.engine if isinstance(session.bind, AsyncConnection) else session.bind
    async with AsyncSession(
        bind=bind, expire_on_commit=False, sync_session_class=RestoreGuardedSession
    ) as audit_session:
        async with open_family_cipher(
            session,
            family_id,
            COMPACTION_PRINCIPAL,
            reason="measurement compaction",
            audit_session=audit_session,
        ) as cipher:
            claim = (
                _group_key_filter(
                    _candidate_filter(
                        select(Measurement).where(Measurement.family_id == family_id),
                        watermark,
                        settle,
                    ),
                    group,
                )
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
            rows = list((await session.execute(claim)).scalars())
            siblings = await _sibling_chunks(session, family_id, group)
            if not rows and len(siblings) < 2:
                return False  # nothing to pack, nothing to coalesce
            if not siblings and len(rows) < MIN_READINGS_PER_CHUNK:
                stats.skipped_small += 1
                return False

            def _build() -> list[ChunkSample]:
                # Rows retain duplicate timestamps; siblings yield to rows and newer siblings.
                merged: list[ChunkSample] = []
                row_us: set[int] = set()
                for m in rows:
                    try:
                        sample = _measurement_chunk_sample(cipher, m)
                    except (InvalidTag, ValueError, KeyError, TypeError):
                        log.error("measurement_data_unreadable row=%s", m.id)
                        raise MeasurementDataUnreadable() from None
                    row_us.add(_utc_us(sample.measured_at))
                    merged.append(sample)
                taken_chunk_us: set[int] = set()
                for sib in siblings:
                    for sample in decode_chunk(cipher, sib):
                        us = _utc_us(sample.measured_at)
                        if us in row_us or us in taken_chunk_us:
                            continue
                        taken_chunk_us.add(us)
                        merged.append(sample)
                ordered_merged = sorted(merged, key=lambda s: (_utc_us(s.measured_at), s.value))
                cm_val = next(
                    (s.custom_metric for s in ordered_merged if s.custom_metric is not None), None
                )
                if cm_val is not None:
                    ordered_merged = [replace(s, custom_metric=cm_val) for s in ordered_merged]
                return ordered_merged

            merged = await asyncio.to_thread(_build)

            new_chunk = MeasurementChunk(
                id=uuid.uuid4(),  # pre-assigned so aad_context() needs no flush
                family_id=family_id,
                member_id=group.member_id,
                metric_type=group.metric_type,
                custom_metric=group.custom_metric,
                unit=group.unit,
                source=group.source,
                source_id=group.source_id,
                source_app=group.source_app,
                day=group.day,
                start_at=min(s.measured_at for s in merged),
                end_at=max(s.measured_at for s in merged),
                count=len(merged),
                payload_ciphertext=b"",
            )
            await asyncio.to_thread(
                lambda: write_measurement_value(cipher, new_chunk, samples=merged, mode="preserve")
            )

            def _verify() -> bool:
                # Decrypt + unpack what we are about to store and compare it, sample by
                # sample, against the claimed source readings — in memory, pre-commit.
                out = decode_chunk(cipher, new_chunk)
                return out == merged

            if not await asyncio.to_thread(_verify):
                stats.verify_failures += 1
                log.error(
                    "compaction verify failed family=%s member=%s metric=%s day=%s "
                    "(group rolled back)",
                    family_id,
                    group.member_id,
                    group.metric_type.value,
                    group.day,
                )
                return False  # caller rolls back the group

            for sib in siblings:
                await session.delete(sib)
            if rows:
                ids = [m.id for m in rows]
                result = await session.execute(delete(Measurement).where(Measurement.id.in_(ids)))
                if int(result.rowcount or 0) != len(ids):
                    # A claimed row vanished mid-flight — abort the group, never guess.
                    log.error("compaction rowcount mismatch family=%s day=%s", family_id, group.day)
                    stats.verify_failures += 1
                    return False
            session.add(new_chunk)

            stats.groups += 1
            stats.rows_packed += len(rows)
            stats.chunks_written += 1
            stats.coalesced += len(siblings)
            stats.packed_bytes += len(new_chunk.payload_ciphertext)
            stats.per_metric[group.metric_type.value] = stats.per_metric.get(
                group.metric_type.value, 0
            ) + len(rows)
            return True


async def _pack_groups(
    session: AsyncSession,
    family_id: uuid.UUID,
    groups: list[_Group],
    *,
    mode: str,
    watermark: datetime.datetime,
    settle: datetime.datetime,
    stats: CompactionStats,
    deadline: float | None = None,
) -> datetime.date | None:
    """Pack ``groups``, one transaction each. The day to go on from when ``deadline`` (on the
    monotonic clock) passed first, else None. It stops between days only, so a day that can't be
    packed is never the first one again. Until the deadline a busy family is tried again."""
    for done, group in enumerate(groups, start=1):
        while True:
            try:
                built = await _compact_group(
                    session,
                    family_id=family_id,
                    group=group,
                    watermark=watermark,
                    settle=settle,
                    stats=stats,
                )
            except MeasurementDataUnreadable:
                # Damaged data stays as stored and costs only its own day.
                log.error("compaction: unreadable data in family %s, one day left as is", family_id)
                built = False
            except FamilyBusy:
                if deadline is None or time.monotonic() >= deadline:
                    raise
                await session.rollback()
                await asyncio.sleep(_ON_READ_BUSY_WAIT)
                continue
            break
        if built and mode == "on":
            await session.commit()
        else:
            await session.rollback()
        if deadline is None or done == len(groups) or groups[done].day == group.day:
            continue
        if time.monotonic() >= deadline:
            return groups[done].day
    return None


async def compact_family(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    mode: str,
    now: datetime.datetime | None = None,
) -> CompactionStats:
    """Compact one family with a fresh audited lease per group transaction.
    ``mode`` is "shadow" (full pipeline, groups rolled back) or "on"."""
    stats = CompactionStats()
    settings = get_settings()
    now = now or datetime.datetime.now(tz=datetime.UTC)
    watermark, settle = _cutoffs(now)
    if not await chunks_available(session):
        return stats
    groups = await _candidate_groups(
        session,
        family_id,
        watermark,
        settle,
        settings.measurement_compact_max_groups,
        stats=stats,
    )
    if not groups:
        return stats

    # Candidate discovery is read-only; every group obtains its own current lease.
    await session.commit()
    try:
        await _pack_groups(
            session, family_id, groups, mode=mode, watermark=watermark, settle=settle, stats=stats
        )
    except FamilyBusy:
        await session.rollback()
        log.info("compaction: family %s busy (rotation or concurrent run) — skipped", family_id)

    await _record_run(session, family_id, mode, stats)
    return stats


async def _record_run(
    session: AsyncSession, family_id: uuid.UUID, mode: str, stats: CompactionStats
) -> None:
    """The run's audit row, in its own transaction, and its log line."""
    await record_audit(
        session,
        actor_type=COMPACTION_PRINCIPAL.actor_type,
        actor_id=COMPACTION_PRINCIPAL.actor_id,
        action=AuditAction.measurement_compact,
        family_id=family_id,
        reason=(
            f"{'shadow: would pack' if mode == 'shadow' else 'compacted'} "
            f"{stats.rows_packed} rows into {stats.chunks_written} chunks "
            f"({stats.coalesced} coalesced, {stats.skipped_small} small groups skipped, "
            f"{stats.verify_failures} verify failures, {stats.packed_bytes} packed bytes)"
        ),
    )
    await session.commit()
    # Tier-0-only stats (no values, no custom_metric free text — log-safety rule).
    log.info(
        "compaction family=%s mode=%s groups=%d rows=%d chunks=%d coalesced=%d "
        "small_skipped=%d verify_failures=%d packed_bytes=%d per_metric=%s",
        family_id,
        mode,
        stats.groups,
        stats.rows_packed,
        stats.chunks_written,
        stats.coalesced,
        stats.skipped_small,
        stats.verify_failures,
        stats.packed_bytes,
        stats.per_metric,
    )


async def _on_read_window_end(
    session: AsyncSession,
    family_id: uuid.UUID,
    since: datetime.date,
    watermark: datetime.datetime,
    settle: datetime.datetime,
) -> datetime.date | None:
    """The day after a window of about ``_ON_READ_WINDOW`` readings, or None at the last one."""
    nth = await session.scalar(
        _candidate_filter(
            select(Measurement.measured_at).where(
                Measurement.family_id == family_id, Measurement.measured_at >= _midnight(since)
            ),
            watermark,
            settle,
        )
        .order_by(Measurement.measured_at)
        .offset(_ON_READ_WINDOW)
        .limit(1)
    )
    return None if nth is None else _rollup_day(nth) + datetime.timedelta(days=1)


async def pack_on_read(session: AsyncSession, family_id: uuid.UUID, principal: Principal) -> bool:
    """Pack some of a ``tno_v3`` family's old days with the keys of this request. Whether it did.

    The nightly job holds no key for such a family. A chart read therefore packs for about
    ``_ON_READ_SECONDS``, oldest days first, and a later read goes on from there. Once a process
    has been through every day it looks again after midnight UTC, when one more day is old enough.
    Only for a login that may write to the family, as for folding on a read, and the read goes on
    whatever happens here.

    Ends the caller's transaction, so its connection is free: call it before the request takes any
    lock or opens a cipher. The work runs in a session of its own."""
    if get_settings().measurement_compaction != "on":
        return False
    now = datetime.datetime.now(tz=datetime.UTC)
    look_at, since = _ON_READ_NEXT.get(family_id, (now, datetime.date.min))
    if now < look_at:
        return False
    custody = await session.scalar(
        select(FamilyKey.custody_mode).where(FamilyKey.family_id == family_id)
    )
    if custody != CUSTODY_TNO_V3 or not await may_write_on_read(session, family_id, principal):
        return False
    if not await chunks_available(session) or family_id in await demo_family_ids(session):
        return False
    await session.commit()

    # Set before the work, so that no other request of this process starts the same.
    _ON_READ_NEXT[family_id] = (now + _ON_READ_PAUSE, since)
    tomorrow = _midnight(now.date() + datetime.timedelta(days=1))
    deadline = time.monotonic() + _ON_READ_SECONDS
    watermark, settle = _cutoffs(now)
    stats = CompactionStats()
    async with db.SessionLocal() as own:
        try:
            while True:
                until = await _on_read_window_end(own, family_id, since, watermark, settle)
                groups = await _candidate_groups(
                    own, family_id, watermark, settle, None, since=since, until=until, stats=stats
                )
                await own.commit()
                stopped = await _pack_groups(
                    own,
                    family_id,
                    groups,
                    mode="on",
                    watermark=watermark,
                    settle=settle,
                    stats=stats,
                    deadline=deadline,
                )
                if stopped is None and until is None:
                    _ON_READ_NEXT[family_id] = (tomorrow, datetime.date.min)
                    break
                since = stopped or until or since
                _ON_READ_NEXT[family_id] = (now + _ON_READ_PAUSE, since)
                if time.monotonic() >= deadline:
                    break
        except FamilyBusy:
            await own.rollback()
        except Exception as exc:  # noqa: BLE001 -- the read itself must not fail on packing
            # It may pass, like a grant that has just expired: tried again after the pause.
            await own.rollback()
            log.warning(
                "old readings not packed on a read family=%s error=%s",
                family_id,
                type(exc).__name__,
            )
        if stats.chunks_written:
            try:
                await _record_run(own, family_id, "on", stats)
            except Exception as exc:  # noqa: BLE001 -- the days are packed; the read goes on
                log.warning(
                    "packing on a read not recorded family=%s error=%s",
                    family_id,
                    type(exc).__name__,
                )
    return stats.chunks_written > 0
