"""Payload primitives use the registry, authenticated domains and atomic assignment."""

import datetime
import json
import uuid

import pytest
import zstandard
from cryptography.exceptions import InvalidTag

from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
from app.security.envelope import FamilyCipher
from app.security.field_aad import field_aad
from app.services.measurement import (
    MeasurementDataUnreadable,
    MeasurementValue,
    decode_chunk,
    decrypt_measurement,
    explode_chunk,
    write_measurement_value,
)
from app.services.measurement_codec import ChunkCodecError, ChunkSample, unpack_samples
from app.services.measurement_units import MeasurementRefusal

AT = datetime.datetime(2026, 10, 3, tzinfo=datetime.UTC)


def row(metric=MetricType.blood_glucose, unit="mg/dL"):
    return Measurement(
        id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        member_id=uuid.uuid4(),
        metric_type=metric,
        unit=unit,
        source=ObservationSource.manual,
        measured_at=AT,
        value_ciphertext=b"",
    )


def chunk(metric=MetricType.blood_glucose, unit="mg/dL"):
    return MeasurementChunk(
        id=uuid.uuid4(),
        family_id=uuid.uuid4(),
        member_id=uuid.uuid4(),
        metric_type=metric,
        unit=unit,
        source=ObservationSource.device,
        day=AT.date(),
        start_at=AT,
        end_at=AT,
        count=1,
        payload_ciphertext=b"old-payload",
    )


def cipher(target):
    return FamilyCipher(family_id=str(target.family_id), _dek=bytearray(b"a" * 32))


def canonical(c, m):
    v = decrypt_measurement(c, m)
    return {"value": v.canonical_value, "value2": v.canonical_value2}


def snapshot(m):
    if isinstance(m, MeasurementChunk):
        return m.payload_ciphertext, m.unit, m.original_unit
    return m.value_ciphertext, m.notes_ciphertext, m.unit, m.original_unit


def samples(c, m):
    return unpack_samples(
        c.decrypt(m.payload_ciphertext, context=m.aad_context("payload_ciphertext")),
        expected_count=m.count,
    )


def test_unit_storage_is_bounded_normalised_with_separate_trimmed_provenance():
    m = row(MetricType.weight, " " * 17 + "lbs" + " " * 17)
    write_measurement_value(cipher(m), m, reading=MeasurementValue(100, None, None), mode="ingest")
    assert m.unit == "lb"
    assert m.original_unit == "lbs"
    assert Measurement.__table__.c.original_unit.type.length == 256
    assert MeasurementChunk.__table__.c.original_unit.type.length == 256


def test_provenance_metadata_cannot_relabel_the_entered_number():
    # Portable files can supply provenance; it must never choose conversion or
    # overwrite the authoritative value/unit pair when that row is mirrored.
    m = row(unit="mg/dL")
    m.original_unit = "mmol/L"
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(90.091, None, None), mode="ingest")
    assert m.unit == "mg/dL"
    assert canonical(c, m) == {"value": 5, "value2": None}


@pytest.mark.parametrize("unit", ["x" * 21, "x" * 257])
def test_core_refuses_overlong_custom_units_before_encryption(unit):
    m = row(MetricType.other, unit)
    before = snapshot(m)
    with pytest.raises(MeasurementRefusal):
        write_measurement_value(
            cipher(m), m, reading=MeasurementValue(1, None, None), mode="ingest"
        )
    assert snapshot(m) == before


def test_only_the_entered_value_is_stored_and_bound_to_its_place():
    m = row(unit=" MG/DL ")
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(90.091, None, "kept"))
    assert m.unit == "mg/dL" and m.original_unit == "MG/DL"
    encrypted = {name for name in Measurement.__table__.c.keys() if name.endswith("_ciphertext")}
    assert encrypted == {"value_ciphertext", "notes_ciphertext"}
    assert json.loads(
        c.decrypt_str(m.value_ciphertext, context=m.aad_context("value_ciphertext"))
    ) == {
        "value": 90.091,
        "value2": None,
    }
    assert canonical(c, m) == {"value": 5.0, "value2": None}
    assert c.decrypt_str(m.notes_ciphertext, context=m.aad_context("notes_ciphertext")) == "kept"
    for context in (
        m.aad_context("notes_ciphertext"),
        field_aad("measurement", uuid.uuid4(), "value_ciphertext"),
    ):
        with pytest.raises(InvalidTag):
            c.decrypt(m.value_ciphertext, context=context)
    other = FamilyCipher(family_id=str(uuid.uuid4()), _dek=bytearray(b"a" * 32))
    with pytest.raises(InvalidTag):
        other.decrypt(m.value_ciphertext, context=m.aad_context("value_ciphertext"))


