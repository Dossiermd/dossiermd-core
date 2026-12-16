"""Payload primitives use the registry, authenticated domains and atomic assignment."""

import datetime
import json
import uuid
from dataclasses import replace

import pytest
from cryptography.exceptions import InvalidTag

from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
from app.security.envelope import FamilyCipher
from app.security.field_aad import field_aad
from app.services.measurement import MeasurementValue, _chunk_samples, write_measurement_value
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
    return json.loads(
        c.decrypt_str(
            m.canonical_value_ciphertext,
            context=m.canonical_aad_context("canonical_value_ciphertext"),
        )
    )


def snapshot(m):
    if isinstance(m, MeasurementChunk):
        return m.payload_ciphertext, m.canonical_version
    return (
        m.value_ciphertext,
        m.notes_ciphertext,
        m.canonical_value_ciphertext,
        m.canonical_unit,
        m.canonical_status,
        m.canonical_version,
    )


def samples(c, m):
    return unpack_samples(
        c.decrypt(m.payload_ciphertext, context=m.aad_context("payload_ciphertext")),
        expected_count=m.count,
    )


@pytest.mark.parametrize(
    "metric,unit,value,value2,status,want,want2",
    [
        (MetricType.blood_glucose, "mg/dL", 90.091, None, "ready", 5, None),
        (MetricType.temperature, "°F", 98.6, None, "ready", 37, None),
        (MetricType.blood_glucose, "cups", 90.091, None, "unconvertible", None, None),
        (MetricType.other, "cups", 2, None, "custom", None, None),
        (MetricType.blood_pressure, "kPa", 16, 10, "ready", 120.00992, 75.0062),
        (MetricType.blood_pressure, "mmHg", 120, None, "ready", 120, None),
        (MetricType.inr, "", 1.2, None, "ready", 1.2, None),
        (MetricType.weight, None, 70, None, "ready", 70, None),
        (MetricType.weight, "", 70, None, "ready", 70, None),
        (MetricType.heart_rate, "count/min", 60, None, "ready", 60, None),
        (MetricType.blood_glucose, "mg/dL", float("nan"), None, "unconvertible", None, None),
        (MetricType.blood_glucose, "mg/dL", float("inf"), None, "unconvertible", None, None),
        (MetricType.blood_glucose, "mg/dL", 1e309, None, "unconvertible", None, None),
        (MetricType.blood_pressure, "kPa", 16, 1000, "unconvertible", None, None),
        (MetricType.blood_pressure, "mmHg", 120, float("-inf"), "unconvertible", None, None),
    ],
)
@pytest.mark.parametrize("version", [None, 0, 99])
def test_repair_changes_only_canonical_columns(
    metric, unit, value, value2, status, want, want2, version
):
    m = row(metric, unit)
    c = cipher(m)
    m.canonical_version = version
    m.canonical_status = "pending"
    m.value_ciphertext = c.encrypt_str(
        json.dumps({"value": value, "value2": value2}), context=m.aad_context("value_ciphertext")
    )
    m.notes_ciphertext = c.encrypt_str("keep note", context=m.aad_context("notes_ciphertext"))
    m.original_unit = "mmol/L" if unit == "mg/dL" else unit
    original = (
        m.id,
        m.value_ciphertext,
        m.notes_ciphertext,
        m.unit,
        m.original_unit,
        m.measured_at,
        m.source,
    )
    write_measurement_value(c, m, mode="repair")
    assert original == (
        m.id,
        m.value_ciphertext,
        m.notes_ciphertext,
        m.unit,
        m.original_unit,
        m.measured_at,
        m.source,
    )
    assert (m.canonical_status, m.canonical_version) == (status, 1)
    if want is None:
        assert m.canonical_value_ciphertext is None and m.canonical_unit is None
    else:
        assert canonical(c, m) == {"value": pytest.approx(want), "value2": pytest.approx(want2)}
    before = snapshot(m)
    write_measurement_value(c, m, mode="repair")
    assert snapshot(m) == before


