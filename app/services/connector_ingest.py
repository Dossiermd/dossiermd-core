"""Source-scoped exact-point ingestion for direct cloud connectors."""

from __future__ import annotations

import datetime
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, cast

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer
from sqlalchemy.sql.elements import ColumnElement

from app.models.family import FamilyMember
from app.models.integration import Integration
from app.models.measurement import (
    HealthDataSource,
    Measurement,
    MeasurementChunk,
    MetricType,
    ObservationSource,
    SourceKind,
)
from app.schemas import ImportRejection
from app.security.boundary import open_family_cipher, validate_family_cipher
from app.security.envelope import FamilyCipher
from app.security.principal import Principal
from app.security.tno_metadata import candidate_index_tokens, is_blinded
from app.services.health_import import DayFigure, ImportedSample, day_stamp
from app.services.integration_authority import lock_integration_actor
from app.services.measurement import (
    MeasurementDataUnreadable,
    MeasurementDraft,
    MeasurementValue,
    RollupKey,
    chunks_available,
    create_measurements_bulk,
    decrypt_measurement,
    explode_chunk,
    mark_rollups_stale,
    recompute_rollups,
    rollup_key,
)
from app.services.measurement_import import normalise_and_validate_sample
from app.services.measurement_policy import is_cumulative_metric
from app.services.measurement_units import normalise_storage_unit
from app.services.oauth_health import PROVIDER_LABELS
from app.services.profile_sync import (
    lock_measurement_families,
    mirror_measurements_bulk,
    unreplaceable_primaries,
)

logger = logging.getLogger("dossiermd.connector_ingest")

# A strict lookup may fail, but it may never silently truncate and call unseen history
# absent. The source/time/series predicates normally keep this far below the ceiling.
STRICT_HISTORY_CAP = 30_000
# One savepoint per batch: each strict ``IN (...)`` lookup stays far below asyncpg's 32,767
# bind parameters, and one refused correction cannot discard a whole 90-day pull.
PERSIST_BATCH = 5000

# The stored name of a custom series written without keys: the real one is in the ciphertext.
UNNAMED_SERIES = "h1:v3blind"

PulledSampleKey = tuple[uuid.UUID, MetricType, str | None, datetime.datetime]


@dataclass(frozen=True, slots=True)
class _StoredPulledSample:
    reading: MeasurementValue
    unit: str | None


class IncompleteDedupRead(RuntimeError):
    """Source-scoped history could not be read completely enough to deduplicate."""

    code = "incomplete_dedup_read"

    def __init__(self) -> None:
        super().__init__(self.code)


class MirrorCheckUnavailable(RuntimeError):
    """A corrected reading's copy in another family could not be checked right now."""

    code = "mirror_check_unavailable"

    def __init__(self) -> None:
        super().__init__(self.code)


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


def _day_still_running(sample: ImportedSample, now: datetime.datetime) -> bool:
    """Whether a day's total can still grow. Oura's day runs until 04:00 local time, which comes
    last at UTC-12: 16:00 UTC the next day, 30 hours after ``day_stamp``."""
    return is_cumulative_metric(sample.metric_type, sample.custom_metric) and (
        now < sample.measured_at + datetime.timedelta(hours=30)
    )


def _utc(value: datetime.datetime) -> datetime.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.UTC)
    return value.astimezone(datetime.UTC)


def _begun(sample: ImportedSample, now: datetime.datetime) -> bool:
    """Whether a whole-day figure's day has begun: at UTC+14 first, 24 hours before its
    ``day_stamp``."""
    return isinstance(sample, DayFigure) and (
        now >= sample.measured_at - datetime.timedelta(hours=24)
    )


def _placed(
    sample: ImportedSample, now: datetime.datetime
) -> tuple[datetime.datetime, datetime.date | None]:
    """The ``measured_at`` and ``total_day`` to store. Until its ``day_stamp`` a whole-day figure
    has the time of the sync, which is on that day where the person is: a provider reports a day
    only once it has begun there, and no zone's day ends before its stamp. The worker moves it
    to the stamp later (``settle_day_figures``)."""
    if isinstance(sample, DayFigure) and sample.measured_at > now:
        return now, sample.measured_at.date()
    return sample.measured_at, None


def _pulled_at(row: Measurement) -> datetime.datetime:
    """The instant a stored reading was pulled with, whenever it is placed."""
    return day_stamp(row.total_day) if row.total_day else _utc(row.measured_at)


def _key(source_id: uuid.UUID, sample: ImportedSample) -> PulledSampleKey:
    return (source_id, sample.metric_type, sample.custom_metric, _utc(sample.measured_at))


def _same_value(left: _StoredPulledSample, right: ImportedSample) -> bool:
    return (
        left.reading.value == right.value
        and left.reading.value2 == right.value2
        and left.unit == normalise_storage_unit(right.metric_type, right.unit)
    )


