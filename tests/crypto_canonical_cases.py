"""The measurement writer takes part in the write/rotation matrix."""

from app.models.measurement import Measurement, MetricType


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


def canonical_write_cases(WriteCase):
    return (
        WriteCase(
            "canonical-core", ("app.services.measurement.write_measurement_value",), write_canonical
        ),
    )
