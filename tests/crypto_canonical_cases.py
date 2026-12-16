"""Canonical row/chunk repair participates in the write/rotation matrix."""

import json
from dataclasses import replace
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
from app.security.boundary import open_family_cipher
from app.services.measurement_codec import ChunkSample, pack_samples


def _writers():
    from tests import crypto_write_cases

    return crypto_write_cases


def _row_cells(row):
    w = _writers()
    return [
        w.EncryptedCell(
            Measurement,
            row.id,
            "value_ciphertext",
            row.aad_context("value_ciphertext"),
            b'{"value": 90.091, "value2": null}',
        ),
        w.EncryptedCell(
            Measurement,
            row.id,
            "canonical_value_ciphertext",
            row.canonical_aad_context("canonical_value_ciphertext"),
            b'{"value": 5.0, "value2": null}',
        ),
    ]


async def write_canonical(session, seed):
    from app.services.measurement import MeasurementValue, create_measurement

    w = _writers()
    row = await create_measurement(
        session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        metric_type=MetricType.blood_glucose,
        unit="mg/dL",
        measured_at=w.TAKEN_AT,
        reading=MeasurementValue(90.091, None, None),
        principal=w.PRINCIPAL,
    )
    return _row_cells(row)


async def prepare_legacy_row(session, seed):
    w = _writers()
    async with open_family_cipher(
        session, seed.family_id, w.PRINCIPAL, reason="synthetic legacy canonical row"
    ) as cipher:
        row = Measurement(
            id=uuid4(),
            family_id=seed.family_id,
            member_id=seed.member_id,
            metric_type=MetricType.blood_glucose,
            unit="mg/dL",
            measured_at=w.TAKEN_AT,
            source=ObservationSource.manual,
            canonical_status="pending",
            value_ciphertext=b"",
        )
        row.value_ciphertext = cipher.encrypt_str(
            '{"value": 90.091, "value2": null}', context=row.aad_context("value_ciphertext")
        )
        session.add(row)
        await session.flush()
    seed.rows["canonical_row"] = row.id
    seed.controls.extend(_row_cells(row)[:1])


async def write_repair_row(session, seed):
    from app.services.measurement_canonical_repair import repair_measurement_canonical_batch
    from tests.crypto_measurement_cases import _owned

    w = _writers()
    await session.commit()  # End harness discovery; repair owns clean bounded transactions.
    okay, result = await _owned(
        session,
        seed,
        (Measurement,),
        lambda: repair_measurement_canonical_batch(session, seed.family_id, w.PRINCIPAL),
    )
    if not okay or result.busy:
        return []
    assert result.processed == result.ready == 1
    row = await session.get(Measurement, seed.rows["canonical_row"], populate_existing=True)
    return _row_cells(row)


def _samples(*, canonical=False):
    w = _writers()
    sample = ChunkSample(w.TAKEN_AT, 90.091, None)
    if canonical:
        sample = replace(
            sample,
            canonical_value=5.0,
            canonical_unit="mmol/L",
            canonical_status="ready",
            canonical_version=1,
        )
    return [sample]


async def prepare_legacy_chunk(session, seed):
    w = _writers()
    async with open_family_cipher(
        session, seed.family_id, w.PRINCIPAL, reason="synthetic legacy canonical chunk"
    ) as cipher:
        chunk = MeasurementChunk(
            id=uuid4(),
            family_id=seed.family_id,
            member_id=seed.member_id,
            metric_type=MetricType.blood_glucose,
            unit="mg/dL",
            source=ObservationSource.device,
            day=w.DAY,
            start_at=w.TAKEN_AT,
            end_at=w.TAKEN_AT,
            count=1,
            canonical_version=0,
            payload_ciphertext=b"",
        )
        chunk.payload_ciphertext = cipher.encrypt(
            pack_samples(_samples()), context=chunk.aad_context("payload_ciphertext")
        )
        session.add(chunk)
        await session.flush()
    seed.controls.append(
        w.EncryptedCell(
            MeasurementChunk,
            chunk.id,
            "payload_ciphertext",
            chunk.aad_context("payload_ciphertext"),
            pack_samples(_samples()),
        )
    )


async def write_repair_chunk(session, seed):
    from app.services.measurement_canonical_repair import repair_measurement_canonical_batch
    from tests.crypto_measurement_cases import _owned

    w = _writers()
    await session.commit()  # End harness discovery; repair owns clean bounded transactions.
    okay, result = await _owned(
        session,
        seed,
        (MeasurementChunk,),
        lambda: repair_measurement_canonical_batch(session, seed.family_id, w.PRINCIPAL),
    )
    if not okay or result.busy:
        return []
    assert result.chunks == result.processed == result.ready == 1
    chunk = await session.scalar(
        select(MeasurementChunk)
        .where(MeasurementChunk.family_id == seed.family_id)
        .options(undefer("*"))
    )
    return [
        w.EncryptedCell(
            MeasurementChunk,
            chunk.id,
            "payload_ciphertext",
            chunk.aad_context("payload_ciphertext"),
            pack_samples(_samples(canonical=True)),
        )
    ]