def test_unit_only_invalid_bp_pair_changes_no_ciphertext():
    m = row(MetricType.blood_pressure, "mmHg")
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(40.0, 80.0, None))
    m.unit = "kPa"
    before = snapshot(m)
    with pytest.raises(MeasurementRefusal) as caught:
        write_measurement_value(c, m, reading=MeasurementValue(40.0, 80.0, None))
    assert caught.value.detail["field"] == "value2"
    assert snapshot(m) == before


@pytest.mark.parametrize(
    "metric,unit,value,value2,want,want2,canonical_unit",
    [
        (MetricType.temperature, "deg F", 98.6, None, 37, None, "°C"),
        (MetricType.blood_pressure, "kPa", 16, 10, 120.00992, 75.0062, "mmHg"),
        (MetricType.blood_pressure, "mmHg", 120, None, 120, None, "mmHg"),
        (MetricType.inr, "", 1.2, None, 1.2, None, ""),
        (MetricType.weight, "", 70, None, 70, None, "kg"),
        (MetricType.weight, None, 70, None, 70, None, "kg"),
    ],
)
def test_canonical_conversion_retains_entered_pair(
    metric, unit, value, value2, want, want2, canonical_unit
):
    m = row(metric, unit)
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(value, value2, None))
    assert canonical(c, m) == {"value": pytest.approx(want), "value2": pytest.approx(want2)}
    assert decrypt_measurement(c, m).canonical_unit == canonical_unit
    assert m.original_unit == (unit.strip() or None if unit is not None else None)
    assert m.unit == {"deg F": "°F", "": canonical_unit, None: canonical_unit}.get(unit, unit)
    assert json.loads(
        c.decrypt_str(m.value_ciphertext, context=m.aad_context("value_ciphertext"))
    ) == {
        "value": value,
        "value2": value2,
    }


def test_custom_metric_has_no_canonical_value():
    m = row(MetricType.other, "custom scoops")
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(12, 3, None))
    v = decrypt_measurement(c, m)
    assert (v.value, v.value2) == (12, 3)
    assert (v.canonical_value, v.canonical_unit, v.canonical_status) == (None, None, "custom")


@pytest.mark.parametrize(
    "unit,value,value2",
    [
        ("cups", 90.091, None),
        ("mg/dL", float("nan"), None),
        ("mg/dL", float("inf"), None),
        ("mg/dL", 90.091, float("-inf")),
        ("mg/dL", 9999, None),
    ],
)
def test_interactive_refusal_leaves_all_fields_unchanged(unit, value, value2):
    m = row(unit=unit)
    before = snapshot(m)
    with pytest.raises(MeasurementRefusal):
        write_measurement_value(cipher(m), m, reading=MeasurementValue(value, value2, "new note"))
    assert snapshot(m) == before


@pytest.mark.parametrize("unit,value", [("cups", 90.091), ("mg/dL", 9999), ("mg/dL", float("inf"))])
def test_archive_retains_invalid_originals_as_unconvertible(unit, value):
    m = row(unit=unit)
    c = cipher(m)
    write_measurement_value(
        c, m, mode="archive", reading=MeasurementValue(value, None, "historical")
    )
    v = decrypt_measurement(c, m)
    assert (v.canonical_status, v.canonical_value, v.canonical_unit) == (
        "unconvertible",
        None,
        None,
    )
    assert (
        json.loads(c.decrypt_str(m.value_ciphertext, context=m.aad_context("value_ciphertext")))[
            "value"
        ]
        == value
    )
    assert m.unit == unit


@pytest.mark.parametrize("factory", [row, chunk])
def test_wrong_family_cipher_refused_before_mutation(factory):
    m = factory()
    before = snapshot(m)
    c = FamilyCipher(family_id=str(uuid.uuid4()), _dek=bytearray(b"a" * 32))
    args = (
        {"reading": MeasurementValue(90.091, None, None)}
        if factory is row
        else {"samples": [ChunkSample(AT, 90.091, None)]}
    )
    with pytest.raises(ValueError, match="family"):
        write_measurement_value(c, m, **args)
    assert snapshot(m) == before