def _series_predicate(
    model: type[Measurement] | type[MeasurementChunk],
    samples: list[ImportedSample],
    cipher: FamilyCipher | None = None,
) -> ColumnElement[bool]:
    identities = {(sample.metric_type, sample.custom_metric) for sample in samples}
    clauses: list[ColumnElement[bool]] = []
    for metric, custom in identities:
        if custom is None:
            clauses.append(and_(model.metric_type == metric, model.custom_metric.is_(None)))
        elif cipher is not None and cipher.strict_versioned:
            tokens = candidate_index_tokens(cipher, "custom_metric", custom)
            if model is Measurement and UNNAMED_SERIES not in tokens:
                tokens.append(UNNAMED_SERIES)
            clauses.append(and_(model.metric_type == metric, model.custom_metric.in_(tokens)))
        else:
            clauses.append(and_(model.metric_type == metric, model.custom_metric == custom))
    return or_(*clauses)


def _keys_in_series(
    stored: Measurement | MeasurementChunk,
    keys: Iterable[PulledSampleKey],
    stored_names: dict[str | None, set[str | None]],
) -> set[PulledSampleKey]:
    """The keys in the series of a stored row or packed day that can't be read, by its plain
    columns. ``stored_names``: every name each pulled series may be stored under."""
    return {
        key
        for key in keys
        if key[1] == stored.metric_type and stored.custom_metric in stored_names[key[2]]
    }