@pytest.mark.parametrize("status", ["ready", "custom", "unconvertible"])
def test_current_repair_is_noop_before_decryption_or_preparation(monkeypatch, status):
    m = row()
    m.canonical_version, m.canonical_status = 1, status
    m.value_ciphertext = b"never opened"
    before = snapshot(m)

    def unexpected(*args, **kwargs):
        raise AssertionError("current rows must not be prepared")

    monkeypatch.setattr("app.services.measurement._prepare_canonical_sample", unexpected)
    write_measurement_value(cipher(m), m, mode="repair")
    assert snapshot(m) == before


@pytest.mark.parametrize("header", [None, 0])
def test_chunk_repair_honours_restore_invalidation(header):
    m = chunk()
    c = cipher(m)
    source = [
        ChunkSample(AT, 90.091, None, 5, None, "mmol/L", "ready", 1, "MG/DL"),
        ChunkSample(AT + datetime.timedelta(microseconds=1), 180.182, None),
    ]
    m.count, m.end_at = 2, source[-1].measured_at
    write_measurement_value(c, m, samples=source, mode="preserve")
    m.canonical_version = header
    projected = _chunk_samples(c, m)
    assert [s.canonical_status for s in projected] == (
        ["pending", "pending"] if header == 0 else ["ready", "pending"]
    )
    new = chunk()
    new.family_id, new.count, new.end_at = m.family_id, 2, m.end_at
    write_measurement_value(c, new, samples=projected, mode="repair")
    out = samples(c, new)
    assert new.id != m.id and new.canonical_version == 1
    assert [(s.value, s.value2, s.measured_at, s.original_unit) for s in out] == [
        (s.value, s.value2, s.measured_at, s.original_unit) for s in source
    ]
    assert [s.canonical_value for s in out] == pytest.approx([5, 10])
    with pytest.raises(InvalidTag):
        c.decrypt(new.payload_ciphertext, context=m.aad_context("payload_ciphertext"))


def test_chunk_repair_preserves_current_terminal_lanes_without_preparing(monkeypatch):
    m = chunk()
    c = cipher(m)
    source = [
        ChunkSample(AT, 90.091, None, 5, None, "mmol/L", "ready", 1, "MG/DL"),
        ChunkSample(
            AT + datetime.timedelta(microseconds=1),
            90.091,
            None,
            canonical_status="unconvertible",
            canonical_version=1,
        ),
    ]
    m.count, m.end_at = 2, source[-1].measured_at

    def unexpected(*args, **kwargs):
        raise AssertionError("current sample prepared again")

    monkeypatch.setattr("app.services.measurement._prepare_canonical_sample", unexpected)
    write_measurement_value(c, m, samples=source, mode="repair")
    assert samples(c, m) == source and m.canonical_version == 1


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


def test_dual_ciphertext_and_domain_separation():
    m = row(unit=" MG/DL ")
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(90.091, None, "kept"))
    assert m.unit == "mg/dL" and m.original_unit == "MG/DL"
    assert (m.canonical_unit, m.canonical_status, m.canonical_version) == ("mmol/L", "ready", 1)
    assert json.loads(
        c.decrypt_str(m.value_ciphertext, context=m.aad_context("value_ciphertext"))
    ) == {
        "value": 90.091,
        "value2": None,
    }
    assert canonical(c, m) == {"value": 5.0, "value2": None}
    assert c.decrypt_str(m.notes_ciphertext, context=m.aad_context("notes_ciphertext")) == "kept"
    for blob, context in (
        (m.canonical_value_ciphertext, m.aad_context("canonical_value_ciphertext")),
        (m.value_ciphertext, m.canonical_aad_context("value_ciphertext")),
        (m.value_ciphertext, m.aad_context("notes_ciphertext")),
        (
            m.canonical_value_ciphertext,
            field_aad("measurement_canonical", uuid.uuid4(), "canonical_value_ciphertext"),
        ),
    ):
        with pytest.raises(InvalidTag):
            c.decrypt(blob, context=context)
    other = FamilyCipher(family_id=str(uuid.uuid4()), _dek=bytearray(b"a" * 32))
    with pytest.raises(InvalidTag):
        other.decrypt(
            m.canonical_value_ciphertext,
            context=m.canonical_aad_context("canonical_value_ciphertext"),
        )


