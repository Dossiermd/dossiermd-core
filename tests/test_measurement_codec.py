"""Codec round-trip guarantees for measurement chunk payloads.

The codec is the byte-level foundation of chunk compaction: if a round-trip is
lossy in any way (µs truncation, value drift, order instability), the
compactor's verify step and the read-merge dedup both break. These tests are
DB-less, like tests/test_crypto.py.
"""

from __future__ import annotations

import datetime
import json
import random
from dataclasses import replace

import pytest
import zstandard

from app.services.measurement_codec import (
    CODEC_FMT,
    ChunkCodecError,
    ChunkSample,
    pack_samples,
    unpack_samples,
)

UTC = datetime.UTC


def _at(us: int) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(us / 1_000_000, tz=UTC)


def test_round_trip_preserves_microseconds_and_values():
    samples = [
        ChunkSample(_at(1_700_000_000_123_456), 5.6, None),
        ChunkSample(_at(1_700_000_300_000_001), 5.9, None),
        ChunkSample(_at(1_700_000_600_999_999), 6.1, None),
    ]
    out = unpack_samples(pack_samples(samples), expected_count=3)
    assert out == samples


def test_round_trip_value2_blood_pressure():
    samples = [
        ChunkSample(_at(1_700_000_000_000_000), 120.0, 80.0),
        ChunkSample(_at(1_700_003_600_000_000), 118.0, None),
    ]
    out = unpack_samples(pack_samples(samples))
    assert out == samples


def test_all_null_value2_omitted_from_payload():
    samples = [ChunkSample(_at(1_700_000_000_000_000), 71.0, None)]
    raw = zstandard.ZstdDecompressor().decompress(pack_samples(samples), max_output_size=4096)
    assert json.loads(raw)["v2"] is None


def test_out_of_order_input_is_sorted():
    a = ChunkSample(_at(2_000_000), 2.0, None)
    b = ChunkSample(_at(1_000_000), 1.0, None)
    assert unpack_samples(pack_samples([a, b])) == [b, a]


def test_single_sample_chunk():
    samples = [ChunkSample(_at(1_700_000_000_000_000), 42.0, None)]
    assert unpack_samples(pack_samples(samples), expected_count=1) == samples


def test_naive_datetimes_treated_as_utc():
    # The SQLite test lane strips tzinfo from DateTime(timezone=True) columns.
    naive = datetime.datetime(2026, 1, 5, 8, 30, 0, 123456)  # noqa: DTZ001 — deliberate
    out = unpack_samples(pack_samples([ChunkSample(naive, 9.9, None)]))
    assert out[0].measured_at == naive.replace(tzinfo=UTC)


def test_dst_spanning_day_round_trips():
    # A UTC day is DST-agnostic by construction, but the samples' local-time
    # provenance isn't — verify wall-clock-irrelevant epoch math survives.
    base = datetime.datetime(2026, 3, 29, 0, 30, tzinfo=UTC)  # EU DST change day
    samples = [
        ChunkSample(base + datetime.timedelta(minutes=30 * i), float(i), None) for i in range(48)
    ]
    assert unpack_samples(pack_samples(samples), expected_count=48) == samples


def test_empty_chunk_rejected():
    with pytest.raises(ChunkCodecError):
        pack_samples([])


def test_non_finite_values_rejected():
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ChunkCodecError):
            pack_samples([ChunkSample(_at(0), bad, None)])
        with pytest.raises(ChunkCodecError):
            pack_samples([ChunkSample(_at(0), 1.0, bad)])


def test_unknown_format_rejected():
    doc = {"fmt": CODEC_FMT + 1, "t0": 0, "dt": [], "v": [1.0], "v2": None}
    payload = zstandard.ZstdCompressor().compress(json.dumps(doc).encode())
    with pytest.raises(ChunkCodecError):
        unpack_samples(payload)


def test_count_mismatch_rejected():
    payload = pack_samples([ChunkSample(_at(0), 1.0, None), ChunkSample(_at(1), 2.0, None)])
    with pytest.raises(ChunkCodecError):
        unpack_samples(payload, expected_count=3)


def test_decompression_bomb_bounded():
    # A payload whose decompressed size exceeds the expected_count bound must
    # fail as a codec error, never balloon in memory.
    doc = {"fmt": CODEC_FMT, "t0": 0, "dt": [1] * 9999, "v": [1.0] * 10000, "v2": None}
    payload = zstandard.ZstdCompressor().compress(json.dumps(doc).encode())
    with pytest.raises(ChunkCodecError):
        unpack_samples(payload, expected_count=1)


def test_garbage_payload_rejected():
    with pytest.raises(ChunkCodecError):
        unpack_samples(b"not zstd at all")


