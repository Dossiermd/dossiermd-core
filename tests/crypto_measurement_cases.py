"""Real import/chunk/rollup and cross-family writers for the transaction matrix."""

import datetime
import json
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.models.family import FamilyMember, Membership, Role
from app.models.import_run import ImportRun
from app.models.measurement import (
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MetricType,
    ObservationSource,
)
from app.models.record import MedicalRecord
from app.models.share import SharedRecord
from app.models.user import User
from app.schemas import ImportLimits
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_locks
from app.security.principal import Principal
from app.services.health_import import ImportedSample
from app.services.measurement_codec import ChunkSample, pack_samples


def _writers():
    from tests import crypto_write_cases

    return crypto_write_cases


def _samples():
    start = _writers().TAKEN_AT
    return [
        ChunkSample(
            start + datetime.timedelta(minutes=5 * index),
            70.0,
            None,
            canonical_value=70.0,
            canonical_unit="kg",
            canonical_status="ready",
            canonical_version=1,
            original_unit="kg",
        )
        for index in range(24)
    ]


async def _raw_cells(session, seed):
    writers = _writers()
    rows = list(
        await session.scalars(select(Measurement).where(Measurement.family_id == seed.family_id))
    )
    return [
        writers.EncryptedCell(
            Measurement,
            row.id,
            "value_ciphertext",
            row.aad_context("value_ciphertext"),
            b'{"value": 70.0, "value2": null}',
        )
        for row in rows
    ]


async def _rollup_cells(session, seed, *, samples=None, source="device", family_id=None):
    writers = _writers()
    samples = _samples() if samples is None else samples
    family_id = family_id or seed.family_id
    rows = list(
        await session.scalars(
            select(MeasurementDailyRollup).where(MeasurementDailyRollup.family_id == family_id)
        )
    )
    cells = []
    for row in rows:
        subset = (
            samples
            if row.grain == "day"
            else [sample for sample in samples if sample.measured_at.hour == row.hour]
        )
        assert subset
        count = len(subset)
        stamp = subset[0].measured_at.isoformat()
        payload = {
            "sum": 70.0 * count,
            "total": 70.0 * count,
            "min": 70.0,
            "max": 70.0,
            "first": 70.0,
            "last": 70.0,
            "m2": 0.0,
            "sum2": 4900.0 * count,
            "min_at": stamp,
            "max_at": stamp,
            "count": count,
            "v": 4,
            "n_total": count,
            "excluded_unconvertible": 0,
            "units": {"kg": count},
            "status": "ready",
            "input_units": {"kg": count},
            "original_units": {"kg": count},
            "sources": [source],
        }
        cells.append(
            writers.EncryptedCell(
                MeasurementDailyRollup,
                row.id,
                "payload_ciphertext",
                row.aad_context("payload_ciphertext"),
                json.dumps(payload).encode(),
                family_id=family_id,
            )
        )
    assert len(cells) == 3  # one UTC day, and the noon / 13:00 hour buckets
    return cells


async def _write_raw(session, seed):
    from app.services.measurement import (
        MeasurementDraft,
        MeasurementValue,
        create_measurements_bulk,
    )

    writers = _writers()
    rows = await create_measurements_bulk(
        session,
        family_id=seed.family_id,
        principal=writers.PRINCIPAL,
        drafts=[
            MeasurementDraft(
                member_id=seed.member_id,
                metric_type=MetricType.weight,
                unit="kg",
                measured_at=sample.measured_at,
                reading=MeasurementValue(70.0, None, None),
                source=ObservationSource.device,
            )
            for sample in _samples()
        ],
        reason="synthetic chunk source",
    )
    for row in rows:
        row.created_at = writers.CREATED_AT
    await session.flush()
    return await _raw_cells(session, seed) + await _rollup_cells(session, seed)


async def prepare_raw(session, seed):
    seed.controls.extend(await _write_raw(session, seed))