def test_unit_only_invalid_bp_pair_changes_no_ciphertext():
    m = row(MetricType.blood_pressure, "mmHg")
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(40.0, 80.0, None))
    before = snapshot(m)
    m.unit = "kPa"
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
    assert m.canonical_unit == canonical_unit
    assert m.original_unit == (unit.strip() or None if unit is not None else None)
    assert m.unit == {"deg F": "°F", "": canonical_unit, None: canonical_unit}.get(unit, unit)
    assert json.loads(
        c.decrypt_str(m.value_ciphertext, context=m.aad_context("value_ciphertext"))
    ) == {
        "value": value,
        "value2": value2,
    }


def test_custom_metric_has_no_canonical_numeric_ciphertext():
    m = row(MetricType.other, "custom scoops")
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(12, 3, None))
    assert (
        m.canonical_value_ciphertext,
        m.canonical_unit,
        m.canonical_status,
        m.canonical_version,
    ) == (None, None, "custom", 1)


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
    assert (
        m.canonical_status,
        m.canonical_version,
        m.canonical_value_ciphertext,
        m.canonical_unit,
    ) == ("unconvertible", 1, None, None)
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


def test_mirror_recomputes_from_original_under_current_registry(monkeypatch):
    import app.services.measurement_units as registry

    source, target = row(), row()
    src, dst = cipher(source), cipher(target)
    write_measurement_value(src, source, reading=MeasurementValue(90.091, None, None))
    monkeypatch.setattr(registry, "MEASUREMENT_REGISTRY_VERSION", 2)
    write_measurement_value(dst, target, reading=MeasurementValue(90.091, None, None))
    assert source.canonical_version == 1 and target.canonical_version == 2
    assert canonical(dst, target) == {"value": 5, "value2": None}
    with pytest.raises(InvalidTag):
        dst.decrypt(
            source.canonical_value_ciphertext,
            context=target.canonical_aad_context("canonical_value_ciphertext"),
        )


@pytest.mark.parametrize("mode", ["interactive", "archive"])
@pytest.mark.parametrize("fail_at", [2, 3])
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


def test_chunk_recomputes_canonical_lanes_and_header():
    m = chunk()
    c = cipher(m)
    supplied = ChunkSample(AT, 90.091, None, 999, None, "mmol/L", "ready", 50)
    write_measurement_value(c, m, samples=[supplied])
    assert samples(c, m) == [replace(supplied, canonical_value=5, canonical_version=1)]
    assert m.canonical_version == 1 and m.unit == "mg/dL"
    with pytest.raises(InvalidTag):
        c.decrypt(m.payload_ciphertext, context=b"measurement_chunk:" + str(uuid.uuid4()).encode())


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
    assert samples(c, m) == [
        ChunkSample(AT, 9999, None, canonical_status="unconvertible", canonical_version=1)
    ]
    assert m.canonical_version == 1
    before = snapshot(m)
    with pytest.raises(ChunkCodecError):
        write_measurement_value(c, m, mode="archive", samples=[ChunkSample(AT, float("inf"), None)])
    assert snapshot(m) == before


@pytest.mark.parametrize(
    "sample,want_status,want_version",
    [
        (ChunkSample(AT, 90.091, None), "pending", None),
        (ChunkSample(AT, 90.091, None, 5, None, "mmol/L", "ready", None), "pending", None),
        (ChunkSample(AT, 90.091, None, 5, None, "mmol/L", "ready", 2), "pending", None),
        (ChunkSample(AT, 90.091, None, 5, None, "mmol/L", "ready", 1), "ready", 1),
        (ChunkSample(AT, 90.091, None, 6, None, "mmol/L", "ready", 1), "pending", None),
        (ChunkSample(AT, 90.091, None, 5, None, "mg/dL", "ready", 1), "pending", None),
        (
            ChunkSample(AT, 90.091, None, canonical_status="unconvertible", canonical_version=1),
            "unconvertible",
            1,
        ),
    ],
)
def test_preserve_never_promotes_missing_stale_or_inconsistent_lanes(
    sample, want_status, want_version
):
    m = chunk()
    c = cipher(m)
    write_measurement_value(c, m, mode="preserve", samples=[sample])
    out = samples(c, m)[0]
    assert (out.value, out.value2, out.measured_at) == (
        sample.value,
        sample.value2,
        sample.measured_at,
    )
    assert (out.canonical_status, out.canonical_version) == (want_status, want_version)
    assert out.canonical_value == (5 if want_status == "ready" else None)
    assert m.canonical_version == want_version