def test_fuzz_round_trip_random_series():
    rng = random.Random(20260707)  # noqa: S311 — seeded test fuzz, not crypto
    for _ in range(25):
        n = rng.randint(1, 400)
        t = rng.randrange(1_500_000_000_000_000, 1_800_000_000_000_000)
        samples = []
        for _ in range(n):
            t += rng.randrange(1, 10_000_000)  # 1 µs .. 10 s gaps
            samples.append(
                ChunkSample(
                    _at(t),
                    round(rng.uniform(-500, 500), rng.randint(0, 6)),
                    round(rng.uniform(0, 200), 2) if rng.random() < 0.3 else None,
                )
            )
        assert unpack_samples(pack_samples(samples), expected_count=n) == samples


def test_compression_ratio_on_cgm_shaped_day():
    # 288 five-minute glucose readings — the canonical target. Assert a real
    # ratio vs the ~57-64 B/reading ciphertext of row storage (smoke bound, not
    # a benchmark): well under 8 bytes/sample compressed.
    base = 1_700_000_000_000_000
    rng = random.Random(42)  # noqa: S311 — seeded test data, not crypto
    samples = [
        ChunkSample(_at(base + i * 300_000_000), round(5.5 + rng.uniform(-1.5, 2.5), 1), None)
        for i in range(288)
    ]
    packed = pack_samples(samples)
    assert len(packed) < 288 * 8
    assert unpack_samples(packed, expected_count=288) == samples


def _payload(doc):
    return zstandard.ZstdCompressor().compress(json.dumps(doc).encode())


def _v2():
    return {
        "fmt": 2,
        "t0": 1700000000123456,
        "dt": [],
        "v": [90.091],
        "v2": None,
        "cv": [5.0],
        "cv2": [None],
        "cu": ["mmol/L"],
        "cs": ["ready"],
        "cver": [1],
    }


def test_v1_remains_pending_and_preserves_originals():
    doc = {"fmt": 1, "t0": 1700000000123456, "dt": [1], "v": [90.091, 180.182], "v2": None}
    samples = unpack_samples(_payload(doc), expected_count=2)
    assert [s.value for s in samples] == [90.091, 180.182]
    assert samples[1].measured_at - samples[0].measured_at == datetime.timedelta(microseconds=1)
    assert [(s.canonical_value, s.canonical_status, s.canonical_version) for s in samples] == [
        (None, "pending", None),
        (None, "pending", None),
    ]


def test_v2_round_trip_keeps_each_sample_state_and_version():
    t = _at(1700000000123456)
    samples = [
        ChunkSample(t, 90.091, None, 5.0, None, "mmol/L", "ready", 1),
        ChunkSample(t + datetime.timedelta(microseconds=1), 180.182, None),
        ChunkSample(
            t + datetime.timedelta(microseconds=2),
            9999.0,
            None,
            None,
            None,
            None,
            "unconvertible",
            1,
        ),
        ChunkSample(t + datetime.timedelta(microseconds=3), 2, None, None, None, None, "custom", 1),
    ]
    assert unpack_samples(pack_samples(samples), expected_count=4) == samples
    doc = json.loads(zstandard.ZstdDecompressor().decompress(pack_samples(samples)))
    assert doc["fmt"] == 2
    assert doc["cv"] == [5.0, None, None, None]
    assert doc["cs"] == ["ready", "pending", "unconvertible", "custom"]


@pytest.mark.parametrize("lane", ["cv", "cv2", "cu", "cs", "cver"])
@pytest.mark.parametrize("bad", [[], [None, None], None, "private-document"])
def test_v2_rejects_malformed_canonical_lanes(lane, bad):
    doc = _v2()
    doc[lane] = bad
    with pytest.raises(ChunkCodecError) as caught:
        unpack_samples(_payload(doc))
    assert "private-document" not in str(caught.value)


@pytest.mark.parametrize(
    "changes",
    [
        {"fmt": 3},
        {"fmt": True},
        {"cs": ["private-status"]},
        {"cv": [None]},
        {"cu": [None]},
        {"cver": [None]},
        {"cver": [0]},
        {"cv": [float("nan")]},
        {"cv2": [float("inf")]},
        {"v2": [80.0]},  # a ready paired original needs its canonical second value
        {"cs": ["pending"]},
        {"cs": ["unconvertible"]},
        {"cs": ["custom"]},
        {"v": [float("inf")]},
        {"v2": [float("nan")]},
        {"v": "private-value"},
        {"dt": [1]},
        {"t0": "private-time"},
    ],
)
def test_v2_rejects_invalid_states_without_echoing_payload(changes):
    doc = {**_v2(), **changes}
    with pytest.raises(ChunkCodecError) as caught:
        unpack_samples(_payload(doc))
    assert "private-" not in str(caught.value)