async def _chunk_cells(session, seed, *, samples=None):
    writers = _writers()
    samples = _samples() if samples is None else samples
    rows = list(
        await session.scalars(
            select(MeasurementChunk).where(MeasurementChunk.family_id == seed.family_id)
        )
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.count == len(samples)
    return [
        writers.EncryptedCell(
            MeasurementChunk,
            row.id,
            "payload_ciphertext",
            row.aad_context("payload_ciphertext"),
            pack_samples(samples),
        )
    ]


async def prepare_chunk(session, seed):
    from app.services.measurement_compaction import compact_family

    await _write_raw(session, seed)
    await session.commit()
    stats = await compact_family(
        session,
        seed.family_id,
        mode="on",
        now=datetime.datetime(2026, 5, 15, 12, tzinfo=datetime.UTC),
    )
    assert stats.rows_packed == 24
    cells = await _chunk_cells(session, seed)
    seed.rows["chunk"] = cells[0].row_id
    seed.controls.extend(cells + await _rollup_cells(session, seed))


def _late_samples():
    return sorted(
        _samples()
        + [
            ChunkSample(
                _writers().TAKEN_AT + datetime.timedelta(minutes=2),
                70.0,
                None,
                canonical_value=70.0,
                canonical_unit="kg",
                canonical_status="ready",
                canonical_version=1,
                original_unit="kg",
            )
        ],
        key=lambda sample: sample.measured_at,
    )


async def prepare_coalesce(session, seed):
    from app.services.measurement import MeasurementValue, create_measurement

    writers = _writers()
    await prepare_chunk(session, seed)
    row = await create_measurement(
        session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        metric_type=MetricType.weight,
        unit="kg",
        measured_at=writers.TAKEN_AT + datetime.timedelta(minutes=2),
        reading=MeasurementValue(70.0, None, None),
        source=ObservationSource.device,
        principal=writers.PRINCIPAL,
    )
    row.created_at = writers.CREATED_AT
    await session.flush()
    seed.controls[:] = [cell for cell in seed.controls if cell.model is MeasurementChunk]
    seed.controls.extend(
        await _raw_cells(session, seed)
        + await _rollup_cells(session, seed, samples=_late_samples())
    )


async def write_chunk_rewrite(session, seed):
    from app.services.measurement import _refresh_rollups, rewrite_chunk

    writers = _writers()
    async with open_family_cipher(
        session, seed.family_id, writers.PRINCIPAL, reason="synthetic chunk rewrite"
    ) as cipher:
        chunk = await session.get(MeasurementChunk, seed.rows["chunk"])
        await rewrite_chunk(session, cipher=cipher, chunk=chunk, samples=_samples()[1:])
        await session.flush()
        await _refresh_rollups(
            session,
            family_id=seed.family_id,
            cipher=cipher,
            keys={(seed.member_id, MetricType.weight, None, writers.DAY)},
            principal=writers.PRINCIPAL,
        )
    return await _chunk_cells(session, seed, samples=_samples()[1:]) + await _rollup_cells(
        session, seed, samples=_samples()[1:]
    )


async def write_chunk_extract(session, seed):
    from app.services.measurement import extract_chunk_reading

    writers = _writers()
    chunk = await session.scalar(
        select(MeasurementChunk)
        .where(MeasurementChunk.id == seed.rows["chunk"])
        .options(undefer(MeasurementChunk.payload_ciphertext))
    )
    row, reading = await extract_chunk_reading(
        session,
        family_id=seed.family_id,
        chunk=chunk,
        index=0,
        updates={"notes": "Synthetic edited reading"},
        principal=writers.PRINCIPAL,
    )
    assert reading.value == 70.0
    cells = [
        writers.EncryptedCell(
            Measurement,
            row.id,
            "value_ciphertext",
            row.aad_context("value_ciphertext"),
            b'{"value": 70.0, "value2": null}',
        ),
        writers.EncryptedCell(
            Measurement,
            row.id,
            "notes_ciphertext",
            row.aad_context("notes_ciphertext"),
            b"Synthetic edited reading",
        ),
    ]
    return (
        cells
        + await _chunk_cells(session, seed, samples=_samples()[1:])
        + await _rollup_cells(session, seed)
    )


async def write_chunk_delete(session, seed):
    from app.services.measurement import delete_chunk_reading

    writers = _writers()
    chunk = await session.scalar(
        select(MeasurementChunk)
        .where(MeasurementChunk.id == seed.rows["chunk"])
        .options(undefer(MeasurementChunk.payload_ciphertext))
    )
    await delete_chunk_reading(
        session, family_id=seed.family_id, chunk=chunk, index=0, principal=writers.PRINCIPAL
    )
    return await _chunk_cells(session, seed, samples=_samples()[1:]) + await _rollup_cells(
        session, seed, samples=_samples()[1:]
    )


async def write_rollup_refresh(session, seed):
    from app.services.measurement import _refresh_rollups

    writers = _writers()
    async with open_family_cipher(
        session, seed.family_id, writers.PRINCIPAL, reason="synthetic rollup refresh"
    ) as cipher:
        await _refresh_rollups(
            session,
            family_id=seed.family_id,
            cipher=cipher,
            keys={(seed.member_id, MetricType.weight, None, writers.DAY)},
            principal=writers.PRINCIPAL,
        )
    return await _rollup_cells(session, seed)


async def _owned(session, seed, target_models, call):
    writers = _writers()
    with writers.writer_commit_fault(session, seed, target_models) as evidence:
        try:
            result = await call()
        except RuntimeError:
            # Repair/backfill contain failure text at their public service boundary.
            # Accept only the injected failure after witnessed real target DML.
            if not evidence.aborted:
                raise
            assert writers.WRITE_COMMIT_OUTCOME.get() == "rollback"
            assert evidence.wrote_target and evidence.aborted
            await session.rollback()
            return False, None
    return True, result


async def write_compaction(session, seed):
    from app.services.measurement_compaction import compact_family

    okay, stats = await _owned(
        session,
        seed,
        (MeasurementChunk,),
        lambda: compact_family(
            session,
            seed.family_id,
            mode="on",
            now=datetime.datetime(2026, 5, 15, 12, tzinfo=datetime.UTC),
        ),
    )
    if not okay or stats.rows_packed == 0:  # real nonblocking busy skip
        return []
    assert stats.rows_packed == 24 and stats.chunks_written == 1
    return await _chunk_cells(session, seed) + await _rollup_cells(session, seed)


async def write_coalesce(session, seed):
    from app.services.measurement_compaction import compact_family

    okay, stats = await _owned(
        session,
        seed,
        (MeasurementChunk,),
        lambda: compact_family(
            session,
            seed.family_id,
            mode="on",
            now=datetime.datetime(2026, 5, 15, 12, tzinfo=datetime.UTC),
        ),
    )
    if not okay or stats.rows_packed == 0:
        return []
    assert stats.rows_packed == 1 and stats.coalesced == 1 and stats.chunks_written == 1
    return await _chunk_cells(session, seed, samples=_late_samples()) + await _rollup_cells(
        session, seed, samples=_late_samples()
    )


async def write_backfill(session, seed):
    from app.services.measurement import backfill_rollups

    writers = _writers()
    okay, count = await _owned(
        session,
        seed,
        (MeasurementDailyRollup,),
        lambda: backfill_rollups(
            session, seed.family_id, writers.PRINCIPAL, since=writers.DAY, window_days=1
        ),
    )
    if not okay or count == 0:  # real nonblocking busy skip
        return []
    assert count == 1
    return await _rollup_cells(session, seed)


async def write_backfill_transactional(session, seed):
    from app.services.measurement import backfill_rollups

    writers = _writers()
    count = await backfill_rollups(
        session,
        seed.family_id,
        writers.PRINCIPAL,
        since=writers.DAY,
        window_days=1,
        commit=False,
    )
    if count == 0:
        return []
    assert count == 1
    return await _rollup_cells(session, seed)


async def write_stage_import(session, seed):
    from app.services.measurement_import import stage_import

    writers = _writers()
    sample = ImportedSample(
        MetricType.weight, 70.0, None, "kg", writers.TAKEN_AT, None, "Synthetic imported note"
    )
    async with open_family_cipher(
        session, seed.family_id, writers.PRINCIPAL, reason="synthetic file import stage"
    ) as cipher:
        preview = await stage_import(
            session,
            family_id=seed.family_id,
            member_id=seed.member_id,
            cipher=cipher,
            requested_by=seed.rows.get("actor"),
            format="csv",
            detection="certain",
            filename="synthetic.csv",
            samples=[sample],
            parse_errors=[],
            limits=ImportLimits(max_import_rows=100, max_parse_rows=100, max_upload_mb=5),
            now=writers.CREATED_AT,
        )
    row = await session.get(ImportRun, preview.run_id)
    expected = [
        {
            "m": "weight",
            "v": 70.0,
            "v2": None,
            "u": "kg",
            "t": "2026-01-15T12:00:00+00:00",
            "c": None,
            "n": "Synthetic imported note",
        }
    ]
    return [
        writers.EncryptedCell(
            ImportRun,
            row.id,
            "staged_ciphertext",
            row.aad_context("staged_ciphertext"),
            json.dumps(expected).encode(),
        ),
        writers.EncryptedCell(
            ImportRun,
            row.id,
            "errors_ciphertext",
            row.aad_context("errors_ciphertext"),
            b'{"version": 2, "warnings": [], "errors": [], "rejected": [], "issues": []}',
        ),
    ]


async def prepare_import(session, seed):
    from tests.crypto_route_cases import _actor

    await _actor(session, seed)
    cells = await write_stage_import(session, seed)
    seed.rows["import"] = cells[0].row_id
    seed.controls.extend(cells)


async def write_commit_import(session, seed):
    from app.services.measurement_import import commit_import

    writers = _writers()
    result = await commit_import(
        session,
        run_id=seed.rows["import"],
        family_id=seed.family_id,
        principal=Principal.user(str(seed.rows["actor"])),
        acting_user_id=seed.rows["actor"],
        now=writers.CREATED_AT + datetime.timedelta(minutes=1),
    )
    assert result.created == 1 and result.duplicates == 0
    rows = list(
        await session.scalars(select(Measurement).where(Measurement.family_id == seed.family_id))
    )
    assert len(rows) == 1
    row = rows[0]
    run = await session.get(ImportRun, seed.rows["import"])
    assert run.status == "completed"
    return [
        writers.EncryptedCell(
            Measurement,
            row.id,
            "value_ciphertext",
            row.aad_context("value_ciphertext"),
            b'{"value": 70.0, "value2": null}',
        ),
        writers.EncryptedCell(
            Measurement,
            row.id,
            "notes_ciphertext",
            row.aad_context("notes_ciphertext"),
            b"Synthetic imported note",
        ),
        writers.EncryptedCell(
            ImportRun,
            run.id,
            "staged_ciphertext",
            run.aad_context("staged_ciphertext"),
            b"",
            encrypted=False,
        ),
    ]


async def prepare_two_families(session, seed):
    writers = _writers()
    # Every KDF finishes with no retained source/destination transaction or family lock.
    await session.commit()
    other = await writers.seed_crypto_family(session)
    await session.commit()
    await acquire_family_crypto_locks(session, (seed.family_id, other.family_id))
    actor = uuid4()
    session.add(
        User(
            id=actor,
            email=f"mirror-{actor}@example.com",
            password_hash="unused",
            display_name="Synthetic subject",
        )
    )
    await session.flush()
    for family_id, member_id in (
        (seed.family_id, seed.member_id),
        (other.family_id, other.member_id),
    ):
        session.add(Membership(family_id=family_id, user_id=actor, role=Role.owner))
        member = await session.get(FamilyMember, member_id)
        member.user_id, member.is_self = actor, True
    await session.flush()
    seed.rows.update(other_family=other.family_id, other_member=other.member_id, actor=actor)


async def prepare_profile(session, seed):
    from app.services.measurement import MeasurementValue, create_measurement

    writers = _writers()
    await prepare_two_families(session, seed)
    row = await create_measurement(
        session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        metric_type=MetricType.weight,
        unit="kg",
        measured_at=writers.TAKEN_AT,
        reading=MeasurementValue(70.0, None, "Synthetic mirror note"),
        principal=writers.PRINCIPAL,
    )
    seed.rows["primary"] = row.id
    seed.controls.extend(
        [
            writers.EncryptedCell(
                Measurement,
                row.id,
                "value_ciphertext",
                row.aad_context("value_ciphertext"),
                b'{"value": 70.0, "value2": null}',
            ),
            writers.EncryptedCell(
                Measurement,
                row.id,
                "notes_ciphertext",
                row.aad_context("notes_ciphertext"),
                b"Synthetic mirror note",
            ),
        ]
    )


async def _mirror_cells(session, seed):
    writers = _writers()
    row = await session.scalar(
        select(Measurement).where(
            Measurement.family_id == seed.rows["other_family"],
            Measurement.origin_id == seed.rows["primary"],
        )
    )
    assert row is not None and row.member_id == seed.rows["other_member"]
    return [
        writers.EncryptedCell(
            Measurement,
            row.id,
            "value_ciphertext",
            row.aad_context("value_ciphertext"),
            b'{"value": 70.0, "value2": null}',
            family_id=seed.rows["other_family"],
        ),
        writers.EncryptedCell(
            Measurement,
            row.id,
            "notes_ciphertext",
            row.aad_context("notes_ciphertext"),
            b"Synthetic mirror note",
            family_id=seed.rows["other_family"],
        ),
    ]


async def write_profile_mirror(session, seed, *, bulk=False):
    from app.services.measurement import MeasurementValue
    from app.services.profile_sync import (
        acquire_member_mirror_crypto_locks,
        mirror_measurement,
        mirror_measurements_bulk,
    )

    writers = _writers()
    await acquire_member_mirror_crypto_locks(session, seed.family_id, seed.member_id)
    primary = await session.get(Measurement, seed.rows["primary"])
    member = await session.get(FamilyMember, seed.member_id)
    reading = MeasurementValue(70.0, None, "Synthetic mirror note")
    if bulk:
        count = await mirror_measurements_bulk(
            session,
            primaries=[(primary, member, reading)],
            principal=writers.PRINCIPAL,
            acting_user_id=seed.rows["actor"],
        )
    else:
        count = await mirror_measurement(
            session,
            primary=primary,
            member=member,
            reading=reading,
            principal=writers.PRINCIPAL,
            acting_user_id=seed.rows["actor"],
        )
    assert count == 1
    return await _mirror_cells(session, seed)


async def write_profile_bulk(session, seed):
    return await write_profile_mirror(session, seed, bulk=True)


async def write_profile_backfill(session, seed):
    from app.services.profile_sync import backfill_user_measurements

    assert (
        await backfill_user_measurements(
            session, seed.rows["actor"], Principal.user(str(seed.rows["actor"]))
        )
        == 1
    )
    return await _mirror_cells(session, seed)


async def prepare_share_connection(session, seed):
    """Accept a synthetic pending request through the real handler/audit writer."""
    from app.api.connections import accept_connection
    from app.deps import CurrentUser
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.security.principal import Principal

    connection = UnitConnection(
        requester_family_id=seed.family_id,
        addressee_family_id=seed.rows["other_family"],
        requested_by_user_id=seed.rows["actor"],
        status=ConnectionStatus.pending,
    )
    session.add(connection)
    await session.commit()
    actor = await session.get(User, seed.rows["actor"])

    async def admitted(*_args) -> None:
        return None

    # The sharing proof is not under test here; tests/test_sharing_step_up.py owns it.
    with patch("app.api.connections.require_sharing_auth", admitted):
        result = await accept_connection(
            connection.id,
            request=None,
            current=CurrentUser(user=actor, principal=Principal.user(str(actor.id))),
            session=session,
            redis=None,  # only best-effort realtime publication; acceptance has no admission wait
        )
    assert result.status == "accepted"
    # Acceptance commits; restore the seed helper's complete-family write contract.
    await acquire_family_crypto_locks(session, (seed.family_id, seed.rows["other_family"]))


async def prepare_share(session, seed):
    writers = _writers()
    await prepare_two_families(session, seed)
    await prepare_share_connection(session, seed)
    cells = await writers.write_record(session, seed)
    seed.rows["share_record"] = cells[0].row_id
    seed.controls.extend(cells)


async def write_share(session, seed):
    from app.services import sharing

    writers = _writers()
    record = await session.get(MedicalRecord, seed.rows["share_record"])
    # Control only the service's random CEK input; every encryption/read/lock stays real.
    cek = b"\x01" * 32
    with patch.object(sharing, "generate_dek", return_value=cek):
        row = await sharing.share_record(
            session,
            record=record,
            recipient_family_id=seed.rows["other_family"],
            principal=writers.PRINCIPAL,
            shared_by_user_id=seed.rows["actor"],
        )
    # The fresh read guard reloads persisted state, never a pending encrypted draft.
    await session.flush()
    payload = await sharing.read_shared(
        session, row, writers.PRINCIPAL, recipient_user_id=seed.rows["actor"]
    )
    assert payload["title"] == "Synthetic condition" and payload["body"] == "Synthetic record body"
    assert payload["provenance"]["source_member_name"] == "Synthetic"
    return [
        writers.EncryptedCell(
            SharedRecord, row.id, "cek_wrapped_owner", row.cek_context("cek_wrapped_owner"), cek
        ),
        writers.EncryptedCell(
            SharedRecord,
            row.id,
            "cek_wrapped_recipient",
            row.cek_context("cek_wrapped_recipient"),
            cek,
            family_id=seed.rows["other_family"],
        ),
    ]


def measurement_write_cases(WriteCase):
    return (
        WriteCase(
            "import-stage", ("app.services.measurement_import.stage_import",), write_stage_import
        ),
        WriteCase(
            "import-commit",
            ("app.services.measurement_import.commit_import",),
            write_commit_import,
            prepare_import,
        ),
        WriteCase(
            "chunk-rewrite",
            ("app.services.measurement.rewrite_chunk",),
            write_chunk_rewrite,
            prepare_chunk,
            replaced_models=("MeasurementChunk",),
        ),
        WriteCase(
            "chunk-extract",
            ("app.services.measurement.extract_chunk_reading",),
            write_chunk_extract,
            prepare_chunk,
            replaced_models=("MeasurementChunk",),
        ),
        WriteCase(
            "chunk-delete",
            ("app.services.measurement.delete_chunk_reading",),
            write_chunk_delete,
            prepare_chunk,
            replaced_models=("MeasurementChunk",),
        ),
        WriteCase(
            "rollup-refresh",
            ("app.services.measurement._refresh_rollups",),
            write_rollup_refresh,
            prepare_raw,
        ),
        WriteCase(
            "rollup-backfill",
            ("app.services.measurement.backfill_rollups",),
            write_backfill,
            prepare_raw,
            owns_commit=True,
            nonblocking=True,
        ),
        WriteCase(
            "rollup-backfill-transactional",
            ("app.services.measurement.backfill_rollups",),
            write_backfill_transactional,
            prepare_raw,
            nonblocking=True,
        ),
        WriteCase(
            "compaction",
            (
                "app.services.measurement_compaction.compact_family",
                "app.services.measurement_compaction._compact_group",
            ),
            write_compaction,
            prepare_raw,
            owns_commit=True,
            replaced_models=("Measurement",),
            nonblocking=True,
        ),
        WriteCase(
            "profile-mirror",
            ("app.services.profile_sync.mirror_measurement",),
            write_profile_mirror,
            prepare_profile,
            multi_family=True,
        ),
        WriteCase(
            "compaction-coalesce",
            (
                "app.services.measurement_compaction.compact_family",
                "app.services.measurement_compaction._compact_group",
                "app.services.measurement_compaction._sibling_chunks",
            ),
            write_coalesce,
            prepare_coalesce,
            owns_commit=True,
            replaced_models=("Measurement", "MeasurementChunk"),
            nonblocking=True,
        ),
        WriteCase(
            "profile-bulk",
            ("app.services.profile_sync.mirror_measurements_bulk",),
            write_profile_bulk,
            prepare_profile,
            multi_family=True,
        ),
        WriteCase(
            "profile-backfill",
            ("app.services.profile_sync.backfill_user_measurements",),
            write_profile_backfill,
            prepare_profile,
            multi_family=True,
        ),
        WriteCase(
            "share-record",
            ("app.services.sharing._encrypt_shared_record",),
            write_share,
            prepare_share,
            multi_family=True,
        ),
    )