def test_preserve_mixed_chunk_does_not_label_header_current():
    m = chunk()
    m.count = 2
    c = cipher(m)
    original = [
        ChunkSample(AT, 90.091, None),
        ChunkSample(
            AT + datetime.timedelta(microseconds=1), 180.182, None, 10, None, "mmol/L", "ready", 1
        ),
    ]
    write_measurement_value(c, m, mode="preserve", samples=original)
    assert samples(c, m) == original
    assert m.canonical_version is None


def test_preserve_custom_terminal_and_validates_originals(monkeypatch):
    import app.services.measurement_units as registry

    m = chunk(MetricType.other, "scoops")
    c = cipher(m)
    original = ChunkSample(AT, 3, None, canonical_status="custom", canonical_version=1)
    prepare = registry.prepare_measurement_value
    calls = []

    def checking_prepare(*args):
        calls.append(args)
        return prepare(*args)

    monkeypatch.setattr(registry, "prepare_measurement_value", checking_prepare)
    write_measurement_value(c, m, mode="preserve", samples=[original])
    assert samples(c, m) == [original] and m.canonical_version == 1
    assert calls == [(MetricType.other, 3, None, "scoops")]


def test_row_preserve_validates_current_canonical_and_does_not_promote_pending():
    m = row()
    c = cipher(m)
    reading = MeasurementValue(90.091, None, None)
    write_measurement_value(c, m, reading=reading)
    write_measurement_value(c, m, mode="preserve", reading=reading)
    assert canonical(c, m) == {"value": 5, "value2": None}
    m.canonical_value_ciphertext = c.encrypt_str(
        json.dumps({"value": 6, "value2": None}),
        context=m.canonical_aad_context("canonical_value_ciphertext"),
    )
    write_measurement_value(c, m, mode="preserve", reading=reading)
    assert (m.canonical_value_ciphertext, m.canonical_status, m.canonical_version) == (
        None,
        "pending",
        None,
    )
    write_measurement_value(c, m, mode="preserve", reading=reading)
    assert (m.canonical_value_ciphertext, m.canonical_status, m.canonical_version) == (
        None,
        "pending",
        None,
    )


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


@pytest.mark.parametrize(
    "kind", ["current", "missing", "old", "future", "wrong_pair", "wrong_unit", "wrong_status"]
)
def test_restore_authenticates_and_classifies_without_reencrypting(kind):
    m = row()
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(90.091, None, "original note"))
    if kind == "missing":
        m.canonical_value_ciphertext = m.canonical_unit = m.canonical_version = None
        m.canonical_status = "pending"
    elif kind in ("old", "future"):
        m.canonical_version = 0 if kind == "old" else 99
    elif kind == "wrong_pair":
        m.canonical_value_ciphertext = c.encrypt_str(
            json.dumps({"value": 500, "value2": None}),
            context=m.canonical_aad_context("canonical_value_ciphertext"),
        )
    elif kind == "wrong_unit":
        m.canonical_unit = "mg/dL"
    elif kind == "wrong_status":
        m.canonical_status = "custom"
    before = snapshot(m)
    write_measurement_value(c, m, mode="restore")
    assert (m.value_ciphertext, m.notes_ciphertext) == before[:2]
    if kind == "current":
        assert snapshot(m) == before
    else:
        assert (
            m.canonical_status,
            m.canonical_version,
            m.canonical_value_ciphertext,
            m.canonical_unit,
        ) == ("pending", None, None, None)


def test_restore_corrupt_current_canonical_aborts():
    m = row()
    c = cipher(m)
    write_measurement_value(c, m, reading=MeasurementValue(90.091, None, None))
    m.canonical_value_ciphertext = m.canonical_value_ciphertext[:-1] + bytes(
        [m.canonical_value_ciphertext[-1] ^ 1]
    )
    before = snapshot(m)
    with pytest.raises(InvalidTag):
        write_measurement_value(c, m, mode="restore")
    assert snapshot(m) == before


