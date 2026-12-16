"""Readers authenticate both lanes, derive pending values without persisting repair."""

import datetime

import pytest

from app.models.measurement import MetricType
from app.services.measurement import (
    MeasurementDataUnreadable,
    MeasurementValue,
    decrypt_measurement,
    explode_chunk,
    measurement_computation,
    write_measurement_value,
)
from app.services.measurement_codec import ChunkSample
from tests.test_measurement_canonical_storage import AT, chunk, cipher, row, snapshot


@pytest.mark.parametrize("state", ["current", "pending", "stale"])
@pytest.mark.parametrize(
    "metric,unit,value,value2,want,want2,cu",
    [
        (MetricType.blood_glucose, "mg/dL", 90.091, None, 5, None, "mmol/L"),
        (MetricType.blood_pressure, "kPa", 16, 10, 120.00992, 75.0062, "mmHg"),
        (MetricType.temperature, "°F", 98.6, None, 37, None, "°C"),
        (MetricType.inr, "", 1.2, None, 1.2, None, ""),
        (MetricType.weight, None, 70, None, 70, None, "kg"),
        (MetricType.weight, "", 70, None, 70, None, "kg"),
        (MetricType.heart_rate, "count/min", 60, None, 60, None, "bpm"),
    ],
)
def test_reads_original_and_canonical_without_repair_writes(
    state, metric, unit, value, value2, want, want2, cu
):
    m = row(metric, unit)
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(value, value2, "meter"), mode="archive")
    if state != "current":
        m.canonical_version = None if state == "pending" else 99
        m.canonical_status = "pending"
    before = snapshot(m)
    v = decrypt_measurement(c, m)
    assert (v.value, v.value2, v.notes) == (value, value2, "meter")
    assert v.canonical_value == pytest.approx(want)
    assert v.canonical_value2 == pytest.approx(want2)
    assert (v.canonical_unit, v.canonical_version, v.canonical_status) == (cu, 1, "ready")
    assert measurement_computation(m, v).value == pytest.approx(want)
    assert snapshot(m) == before


@pytest.mark.parametrize("header", [0, None, 1])
def test_chunk_header_invalidation_and_mixed_pending(header):
    m = chunk()
    c = cipher(m)
    m.count = 2
    m.end_at = AT + datetime.timedelta(minutes=1)
    write_measurement_value(
        c,
        m,
        samples=[
            ChunkSample(AT, 90.091, None, 5, None, "mmol/L", "ready", 1, "MG/DL"),
            ChunkSample(m.end_at, 180.182, None),
        ],
        mode="preserve",
    )
    m.canonical_version = header
    before = snapshot(m)
    out = explode_chunk(c, m)
    assert [v.value for _, v in out] == [90.091, 180.182]
    assert [v.canonical_value for _, v in out] == [5, 10]
    assert out[0][0].original_unit == "MG/DL"
    assert snapshot(m) == before


@pytest.mark.parametrize("factory", [row, chunk])
@pytest.mark.parametrize(
    "metric,unit,status",
    [(MetricType.blood_glucose, "cups", "unconvertible"), (MetricType.other, "cups", "custom")],
)
def test_terminal_classifications(factory, metric, unit, status):
    m = factory(metric, unit)
    c = cipher(m)
    args = (
        {"reading": MeasurementValue(2, None, None)}
        if factory is row
        else {"samples": [ChunkSample(AT, 2, None)]}
    )
    write_measurement_value(c, m, mode="archive", **args)
    metadata, v = (m, decrypt_measurement(c, m)) if factory is row else explode_chunk(c, m)[0]
    assert v.canonical_status == status
    p = measurement_computation(metadata, v)
    assert p is None if status == "unconvertible" else (p.value, p.unit) == (2, "cups")


@pytest.mark.parametrize("lane", ["raw", "canonical", "chunk"])
def test_corruption_is_typed_and_logs_only_ids(lane, caplog):
    m = chunk() if lane == "chunk" else row()
    c = cipher(m)
    if lane == "chunk":
        write_measurement_value(c, m, samples=[ChunkSample(AT, 90.091, None)])
        m.payload_ciphertext = b"invalid"
    else:
        write_measurement_value(c, m, reading=MeasurementValue(90.091, None, "secret-note"))
        setattr(
            m, "value_ciphertext" if lane == "raw" else "canonical_value_ciphertext", b"invalid"
        )
    with pytest.raises(MeasurementDataUnreadable):
        explode_chunk(c, m) if lane == "chunk" else decrypt_measurement(c, m)
    assert str(m.id) in caplog.text
    assert "secret-note" not in caplog.text and "90.091" not in caplog.text


def test_current_ready_row_missing_canonical_ciphertext_is_unreadable():
    m = row()
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(90.091, None, None))
    m.canonical_value_ciphertext = None
    with pytest.raises(MeasurementDataUnreadable):
        decrypt_measurement(c, m)


def test_dense_decimation_uses_canonical_extrema_and_returns_original_pairs():
    import uuid

    from app.services.measurement import _downsample_per_series

    readings = []
    member = uuid.uuid4()
    for i in range(30):
        # The entered 200 mg/dL must not conceal the canonical 20 mmol/L maximum.
        unit, value = ("mg/dL", 90.091) if i % 2 else ("mmol/L", 5)
        if i == 10:
            unit, value = "mg/dL", 200
        if i == 11:
            unit, value = "mmol/L", 20
        m = row(unit=unit)
        m.member_id = member
        m.measured_at = AT + datetime.timedelta(minutes=i)
        c = cipher(m)
        write_measurement_value(c, m, reading=MeasurementValue(value, None, None))
        readings.append((m, decrypt_measurement(c, m)))
    sampled = _downsample_per_series(readings, 4)
    assert any(v.canonical_value == 20 and v.value == 20 for _, v in sampled)
    assert all(
        v.value == next(original.value for row, original in readings if row.id == m.id)
        for m, v in sampled
    )


@pytest.mark.parametrize("payload", ["[]", "{}", '{"value":null}', '{"value":NaN}'])
def test_authenticated_but_invalid_canonical_payload_is_unreadable(payload):
    m = row()
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(90.091, None, None))
    m.canonical_value_ciphertext = c.encrypt_str(
        payload, context=m.canonical_aad_context("canonical_value_ciphertext")
    )
    with pytest.raises(MeasurementDataUnreadable):
        decrypt_measurement(c, m)
