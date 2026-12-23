"""The measurement writer and the sleep repair take part in the write/rotation matrix."""

import json
from uuid import uuid4

from app.models.measurement import Measurement, MetricType, ObservationSource
from app.security.boundary import open_family_cipher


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
            "sleep-semantics-repair",
            ("app.services.sleep_semantics_repair.repair_sleep_semantics_batch",),
            write_sleep_repair,
            prepare_legacy_sleep,
            owns_commit=True,
            nonblocking=True,
        ),
    )