async def _strict_existing(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    source_id: uuid.UUID,
    source_app: str,
    samples: list[ImportedSample],
    cipher: FamilyCipher,
    ledger_key: bytes | None = None,
) -> tuple[
    dict[PulledSampleKey, _StoredPulledSample],
    dict[PulledSampleKey, Measurement],
    set[PulledSampleKey],
    set[PulledSampleKey],
]:
    """What is stored at the samples' keys: values, raw rows, and the keys whose stored reading
    a pull can neither match nor safely correct (another unit, two readings, or one that can't be
    read). Last, the conflicts that are only possible: a row that can't be read does not say
    whether it is the sample's own reading (its custom name is only in its ciphertext, and its id
    is not the one ``ledger_key`` derives for a sample).

    A packed day that can't be read holds nothing back: a sample in its times is stored as a row,
    which wins over a packed reading of the same source, unit and instant should the day ever
    become readable. In another unit it would not win, so there the sample is a conflict."""
    validate_family_cipher(session, family_id, cipher)
    if not samples:
        return {}, {}, set(), set()
    timestamps = {_utc(sample.measured_at) for sample in samples}
    days = {at.date() for at in timestamps if at == day_stamp(at.date())}
    predicate = _series_predicate(Measurement, samples, cipher)
    raw = list(
        (
            await session.execute(
                select(Measurement)
                .where(
                    Measurement.family_id == family_id,
                    Measurement.member_id == member_id,
                    Measurement.source == ObservationSource.device,
                    Measurement.source_id == source_id,
                    Measurement.source_app == source_app,
                    Measurement.origin_id.is_(None),
                    or_(Measurement.measured_at.in_(timestamps), Measurement.total_day.in_(days)),
                    predicate,
                )
                .order_by(Measurement.id)
                .with_for_update()
                .execution_options(populate_existing=True)
                .limit(STRICT_HISTORY_CAP + 1)
            )
        ).scalars()
    )
    if len(raw) > STRICT_HISTORY_CAP:
        raise IncompleteDedupRead

    chunks: list[MeasurementChunk] = []
    if await chunks_available(session):
        chunk_predicate = _series_predicate(MeasurementChunk, samples, cipher)
        chunks = list(
            (
                await session.execute(
                    select(MeasurementChunk)
                    .where(
                        MeasurementChunk.family_id == family_id,
                        MeasurementChunk.member_id == member_id,
                        MeasurementChunk.source == ObservationSource.device,
                        MeasurementChunk.source_id == source_id,
                        MeasurementChunk.source_app == source_app,
                        MeasurementChunk.end_at >= min(timestamps),
                        MeasurementChunk.start_at <= max(timestamps),
                        chunk_predicate,
                    )
                    .limit(STRICT_HISTORY_CAP + 1)
                    .options(undefer(MeasurementChunk.payload_ciphertext))
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        )
        if len(chunks) > STRICT_HISTORY_CAP or sum(chunk.count for chunk in chunks) > (
            STRICT_HISTORY_CAP
        ):
            raise IncompleteDedupRead

    requested_units = {
        _key(source_id, sample): normalise_storage_unit(sample.metric_type, sample.unit)
        for sample in samples
    }
    values: dict[PulledSampleKey, _StoredPulledSample] = {}
    conflicts: set[PulledSampleKey] = set()
    possible: set[PulledSampleKey] = set()
    keys_at: dict[datetime.datetime, list[PulledSampleKey]] = {}
    for key in requested_units:
        keys_at.setdefault(key[3], []).append(key)
    stored_names: dict[str | None, set[str | None]] = {
        name: (
            {UNNAMED_SERIES, *candidate_index_tokens(cipher, "custom_metric", name)}
            if name is not None and cipher.strict_versioned
            else {name}
        )
        for name in {key[2] for key in requested_units}
    }
    for chunk in chunks:
        try:
            exploded = explode_chunk(cipher, chunk)
        except MeasurementDataUnreadable:
            start, end = _utc(chunk.start_at), _utc(chunk.end_at)
            within = [
                key
                for key, unit in requested_units.items()
                if start <= key[3] <= end and unit != chunk.unit
            ]
            possible |= _keys_in_series(chunk, within, stored_names)
            continue
        for reading, value in exploded:
            key = (
                source_id,
                reading.metric_type,
                reading.custom_metric,
                _utc(reading.measured_at),
            )
            if key not in requested_units:
                continue
            stored = _StoredPulledSample(value, reading.unit)
            if reading.unit != requested_units[key] or values.get(key, stored) != stored:
                conflicts.add(key)
            values[key] = stored

    own_ids = (
        {}
        if ledger_key is None
        else {
            _key(source_id, s): _ledger_row_id(
                ledger_key, _ledger_sample_key(ledger_key, source_id, s)
            )
            for s in samples
            if s.custom_metric is not None
        }
    )
    raw_by_key: dict[PulledSampleKey, Measurement] = {}
    for row in raw:
        try:
            decrypted = decrypt_measurement(cipher, row)
        except MeasurementDataUnreadable:
            held = _keys_in_series(row, keys_at.get(_pulled_at(row), ()), stored_names)
            if row.custom_metric == UNNAMED_SERIES:
                own = {key for key in held if own_ids.get(key) == row.id}
                conflicts |= own
                possible |= set() if own else held
            else:
                conflicts |= held
            continue
        effective_cm = getattr(row, "_raw_custom_metric", None) or row.custom_metric
        key = (source_id, row.metric_type, effective_cm, _pulled_at(row))
        if key not in requested_units:
            continue
        if row.unit != requested_units[key] or key in raw_by_key:
            conflicts.add(key)
        raw_by_key[key] = row
        # A raw row wins over an exact chunk atom only when the chunk has the same unit;
        # incompatible packed units are conflicts above because unit is part of read identity.
        values[key] = _StoredPulledSample(decrypted, row.unit)
    # A sample whose own reading was read, or is known to be damaged, is not in doubt.
    possible -= values.keys() | conflicts
    return values, raw_by_key, conflicts | possible, possible


async def _replaceable_mirror_keys(
    session: AsyncSession,
    *,
    source_id: uuid.UUID,
    primaries: list[Measurement],
    old_values: dict[PulledSampleKey, _StoredPulledSample],
    principal: Principal,
    acting_user_id: uuid.UUID | None,
    feature: str,
) -> tuple[dict[uuid.UUID, set[RollupKey]], set[uuid.UUID]]:
    """Lock mirrors and find any destination-local edit before primary deletion. Returns the
    destination rollups a correction touches and the primaries that must stay as they are."""
    if not primaries:
        return {}, set()
    conflicts = await unreplaceable_primaries(
        session, primaries=primaries, acting_user_id=acting_user_id, feature=feature
    )
    primary_by_id = {row.id: row for row in primaries}
    mirrors = list(
        (
            await session.execute(
                select(Measurement)
                .where(Measurement.origin_id.in_(sorted(primary_by_id.keys() - conflicts)))
                .order_by(Measurement.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    by_family: dict[uuid.UUID, list[tuple[Measurement, Measurement, MeasurementValue]]] = {}
    for mirror in mirrors:
        primary = primary_by_id[cast(uuid.UUID, mirror.origin_id)]
        old = old_values[
            (
                source_id,
                primary.metric_type,
                getattr(primary, "_raw_custom_metric", None) or primary.custom_metric,
                _pulled_at(primary),
            )
        ].reading
        if (
            mirror.metric_type != primary.metric_type
            or (
                mirror.custom_metric != primary.custom_metric
                and not (is_blinded(mirror.custom_metric) and is_blinded(primary.custom_metric))
            )
            or mirror.unit != primary.unit
            or mirror.source != primary.source
            or mirror.source_id is not None
            or mirror.source_app != primary.source_app
            # Not ``measured_at``: each family's figure moves to its stamp on its own.
            or _pulled_at(mirror) != _pulled_at(primary)
            or mirror.notes_ciphertext is not None
        ):
            conflicts.add(primary.id)
            continue
        by_family.setdefault(mirror.family_id, []).append((mirror, primary, old))

    for family_id in sorted(by_family):
        try:
            async with open_family_cipher(
                session,
                family_id,
                principal,
                reason="verify connector correction mirrors",
            ) as cipher:
                for mirror, primary, old in by_family[family_id]:
                    try:
                        mirrored = decrypt_measurement(cipher, mirror)
                    except MeasurementDataUnreadable:
                        conflicts.add(primary.id)  # a damaged copy: replacing it would lose it
                        continue
                    if mirrored.value != old.value or mirrored.value2 != old.value2:
                        conflicts.add(primary.id)
        except Exception:
            # The copies could not be read (a busy key service, say): not a verdict on any one
            # reading, so the batch is held and tried again.
            raise MirrorCheckUnavailable from None
    affected = {
        family_id: {
            rollup_key(mirror) for mirror, primary, _ in rows if primary.id not in conflicts
        }
        for family_id, rows in by_family.items()
    }
    return {family_id: keys for family_id, keys in affected.items() if keys}, conflicts


@dataclass
class PulledCounts:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    # Samples left out one by one because the reading stored at their key can't be corrected
    # safely. The stored reading stays and the cursor moves on: holding it would re-read 90
    # days on every run for as long as the reading, or the access to its copy, stays that way.
    conflicts: int = 0
    # Samples in batches a dedup/correction guard refused. The caller reports a non-zero
    # value as a cursor-holding failure (declared additive contract deviation).
    refused: int = 0


async def ensure_pull_source(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    provider: str,
) -> HealthDataSource:
    external_id = f"server_pull:{provider}"
    # Reuse the OLDEST sidecar-era row, deterministically.
    source = (
        (
            await session.execute(
                select(HealthDataSource)
                .where(
                    HealthDataSource.family_id == family_id,
                    HealthDataSource.member_id == member_id,
                    HealthDataSource.kind == SourceKind.device,
                    HealthDataSource.external_id == external_id,
                )
                .order_by(HealthDataSource.created_at, HealthDataSource.id)
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    if source is None:
        source = HealthDataSource(
            family_id=family_id,
            member_id=member_id,
            kind=SourceKind.device,
            label=PROVIDER_LABELS[provider],
            external_id=external_id,
            reading_count=0,
        )
        session.add(source)
        await session.flush()
    return source


def _series_order(sample: ImportedSample) -> tuple[str, str, datetime.datetime]:
    return (sample.metric_type.value, sample.custom_metric or "", sample.measured_at)


# --- The Tier-0 dedup ledger (tno_v3) ---------------------------------------------------------
# One row per pulled sample: HMAC(sample identity), under a key held in the KMS-wrapped
# connector credentials. It is what lets a pull with NO family keys recognise a sample it
# already stored, so BOTH paths keep it: a keyed pull that did not would have every sample of
# the overlap window re-inserted by the next keyless one.
#
# Nothing persisted is derived from a sample's VALUE. The server can always
# unwrap the dedup key, and readings have tiny value ranges, so a stored HMAC of the value (or a
# row id derived from one) let whoever runs the API recover every value by dictionary search
# with no member grant. The ledger's ``value_hmac`` column now always holds ``LEDGER_NO_VALUE``
# and a reading's id is derived from its identity alone. A keyless pull therefore cannot tell a
# vendor correction from a re-pull: a known identity is "unchanged" keyless, and only a keyed
# pull (which decrypts the stored value) applies the correction.

#: What ``IntegrationDedupLedger.value_hmac`` holds for every row (an earlier migration scrubbed the
#: value tags written before).
LEDGER_NO_VALUE = ""


async def _ledger_key(
    session: AsyncSession, integration: Integration, principal: Principal
) -> bytes:
    from app.security.opaque import b64u_decode, b64u_encode
    from app.services import oauth_health

    bundle = await oauth_health._load_bundle(session, integration, principal)
    raw_key_b64 = bundle.get(oauth_health.DEDUP_KEY)
    if raw_key_b64:
        return b64u_decode(str(raw_key_b64))
    import os

    dedup_key = os.urandom(32)
    bundle = {**bundle, oauth_health.DEDUP_KEY: b64u_encode(dedup_key)}
    await oauth_health.store_bundle(session, integration, bundle, principal)
    return dedup_key


def _ledger_sample_key(dedup_key: bytes, source_id: uuid.UUID, sample: ImportedSample) -> str:
    """The sample's identity tag (source, series, instant) — the same bytes on both paths and
    the same as when values were still recorded, so existing ledger rows keep matching."""
    import hashlib
    import hmac

    ts_iso = _utc(sample.measured_at).isoformat()
    sk_msg = (
        f"{source_id}|{sample.metric_type.value}|{sample.custom_metric or ''}|{ts_iso}".encode()
    )
    return hmac.new(dedup_key, sk_msg, hashlib.sha256).hexdigest()


def _ledger_row_id(dedup_key: bytes, key_hmac: str) -> uuid.UUID:
    """The stored reading's id, derived from its sample identity only (never its value), so a
    keyed pull can recognise a reading the person moved to another time."""
    import hashlib
    import hmac

    message = f"dm-blind-row-v3|{key_hmac}".encode("ascii")
    digest = bytearray(hmac.new(dedup_key, message, hashlib.sha256).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x40
    digest[8] = (digest[8] & 0x3F) | 0x80
    return uuid.UUID(bytes=bytes(digest))


def _pre_fix_row_ids(
    dedup_key: bytes, key_hmac: str, sample: ImportedSample
) -> tuple[uuid.UUID, uuid.UUID]:
    """The value-derived ids of readings stored under the older derivation (bound and legacy tag).

    Computed in memory by a KEYED pull only, to recognise such a reading after the person
    moved it; nothing value-derived is written any more."""
    import hashlib
    import hmac

    unit = normalise_storage_unit(sample.metric_type, sample.unit)
    tags = (
        f"dm-ledger-v2|{key_hmac}|{sample.value}|{sample.value2}|{unit}",
        f"{sample.value}|{sample.value2}|{unit}",
    )
    ids = []
    for tag in tags:
        val_hmac = hmac.new(dedup_key, tag.encode(), hashlib.sha256).hexdigest()
        digest = bytearray(
            hmac.new(
                dedup_key, f"dm-blind-row|{key_hmac}|{val_hmac}".encode("ascii"), hashlib.sha256
            ).digest()[:16]
        )
        digest[6] = (digest[6] & 0x0F) | 0x40
        digest[8] = (digest[8] & 0x3F) | 0x80
        ids.append(uuid.UUID(bytes=bytes(digest)))
    return ids[0], ids[1]


async def _load_ledger(
    session: AsyncSession, integration: Integration, key_hmacs: list[str]
) -> dict[str, Any]:
    from app.models.integration import IntegrationDedupLedger

    existing: dict[str, Any] = {}
    for offset in range(0, len(key_hmacs), 500):
        rows = (
            await session.execute(
                select(IntegrationDedupLedger).where(
                    IntegrationDedupLedger.integration_id == integration.id,
                    IntegrationDedupLedger.sample_key_hmac.in_(key_hmacs[offset : offset + 500]),
                )
            )
        ).scalars()
        for r in rows:
            existing[r.sample_key_hmac] = r
    return existing


async def _record_ledger(
    session: AsyncSession,
    integration: Integration,
    dedup_key: bytes,
    source_id: uuid.UUID,
    samples: list[ImportedSample],
) -> None:
    """Record the identities of samples that are now stored (no value is ever recorded)."""
    from app.models.integration import IntegrationDedupLedger

    keys = [_ledger_sample_key(dedup_key, source_id, s) for s in samples]
    existing = await _load_ledger(session, integration, keys)
    for sk in dict.fromkeys(keys):
        prev = existing.get(sk)
        if prev is None:
            session.add(
                IntegrationDedupLedger(
                    family_id=integration.family_id,
                    integration_id=integration.id,
                    sample_key_hmac=sk,
                    value_hmac=LEDGER_NO_VALUE,
                )
            )
        elif prev.value_hmac != LEDGER_NO_VALUE:
            prev.value_hmac = LEDGER_NO_VALUE
    await session.flush()


async def _persist_batch(
    session: AsyncSession,
    *,
    integration: Integration,
    principal: Principal,
    provider: str,
    source: HealthDataSource,
    member: FamilyMember | None,
    cipher: FamilyCipher,
    batch: list[ImportedSample],
    now: datetime.datetime,
    ledger_key: bytes | None = None,
) -> tuple[int, int, int, int]:
    """Write one bounded batch; the caller owns its savepoint. Returns
    created/updated/unchanged/conflicts.

    ``ledger_key`` (a ``tno_v3`` family) keeps the dedup ledger in step: every sample identity
    of the batch is recorded (never its value) when the batch returns, created, corrected,
    unchanged or in conflict (a reading is stored at that identity too), but not one whose
    conflict is only possible (``_strict_existing``).
    """
    label = PROVIDER_LABELS[provider]
    existing, raw_by_key, conflicts, possible = await _strict_existing(
        session,
        family_id=integration.family_id,
        member_id=integration.member_id,
        source_id=source.id,
        source_app=label,
        samples=batch,
        cipher=cipher,
        ledger_key=ledger_key,
    )
    created = updated = unchanged = 0
    desired: dict[PulledSampleKey, ImportedSample] = {}
    for sample in batch:
        key = _key(source.id, sample)
        if key in conflicts:
            continue
        old = existing.get(key)
        if old is None:
            created += 1
        elif _same_value(old, sample):
            unchanged += 1
            continue
        else:
            updated += 1
        desired[key] = sample
    # Before any row id is chosen: a reading that has to stay keeps its id.
    destination_keys, kept = await _replaceable_mirror_keys(
        session,
        source_id=source.id,
        primaries=[raw_by_key[key] for key in desired if key in raw_by_key],
        old_values=existing,
        principal=principal,
        acting_user_id=integration.connected_by_user_id,
        feature=f"integration_{provider}",
    )
    for key in list(desired):
        if key in raw_by_key and raw_by_key[key].id in kept:
            del desired[key]
            conflicts.add(key)
            updated -= 1
    row_ids: dict[PulledSampleKey, uuid.UUID | None] = {}
    if ledger_key is not None:
        sample_keys = {
            key: _ledger_sample_key(ledger_key, source.id, sample)
            for key, sample in desired.items()
        }
        row_ids = {key: _ledger_row_id(ledger_key, sk) for key, sk in sample_keys.items()}
        # A derived id names one sample identity. It can already be taken when the person
        # moved that reading to another time: the reading is no longer at this key, so it
        # looks new here, but re-inserting it would collide on the primary key and fail the
        # whole pull. A reading stored under the older derivation carries a value-derived id.
        pre_fix_ids = {
            key: _pre_fix_row_ids(ledger_key, sample_keys[key], sample)
            for key, sample in desired.items()
            if key not in existing
        }
        replaced_ids = {raw_by_key[key].id for key in desired if key in raw_by_key}
        candidates = {rid for rid in row_ids.values() if rid is not None} | {
            rid for ids in pre_fix_ids.values() for rid in ids
        }
        taken = (
            set(
                (
                    await session.scalars(
                        select(Measurement.id).where(Measurement.id.in_(sorted(candidates)))
                    )
                ).all()
            )
            - replaced_ids
        )
        for key in list(desired):
            if row_ids[key] not in taken and not taken.intersection(pre_fix_ids.get(key, ())):
                continue
            if key in existing:
                # A correction: the new row cannot reuse the taken id; give it a fresh one.
                row_ids[key] = None
            else:
                # The person moved this sample's reading: keep their edit, as the keyless path
                # does through the ledger.
                del desired[key]
                created -= 1
                unchanged += 1
    # A figure corrected before its stamp keeps the time it was first stored at, so the reading
    # never leaves the UTC day whose summary counts it.
    placed = {
        key: (_utc(raw_by_key[key].measured_at), raw_by_key[key].total_day)
        if key in raw_by_key
        else _placed(sample, now)
        for key, sample in desired.items()
    }
    replacing = [raw_by_key[key] for key in desired if key in raw_by_key]
    for row in replacing:
        await session.delete(row)
    await session.flush()
    drafts = [
        MeasurementDraft(
            member_id=integration.member_id,
            metric_type=sample.metric_type,
            unit=sample.unit,
            measured_at=placed[key][0],
            total_day=placed[key][1],
            # A provider correction replaces the primary atom; the patient's note on it survives.
            reading=MeasurementValue(
                sample.value,
                sample.value2,
                existing[key].reading.notes if key in existing else None,
            ),
            source=ObservationSource.device,
            source_id=source.id,
            source_app=label,
            custom_metric=sample.custom_metric,
            row_id=row_ids.get(key),
        )
        for key, sample in desired.items()
    ]
    rows = await create_measurements_bulk(
        session,
        family_id=integration.family_id,
        drafts=drafts,
        write_mode="ingest",
        principal=principal,
        reason=f"sync {provider} readings",
        cipher=cipher,
    )
    if member is not None and member.user_id is not None:
        await mirror_measurements_bulk(
            session,
            # Primary annotations stay local: a correction never newly propagates a note.
            primaries=[
                (row, member, MeasurementValue(draft.reading.value, draft.reading.value2, None))
                for row, draft in zip(rows, drafts, strict=True)
            ],
            principal=principal,
            acting_user_id=integration.connected_by_user_id,
            feature=f"integration_{provider}",
        )
    for family_id, keys in destination_keys.items():
        await recompute_rollups(session, family_id=family_id, keys=keys, principal=principal)
    if ledger_key is not None:
        stored = [sample for sample in batch if _key(source.id, sample) not in possible]
        await _record_ledger(session, integration, ledger_key, source.id, stored)
    return created, updated, unchanged, len(conflicts)


async def _persist_blind_tno_samples(
    session: AsyncSession,
    *,
    integration: Integration,
    principal: Principal,
    provider: str,
    source: HealthDataSource,
    ordered: list[ImportedSample],
    now: datetime.datetime,
    counts: PulledCounts,
) -> PulledCounts:
    """Zero-vault-decrypt overlap deduplication + ``Envelope v3`` append for offline TNO syncs.

    A sample whose identity the ledger already holds is "unchanged": without keys a vendor
    correction cannot be told from a re-pull (no value is recorded), so it waits for a keyed
    pull, which compares the decrypted stored value. Nothing stored is ever replaced here."""
    from app.audit.log import AuditDetails, record_audit
    from app.models.audit import AuditAction
    from app.models.integration import IntegrationDedupLedger
    from app.security.boundary import open_public_family_cipher
    from app.services.measurement import write_measurement_value

    dedup_key = await _ledger_key(session, integration, principal)

    sample_keys = [(s, _ledger_sample_key(dedup_key, source.id, s)) for s in ordered]
    existing_ledger = await _load_ledger(session, integration, [sk for _, sk in sample_keys])
    fresh: list[tuple[ImportedSample, str]] = []
    for s, sk in sample_keys:
        if sk in existing_ledger:
            counts.unchanged += 1
        else:
            fresh.append((s, sk))
    if fresh:
        # A row already holding a derived id is a reading this integration stored without a
        # ledger entry; never collide with it.
        taken = set(
            (
                await session.scalars(
                    select(Measurement.id).where(
                        Measurement.id.in_(sorted(_ledger_row_id(dedup_key, sk) for _, sk in fresh))
                    )
                )
            ).all()
        )
        counts.unchanged += sum(1 for _, sk in fresh if _ledger_row_id(dedup_key, sk) in taken)
        fresh = [(s, sk) for s, sk in fresh if _ledger_row_id(dedup_key, sk) not in taken]
    if not fresh:
        return counts

    label = PROVIDER_LABELS[provider]
    new_measurements: list[Measurement] = []
    async with open_public_family_cipher(
        session, integration.family_id, member_id=integration.member_id
    ) as pub_cipher:
        for s, sk in fresh:
            measured_at, total_day = _placed(s, now)
            m = Measurement(
                id=_ledger_row_id(dedup_key, sk),
                family_id=integration.family_id,
                member_id=integration.member_id,
                metric_type=s.metric_type,
                custom_metric=s.custom_metric if s.metric_type == MetricType.other else None,
                unit=s.unit,
                measured_at=measured_at,
                total_day=total_day,
                source=ObservationSource.device,
                source_id=source.id,
                source_app=label,
                value_ciphertext=b"",
            )
            write_measurement_value(
                cast(FamilyCipher, pub_cipher),
                m,
                reading=MeasurementValue(s.value, s.value2, None),
                mode="ingest",
            )
            new_measurements.append(m)
            counts.created += 1
            session.add(
                IntegrationDedupLedger(
                    family_id=integration.family_id,
                    integration_id=integration.id,
                    sample_key_hmac=sk,
                    value_hmac=LEDGER_NO_VALUE,
                )
            )
        session.add_all(new_measurements)
        await session.flush()

    await mark_rollups_stale(
        session,
        integration.family_id,
        since=min(_utc(m.measured_at).date() for m in new_measurements),
    )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.measurement_create,
        family_id=integration.family_id,
        details=AuditDetails(count=len(new_measurements)),
    )
    integration.reading_count += counts.created
    source.reading_count += counts.created
    await session.flush()
    return counts


def _waiting_day_figures() -> tuple[ColumnElement[bool], ...]:
    """Cloud figures stored ahead of their ``day_stamp`` (``_placed``). The label tells them from a
    phone's running totals, also in a copy or an imported archive, which name no connection."""
    return (
        Measurement.total_day.is_not(None),
        Measurement.source == ObservationSource.device,
        Measurement.source_app.in_(PROVIDER_LABELS.values()),
    )


async def families_with_day_figures_due(session: AsyncSession) -> list[uuid.UUID]:
    # A stamp is 10:00 UTC on its day, so the figures due are those up to ``last_due``.
    last_due = (_now() - datetime.timedelta(hours=10)).date()
    return list(
        await session.scalars(
            select(Measurement.family_id)
            .where(*_waiting_day_figures(), Measurement.total_day <= last_due)
            .distinct()
        )
    )


async def settle_day_figures(session: AsyncSession, family_id: uuid.UUID) -> int:
    """Move a family's whole-day figures to their ``day_stamp`` once it has passed, whether or not
    the connection still exists. Needs no keys: the time is a plain column. A reading a person
    moved has no ``total_day`` any more and stays."""
    await lock_measurement_families(session, family_id=family_id, user_id=None)
    now = _now()
    waiting = await session.scalars(
        select(Measurement)
        .where(Measurement.family_id == family_id, *_waiting_day_figures())
        .execution_options(populate_existing=True)
    )
    due = [
        row
        for row in waiting
        # A running total is never stored early (``_day_still_running``): one here was uploaded
        # under a cloud label, and its ``total_day`` keeps the day to one row.
        if _pulled_at(row) <= now and not is_cumulative_metric(row.metric_type, row.custom_metric)
    ]
    if not due:
        return 0
    since = min(_utc(row.measured_at).date() for row in due)
    for row in due:
        row.measured_at, row.total_day = _pulled_at(row), None
        since = min(since, row.measured_at.date())
    await session.flush()
    await mark_rollups_stale(session, family_id, since=since)
    return len(due)


async def persist_pulled_samples(
    session: AsyncSession,
    *,
    integration: Integration,
    principal: Principal,
    provider: str,
    samples: list[ImportedSample],
) -> PulledCounts:
    counts = PulledCounts()
    if await lock_integration_actor(session, integration) is None:
        counts.refused = len(samples)
        return counts
    incoming: dict[tuple[MetricType, str | None, datetime.datetime], ImportedSample] = {}
    # The same no-future rule as ``MeasurementCreate._not_in_future``,
    # so a vendor clock ahead of real time never poses as the latest reading. A whole-day figure
    # is let in once its day has begun, and is stored no later than now (``_placed``).
    now = _now()
    latest_allowed = now + datetime.timedelta(minutes=5)
    for sample in samples:
        checked = normalise_and_validate_sample(sample)
        if isinstance(checked, ImportRejection):
            counts.skipped += 1
            continue
        admitted = replace(checked, measured_at=_utc(checked.measured_at))
        if admitted.measured_at > latest_allowed and not _begun(admitted, now):
            counts.skipped += 1
            continue
        # The same instant twice in one pull: the later value wins, across batch boundaries too.
        incoming[(admitted.metric_type, admitted.custom_metric, admitted.measured_at)] = admitted
    if not incoming:
        return counts
    ordered = sorted(incoming.values(), key=_series_order)
    source = await ensure_pull_source(
        session,
        family_id=integration.family_id,
        member_id=integration.member_id,
        provider=provider,
    )
    member = await session.get(FamilyMember, integration.member_id)
    # Corrections also refresh old mirrors after membership ends. Freeze the whole
    # pull's destination set before any per-batch row locks or rollup refreshes.
    primary_ids = select(Measurement.id).where(
        Measurement.family_id == integration.family_id,
        Measurement.source_id == source.id,
        Measurement.origin_id.is_(None),
    )
    mirror_families = (
        await session.scalars(
            select(Measurement.family_id).where(Measurement.origin_id.in_(primary_ids)).distinct()
        )
    ).all()
    await lock_measurement_families(
        session,
        family_id=integration.family_id,
        user_id=member.user_id if member else None,
        extra_family_ids=mirror_families,
    )
    from app.security.grant_context import has_active_vault_bundle_or_grant

    # A pull without keys never replaces a stored reading, so a day's steps or calories are
    # stored once, when the day is over. A pull with keys waits too: the next one may have none.
    final = [sample for sample in ordered if not _day_still_running(sample, now)]
    counts.skipped += len(ordered) - len(final)
    ordered = final
    if not ordered:
        return counts
    if not has_active_vault_bundle_or_grant(integration.family_id):
        return await _persist_blind_tno_samples(
            session,
            integration=integration,
            principal=principal,
            provider=provider,
            source=source,
            ordered=ordered,
            now=now,
            counts=counts,
        )
    # A keyed pull keeps the same dedup ledger the keyless path reads.
    ledger_key = await _ledger_key(session, integration, principal)
    # One boundary open (one key_unwrap audit row, outside every savepoint) for the whole pull.
    async with open_family_cipher(
        session, integration.family_id, principal, reason=f"sync {provider} readings"
    ) as cipher:
        for offset in range(0, len(ordered), PERSIST_BATCH):
            batch = ordered[offset : offset + PERSIST_BATCH]
            try:
                async with session.begin_nested():
                    created, updated, unchanged, conflicts = await _persist_batch(
                        session,
                        integration=integration,
                        principal=principal,
                        provider=provider,
                        source=source,
                        member=member,
                        cipher=cipher,
                        batch=batch,
                        now=now,
                        ledger_key=ledger_key,
                    )
            except (IncompleteDedupRead, MirrorCheckUnavailable) as exc:
                counts.refused += len(batch)
                logger.warning(
                    "connector batch refused (%s, %s): %s", provider, integration.id, exc.code
                )
                continue
            counts.created += created
            counts.updated += updated
            counts.unchanged += unchanged
            counts.conflicts += conflicts
    if counts.conflicts:
        logger.warning(
            "connector readings left as stored (%s, %s): %d",
            provider,
            integration.id,
            counts.conflicts,
        )
    integration.reading_count += counts.created
    source.reading_count += counts.created
    await session.flush()
    return counts