async def write_canonical_backfill(session, seed):
    from app.services.measurement_canonical_repair import backfill_measurement_canonical
    from tests.crypto_measurement_cases import _owned

    w = _writers()
    await session.commit()  # End harness discovery; repair owns clean bounded transactions.
    okay, result = await _owned(
        session,
        seed,
        (Measurement,),
        lambda: backfill_measurement_canonical(session, seed.family_id, w.PRINCIPAL, batch_size=1),
    )
    if not okay or result["busy"]:
        return []
    assert result["phase"] == "complete"
    row = await session.get(Measurement, seed.rows["canonical_row"], populate_existing=True)
    return _row_cells(row)


_LEGACY_SLEEP = {"duration_min": 450}


def _repaired_sleep():
    from app.services.sleep import prepare_sleep_payload

    return json.dumps(
        prepare_sleep_payload(
            night_of=_writers().DAY,
            payload=dict(_LEGACY_SLEEP),
            source=ObservationSource.manual,
            source_app=None,
            origin="repair",
        )
    ).encode()


async def prepare_legacy_sleep(session, seed):
    from app.models.sleep import SleepEntry

    w = _writers()
    async with open_family_cipher(
        session, seed.family_id, w.PRINCIPAL, reason="synthetic legacy sleep night"
    ) as cipher:
        entry = SleepEntry(
            id=uuid4(),
            family_id=seed.family_id,
            member_id=seed.member_id,
            night_of=w.DAY,
            source=ObservationSource.manual,
            payload_ciphertext=b"",
        )
        entry.payload_ciphertext = cipher.encrypt_str(
            json.dumps(_LEGACY_SLEEP), context=entry.aad_context("payload_ciphertext")
        )
        session.add(entry)
        await session.flush()
    seed.rows["legacy_sleep"] = entry.id
    seed.controls.append(
        w.EncryptedCell(
            SleepEntry,
            entry.id,
            "payload_ciphertext",
            entry.aad_context("payload_ciphertext"),
            json.dumps(_LEGACY_SLEEP).encode(),
        )
    )


async def write_sleep_repair(session, seed):
    from app.models.sleep import SleepEntry
    from app.services.sleep_semantics_repair import repair_sleep_semantics_batch
    from tests.crypto_measurement_cases import _owned

    w = _writers()
    await session.commit()  # End harness discovery; repair owns clean bounded transactions.
    okay, result = await _owned(
        session,
        seed,
        (SleepEntry,),
        lambda: repair_sleep_semantics_batch(session, seed.family_id, w.PRINCIPAL),
    )
    if not okay or result.busy:
        return []
    assert result.scanned == result.processed == 1
    entry = await session.get(SleepEntry, seed.rows["legacy_sleep"], populate_existing=True)
    return [
        w.EncryptedCell(
            SleepEntry,
            entry.id,
            "payload_ciphertext",
            entry.aad_context("payload_ciphertext"),
            _repaired_sleep(),
        )
    ]


def canonical_write_cases(WriteCase):
    return (
        WriteCase(
            "canonical-core", ("app.services.measurement.write_measurement_value",), write_canonical
        ),
        WriteCase(
            "canonical-repair-row",
            ("app.services.measurement_canonical_repair.repair_measurement_canonical_batch",),
            write_repair_row,
            prepare_legacy_row,
            owns_commit=True,
            nonblocking=True,
        ),
        WriteCase(
            "canonical-repair-backfill",
            ("app.services.measurement_canonical_repair.backfill_measurement_canonical",),
            write_canonical_backfill,
            prepare_legacy_row,
            owns_commit=True,
            nonblocking=True,
        ),
        WriteCase(
            "canonical-repair-chunk",
            ("app.services.measurement_canonical_repair.repair_measurement_canonical_batch",),
            write_repair_chunk,
            prepare_legacy_chunk,
            owns_commit=True,
            nonblocking=True,
            replaced_models=("MeasurementChunk",),
        ),
        WriteCase(
            "sleep-semantics-repair",
            ("app.services.sleep_semantics_repair.repair_sleep_semantics_batch",),
            write_sleep_repair,
            prepare_legacy_sleep,
            owns_commit=True,
            nonblocking=True,
        ),
    )