@pytest.mark.parametrize(
    "metric,unit,value,status",
    [(MetricType.other, "cups", 5, "custom"), (MetricType.weight, "cups", 5, "unconvertible")],
)
def test_restore_valid_terminal_rows(metric, unit, value, status):
    m = row(metric, unit)
    c = cipher(m)
    write_measurement_value(c, m, mode="archive", reading=MeasurementValue(value, None, None))
    before = snapshot(m)
    write_measurement_value(c, m, mode="restore")
    assert m.canonical_status == status
    assert snapshot(m) == before


@pytest.mark.parametrize(
    "kind", ["current", "old_header", "null_header", "pending", "wrong_pair", "v1"]
)
def test_restored_chunk_invalidates_lanes_without_changing_ciphertext(kind):
    import zstandard

    from app.services.measurement import _chunk_samples

    m = chunk()
    c = cipher(m)
    write_measurement_value(c, m, samples=[ChunkSample(AT, 90.091, None)])
    if kind == "old_header":
        m.canonical_version = 99
    elif kind == "null_header":
        m.canonical_version = None
    elif kind == "pending":
        write_measurement_value(c, m, mode="preserve", samples=[ChunkSample(AT, 90.091, None)])
    elif kind == "wrong_pair":
        payload = json.loads(
            zstandard.ZstdDecompressor().decompress(
                c.decrypt(m.payload_ciphertext, context=m.aad_context("payload_ciphertext"))
            )
        )
        payload["cv"] = [500]
        m.payload_ciphertext = c.encrypt(
            zstandard.ZstdCompressor().compress(json.dumps(payload).encode()),
            context=m.aad_context("payload_ciphertext"),
        )
    elif kind == "v1":
        payload = {
            "fmt": 1,
            "t0": int(AT.timestamp() * 1_000_000),
            "dt": [],
            "v": [90.091],
            "v2": None,
        }
        m.payload_ciphertext = c.encrypt(
            zstandard.ZstdCompressor().compress(json.dumps(payload).encode()),
            context=m.aad_context("payload_ciphertext"),
        )
    before = m.payload_ciphertext
    write_measurement_value(c, m, mode="restore")
    assert m.payload_ciphertext == before
    assert m.canonical_version == (1 if kind == "current" else 0)
    projected = _chunk_samples(c, m)[0]
    assert projected.canonical_status == ("ready" if kind == "current" else "pending")
    assert projected.canonical_value == (5 if kind == "current" else None)
    # Subsequent compaction/rewrite cannot revive invalidated encrypted lanes.
    write_measurement_value(c, m, samples=_chunk_samples(c, m), mode="preserve")
    assert samples(c, m)[0].canonical_status == ("ready" if kind == "current" else "pending")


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
def test_chunk_sample_provenance_is_sanitized_and_survives_invalidation(mode):
    from app.services.measurement import _chunk_samples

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
        m.canonical_version = 99
        write_measurement_value(c, m, mode="restore")
    assert [s.original_unit for s in _chunk_samples(c, m)] == ["lbs", None, None]
    assert m.original_unit is None


@pytest.mark.parametrize("fmt", [1, 2])
@pytest.mark.parametrize("original", [None, "lbs"])
def test_legacy_chunk_without_provenance_lane_uses_only_its_header(fmt, original):
    import zstandard

    from app.services.measurement import _chunk_samples, explode_chunk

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
    sample = _chunk_samples(c, m)[0]
    assert sample.original_unit == original and sample.canonical_status == "pending"
    assert explode_chunk(c, m)[0][0].original_unit == original
    write_measurement_value(c, m, samples=[sample], mode="preserve")
    assert _chunk_samples(c, m)[0] == sample


@pytest.mark.parametrize("finish", ["commit", "rollback"])
@pytest.mark.parametrize("mode", ["repair", "restore"])
async def test_canonical_metadata_write_refuses_a_retired_transaction(db_session, finish, mode):
    from app.security.boundary import open_family_cipher
    from tests.crypto_write_cases import PRINCIPAL, seed_crypto_family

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
            write_measurement_value(c, m, mode=mode)
        assert snapshot(m) == before


@pytest.mark.parametrize("mode", ["repair", "restore"])
async def test_canonical_metadata_write_refuses_a_read_only_lease(db_session, mode):
    from app.security.boundary import open_family_cipher
    from tests.crypto_write_cases import PRINCIPAL, seed_crypto_family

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
            write_measurement_value(c, m, mode=mode)
    assert snapshot(m) == before