@pytest.mark.parametrize("mode", ["interactive", "archive"])
@pytest.mark.parametrize("fail_at", [1, 2])
def test_encryption_failure_leaves_no_half_written_row(monkeypatch, mode, fail_at):
    m = row()
    c = cipher(m)
    before = snapshot(m)
    encrypt = FamilyCipher.encrypt_str
    calls = 0

    def failing_encrypt(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == fail_at:
            raise InvalidTag
        return encrypt(self, *args, **kwargs)

    monkeypatch.setattr(FamilyCipher, "encrypt_str", failing_encrypt)
    with pytest.raises(InvalidTag):
        write_measurement_value(c, m, mode=mode, reading=MeasurementValue(90.091, None, "kept"))
    assert snapshot(m) == before


def test_chunk_stores_only_entered_values_and_is_bound_to_its_id():
    m = chunk()
    c = cipher(m)
    write_measurement_value(c, m, samples=[ChunkSample(AT, 90.091, None)])
    doc = json.loads(
        zstandard.ZstdDecompressor().decompress(
            c.decrypt(m.payload_ciphertext, context=m.aad_context("payload_ciphertext"))
        )
    )
    assert set(doc) == {"fmt", "t0", "dt", "v", "v2", "ou"} and doc["v"] == [90.091]
    [(_, v)] = explode_chunk(c, m)
    assert (v.value, v.canonical_value, v.canonical_unit) == (90.091, 5, "mmol/L")
    with pytest.raises(InvalidTag):
        c.decrypt(m.payload_ciphertext, context=b"measurement_chunk:" + str(uuid.uuid4()).encode())


def test_a_chunk_packed_with_converted_lanes_reads_from_its_entered_values():
    m = chunk()
    c = cipher(m)
    doc = {
        "fmt": 2,
        "t0": round(AT.timestamp() * 1_000_000),
        "dt": [],
        "v": [90.091],
        "v2": None,
        "ou": ["MG/DL"],
        "cv": [999],  # a wrong converted value must never be served
        "cv2": [None],
        "cu": ["mmol/L"],
        "cs": ["ready"],
        "cver": [1],
    }
    m.payload_ciphertext = c.encrypt(
        zstandard.ZstdCompressor().compress(json.dumps(doc).encode()),
        context=m.aad_context("payload_ciphertext"),
    )
    [(reading, v)] = explode_chunk(c, m)
    assert (v.value, v.canonical_value, reading.original_unit) == (90.091, 5, "MG/DL")


def test_chunk_prepares_entire_input_before_mutation():
    m = chunk()
    before = snapshot(m)
    with pytest.raises(MeasurementRefusal):
        write_measurement_value(
            cipher(m), m, samples=[ChunkSample(AT, 90.091, None), ChunkSample(AT, 9999, None)]
        )
    assert snapshot(m) == before


def test_archive_chunk_classifies_invalid_but_refuses_nonfinite_originals():
    m = chunk()
    c = cipher(m)
    write_measurement_value(c, m, mode="archive", samples=[ChunkSample(AT, 9999, None)])
    assert samples(c, m) == [ChunkSample(AT, 9999, None)]
    assert explode_chunk(c, m)[0][1].canonical_status == "unconvertible"
    before = snapshot(m)
    with pytest.raises(ChunkCodecError):
        write_measurement_value(c, m, mode="archive", samples=[ChunkSample(AT, float("inf"), None)])
    assert snapshot(m) == before


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"samples": []},
        {"reading": MeasurementValue(90.091, None, None), "samples": []},
        {"reading": MeasurementValue(90.091, None, None), "mode": "restore"},
    ],
)
def test_invalid_row_call_combinations_are_programming_errors(args):
    m = row()
    with pytest.raises(ValueError):
        write_measurement_value(cipher(m), m, **args)


@pytest.mark.parametrize("factory", [row, chunk])
def test_restore_opens_the_reading_and_keeps_its_ciphertext(factory):
    m = factory()
    c = cipher(m)
    args = (
        {"reading": MeasurementValue(90.091, None, "original note")}
        if factory is row
        else {"samples": [ChunkSample(AT, 90.091, None)]}
    )
    write_measurement_value(c, m, **args)
    before = snapshot(m)
    write_measurement_value(c, m, mode="restore")
    assert snapshot(m) == before


@pytest.mark.parametrize("factory", [row, chunk])
def test_restore_refuses_a_damaged_reading(factory):
    m = factory()
    c = cipher(m)
    args = (
        {"reading": MeasurementValue(90.091, None, None)}
        if factory is row
        else {"samples": [ChunkSample(AT, 90.091, None)]}
    )
    write_measurement_value(c, m, **args)
    field = "value_ciphertext" if factory is row else "payload_ciphertext"
    blob = getattr(m, field)
    setattr(m, field, blob[:-1] + bytes([blob[-1] ^ 1]))
    before = snapshot(m)
    with pytest.raises((InvalidTag, MeasurementDataUnreadable)):
        write_measurement_value(c, m, mode="restore")
    assert snapshot(m) == before