def test_v2_empty_inr_unit_and_paired_values():
    t = _at(1700000000123456)
    samples = [
        ChunkSample(t, 1.2, None, 1.2, None, "", "ready", 1),
        ChunkSample(t, 16, 10, 120.00992, 75.0062, "mmHg", "ready", 1),
    ]
    assert unpack_samples(pack_samples(samples)) == samples


@pytest.mark.parametrize("status", ["pending", "custom", "unconvertible"])
def test_pack_rejects_canonical_numbers_on_nonready_samples(status):
    sample = ChunkSample(_at(0), 90, None, 5, None, "mmol/L", status, 1)
    with pytest.raises(ChunkCodecError):
        pack_samples([sample])


def test_v2_large_round_trip_preserves_sort_and_duplicate_timestamps():
    t = _at(1700000000123456)
    samples = [
        ChunkSample(
            t + datetime.timedelta(microseconds=i // 2),
            90.091,
            None,
            5.0,
            None,
            "mmol/L",
            "ready",
            1,
        )
        for i in range(30_000)
    ]
    assert unpack_samples(pack_samples(samples[::-1]), expected_count=30_000) == samples
    old = replace(samples[0], canonical_version=2)
    assert unpack_samples(pack_samples([old])) == [old]  # codec is structural, not the registry


def test_pack_and_unpack_enforce_plaintext_cap(monkeypatch):
    import app.services.measurement_codec as codec

    sample = ChunkSample(_at(0), 90.091, None, 5, None, "mmol/L", "ready", 1)
    payload = pack_samples([sample])
    monkeypatch.setattr(codec, "MAX_CHUNK_PLAINTEXT", 32)
    with pytest.raises(ChunkCodecError):
        pack_samples([sample])
    with pytest.raises(ChunkCodecError):
        unpack_samples(payload)


@pytest.mark.parametrize("fmt", [1, 2])
def test_deep_json_is_a_codec_error(fmt):
    import sys

    # A parser recursion failure must not escape the codec boundary.
    # Python 3.12's C JSON recursion limit can exceed the Python recursion limit.
    depth = max(10_000, sys.getrecursionlimit() + 100)
    raw = ('{"fmt":' + str(fmt) + ',"extra":' + "[" * depth + "0" + "]" * depth + "}").encode()
    payload = zstandard.ZstdCompressor().compress(raw)
    with pytest.raises(ChunkCodecError):
        unpack_samples(payload)


def test_nested_unknown_lane_is_rejected():
    raw = b'{"fmt":1,"t0":0,"dt":[],"v":[1],"extra":[[[0]]]}'
    with pytest.raises(ChunkCodecError):
        unpack_samples(zstandard.ZstdCompressor().compress(raw))


@pytest.mark.parametrize("payload", [None, "not bytes", 42, []])
def test_invalid_payload_type_is_a_codec_error(payload):
    with pytest.raises(ChunkCodecError):
        unpack_samples(payload)


def test_v2_keeps_per_sample_spelling_and_null_provenance():
    from dataclasses import replace

    at = datetime.datetime(2024, 1, 1, tzinfo=datetime.UTC)
    samples = [
        ChunkSample(at + datetime.timedelta(minutes=i), 100 + i, None, original_unit=u)
        for i, u in enumerate(("lbs", "lb", None))
    ]
    assert unpack_samples(pack_samples(samples), expected_count=3) == samples
    legacy = unpack_samples(
        pack_samples([replace(s, original_unit=None) for s in samples]), expected_count=3
    )
    assert [s.original_unit for s in legacy] == [None, None, None]


def test_provenance_lane_keeps_size_bounds_for_maximum_unicode_spellings():
    at = datetime.datetime(2024, 1, 1, tzinfo=datetime.UTC)
    samples = [
        ChunkSample(at + datetime.timedelta(minutes=i), 100, None, original_unit="\u2603" * 256)
        for i in range(100)
    ]
    assert unpack_samples(pack_samples(samples), expected_count=len(samples)) == samples


@pytest.mark.parametrize("lane", [[], ["lb", "lbs"], None])
def test_v2_refuses_malformed_provenance_lane_lengths(lane):
    at = datetime.datetime(2024, 1, 1, tzinfo=datetime.UTC)
    doc = json.loads(
        zstandard.ZstdDecompressor().decompress(pack_samples([ChunkSample(at, 100, None)]))
    )
    doc["ou"] = lane
    with pytest.raises(ChunkCodecError, match="provenance lane length"):
        unpack_samples(
            zstandard.ZstdCompressor().compress(json.dumps(doc).encode()), expected_count=1
        )