@pytest.mark.parametrize("mode", ["interactive", "ingest", "archive", "preserve", "restore"])
@pytest.mark.parametrize(
    "provenance,want",
    [
        ("clinical prose describing symptoms", None),
        ("x" * 257, None),
        ("kg", None),
        (" lbs ", "lbs"),
        (None, None),
    ],
)
def test_every_write_mode_drops_invalid_provenance_without_losing_reading(mode, provenance, want):
    m = row(MetricType.weight, "lb")
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(100, None, None))
    m.original_unit = provenance
    before = m.value_ciphertext
    if mode == "restore":
        write_measurement_value(c, m, mode=mode)
        assert m.value_ciphertext == before
    else:
        write_measurement_value(c, m, reading=MeasurementValue(100, None, None), mode=mode)
    assert m.original_unit == (
        "lb" if provenance is None and mode in ("interactive", "ingest") else want
    )
    assert (
        json.loads(c.decrypt_str(m.value_ciphertext, context=m.aad_context("value_ciphertext")))[
            "value"
        ]
        == 100
    )


def test_overlong_alias_provenance_never_refuses_a_valid_reading():
    # Internal whitespace collapses to a valid alias; the trimmed provenance alone is overlong.
    m = row(MetricType.blood_pressure, "mm" + " " * 257 + "hg")
    write_measurement_value(cipher(m), m, reading=MeasurementValue(120, 80, None), mode="ingest")
    assert m.unit == "mmHg" and m.original_unit is None


@pytest.mark.parametrize("mode", ["ingest", "archive", "preserve", "restore"])
def test_chunk_sample_provenance_is_sanitized_and_survives_restore(mode):
    m = chunk(MetricType.weight, "lb")
    m.count = 3
    c = cipher(m)
    source = [
        ChunkSample(AT, 100 + i, None, original_unit=u)
        for i, u in enumerate((" lbs ", "clinical prose", None))
    ]
    write_measurement_value(c, m, samples=source, mode="ingest" if mode == "restore" else mode)
    if mode == "restore":
        m.original_unit = "x" * 257
        write_measurement_value(c, m, mode="restore")
    assert [s.original_unit for s in decode_chunk(c, m)] == ["lbs", None, None]
    assert m.original_unit is None


@pytest.mark.parametrize("fmt", [1, 2])
@pytest.mark.parametrize("original", [None, "lbs"])
def test_legacy_chunk_without_provenance_lane_uses_only_its_header(fmt, original):
    m = chunk(MetricType.weight, "lb")
    m.original_unit = original
    c = cipher(m)
    doc = {"fmt": fmt, "t0": round(AT.timestamp() * 1_000_000), "dt": [], "v": [100], "v2": None}
    if fmt == 2:
        doc.update(cv=[None], cv2=[None], cu=[None], cs=["pending"], cver=[None])
    m.payload_ciphertext = c.encrypt(
        zstandard.ZstdCompressor().compress(json.dumps(doc).encode()),
        context=m.aad_context("payload_ciphertext"),
    )
    sample = decode_chunk(c, m)[0]
    assert sample.original_unit == original
    assert explode_chunk(c, m)[0][0].original_unit == original
    write_measurement_value(c, m, samples=[sample], mode="preserve")
    assert decode_chunk(c, m)[0] == sample


@pytest.mark.parametrize("finish", ["commit", "rollback"])
async def test_restore_refuses_a_retired_transaction(db_session, finish):
    from tests.crypto_write_cases import PRINCIPAL, seed_crypto_family
    from tests.device_transport import open_family_cipher

    seed = await seed_crypto_family(db_session)
    await db_session.commit()
    m = row()
    m.family_id, m.member_id = seed.family_id, seed.member_id
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="canonical lease regression"
    ) as c:
        write_measurement_value(c, m, reading=MeasurementValue(90.091, None, None))
        before = snapshot(m)
        await getattr(db_session, finish)()
        with pytest.raises(RuntimeError, match="cipher is no longer active"):
            write_measurement_value(c, m, mode="restore")
        assert snapshot(m) == before


async def test_restore_refuses_a_read_only_lease(db_session):
    from tests.crypto_write_cases import PRINCIPAL, seed_crypto_family
    from tests.device_transport import open_family_cipher

    seed = await seed_crypto_family(db_session)
    m = row()
    m.family_id, m.member_id = seed.family_id, seed.member_id
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="canonical fixture"
    ) as c:
        write_measurement_value(c, m, reading=MeasurementValue(90.091, None, None))
    await db_session.commit()
    before = snapshot(m)
    async with open_family_cipher(
        db_session, seed.family_id, PRINCIPAL, reason="read canonical", for_write=False
    ) as c:
        with pytest.raises(PermissionError, match="read-only cipher"):
            write_measurement_value(c, m, mode="restore")
    assert snapshot(m) == before
