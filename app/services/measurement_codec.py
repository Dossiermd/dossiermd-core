"""Pack/unpack for measurement chunk payloads.

One chunk holds one UTC day of one device series' readings as a columnar,
delta-encoded, zstd-compressed JSON document — the *plaintext* the family
cipher encrypts. Compression MUST precede encryption (ciphertext is
incompressible), which is the whole reason this module exists.

Format (``fmt`` 2; v1 has only the original lanes)::

    { "fmt": 2,
      "t0": <epoch MICROseconds of the first sample>,
      "dt": [<µs delta to the previous sample>, ...],   # len == count - 1
      "v":  [<value>, ...],                              # len == count
      "v2": [<value2 | null>, ...] | null,              # null when all-null
      "cv": [...], "cv2": [...], "cu": [...],
      "cs": [...], "cver": [...], "ou": [...] }                     # full-length canonical lanes

Microseconds, not milliseconds: ``measured_at`` is µs-precision timestamptz and
exact-timestamp equality is essential (overwrite dedup, the read-merge
row-wins guard) — a lossy round-trip would silently rewrite timestamps.
Samples are sorted ascending by time. Notes never ride a chunk (rows with
notes are excluded from compaction), so fmt 1 has no notes lane by design.
"""

from __future__ import annotations

import datetime
import json
import math
from dataclasses import dataclass, replace

import zstandard

CODEC_FMT = 2

# Decompression bound: defence-in-depth against our own bugs (forging chunk
# ciphertext requires the DEK, so a hostile bomb implies key compromise).
# Includes a 256-character provenance spelling (up to 1536 escaped JSON bytes).
_MAX_BYTES_PER_SAMPLE = 2048
_DECOMPRESS_SLACK = 4096
MAX_CHUNK_PLAINTEXT = 32 * 1024 * 1024  # hard cap, whatever count claims


class ChunkCodecError(ValueError):
    """A chunk payload that cannot be packed or unpacked safely."""


@dataclass(frozen=True)
class ChunkSample:
    """One reading inside a chunk — the codec's unit of exchange."""

    measured_at: datetime.datetime  # tz-aware UTC
    value: float
    value2: float | None
    canonical_value: float | None = None
    canonical_value2: float | None = None
    canonical_unit: str | None = None
    canonical_status: str = "pending"
    canonical_version: int | None = None
    original_unit: str | None = None
    custom_metric: str | None = None


def _finite(value: object) -> bool:
    try:
        return (
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        )
    except OverflowError:
        return False


def _validate_sample(s: ChunkSample) -> None:
    if not _finite(s.value) or (s.value2 is not None and not _finite(s.value2)):
        raise ChunkCodecError("chunk contains non-finite or invalid original values")
    if s.canonical_status not in ("pending", "ready", "unconvertible", "custom"):
        raise ChunkCodecError("invalid canonical status")
    if s.canonical_version is not None and (
        type(s.canonical_version) is not int or s.canonical_version < 1
    ):
        raise ChunkCodecError("invalid canonical version")
    if s.canonical_unit is not None and not isinstance(s.canonical_unit, str):
        raise ChunkCodecError("invalid canonical unit")
    if s.canonical_status == "ready":
        if (
            not _finite(s.canonical_value)
            or s.canonical_unit is None
            or s.canonical_version is None
            or (s.value2 is None) != (s.canonical_value2 is None)
            or (s.canonical_value2 is not None and not _finite(s.canonical_value2))
        ):
            raise ChunkCodecError("incomplete or invalid ready canonical values")
    elif s.canonical_value is not None or s.canonical_value2 is not None:
        raise ChunkCodecError("nonready sample has canonical values")


def _epoch_us(dt: datetime.datetime) -> int:
    if dt.tzinfo is None:
        # The SQLite test lane returns naive datetimes for DateTime(timezone=True);
        # treat naive as UTC, matching _rollup_day's normalisation direction.
        dt = dt.replace(tzinfo=datetime.UTC)
    return round(dt.timestamp() * 1_000_000)


def _from_epoch_us(us: int) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(us / 1_000_000, tz=datetime.UTC)


def pack_samples(samples: list[ChunkSample]) -> bytes:
    """Samples → compressed plaintext bytes (encrypt-me). Sorts ascending by
    (time, value) for determinism; rejects empties and non-finite values."""
    if not samples:
        raise ChunkCodecError("cannot pack an empty chunk")
    for s in samples:
        _validate_sample(s)
    ordered = sorted(samples, key=lambda s: (_epoch_us(s.measured_at), s.value))
    times = [_epoch_us(s.measured_at) for s in ordered]
    doc: dict[str, object] = {
        "fmt": CODEC_FMT,
        "t0": times[0],
        "dt": [b - a for a, b in zip(times, times[1:], strict=False)],
        "v": [s.value for s in ordered],
        "cv": [s.canonical_value for s in ordered],
        "cv2": [s.canonical_value2 for s in ordered],
        "cu": [s.canonical_unit for s in ordered],
        "cs": [s.canonical_status for s in ordered],
        "cver": [s.canonical_version for s in ordered],
        "ou": [s.original_unit for s in ordered],
    }
    if any(s.value2 is not None for s in ordered):
        doc["v2"] = [s.value2 for s in ordered]
    else:
        doc["v2"] = None
    cm = next((s.custom_metric for s in ordered if s.custom_metric is not None), None)
    if cm is not None:
        doc["cm"] = cm
    raw = json.dumps(doc, separators=(",", ":")).encode()
    if len(raw) > MAX_CHUNK_PLAINTEXT:
        raise ChunkCodecError("chunk plaintext exceeds size limit")
    return zstandard.ZstdCompressor().compress(raw)


def unpack_samples(
    payload: bytes, *, expected_count: int | None = None, legacy_original_unit: str | None = None
) -> list[ChunkSample]:
    """Compressed plaintext bytes → samples, with a bounded decompress. Pass the
    chunk row's Tier-0 ``count`` as ``expected_count`` to bound the output tightly
    (and to fail loudly on a count/payload mismatch)."""
    try:
        return _unpack_samples(
            payload, expected_count=expected_count, legacy_original_unit=legacy_original_unit
        )
    except ChunkCodecError:
        raise
    except (RecursionError, TypeError, ValueError, KeyError, IndexError, OverflowError) as exc:
        raise ChunkCodecError("invalid chunk payload") from exc


def _unpack_samples(
    payload: bytes, *, expected_count: int | None, legacy_original_unit: str | None
) -> list[ChunkSample]:
    bound = MAX_CHUNK_PLAINTEXT
    if expected_count is not None:
        if type(expected_count) is not int or expected_count < 1:
            raise ChunkCodecError("invalid expected chunk count")
        bound = min(bound, expected_count * _MAX_BYTES_PER_SAMPLE + _DECOMPRESS_SLACK)
    try:
        size = zstandard.frame_content_size(payload)
        if size != zstandard.CONTENTSIZE_UNKNOWN and size > bound:
            raise ChunkCodecError("chunk plaintext exceeds size limit")
        raw = zstandard.ZstdDecompressor().decompress(payload, max_output_size=bound)
    except zstandard.ZstdError as exc:
        raise ChunkCodecError("chunk payload failed to decompress") from exc
    if len(raw) > bound:
        raise ChunkCodecError("chunk plaintext exceeds size limit")
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ChunkCodecError("chunk payload is not valid JSON") from exc
    if not isinstance(doc, dict) or type(doc.get("fmt")) is not int or doc["fmt"] not in (1, 2):
        raise ChunkCodecError("unknown chunk format")
    # Both formats are a flat object of scalar lanes: no nested objects/arrays,
    # including unknown fields. Do not recursively traverse decoded input.
    for lane in doc.values():
        if isinstance(lane, dict) or (
            isinstance(lane, list) and any(isinstance(v, (dict, list)) for v in lane)
        ):
            raise ChunkCodecError("invalid chunk nesting")
    values = doc.get("v")
    deltas = doc.get("dt")
    if not isinstance(values, list) or not values or not isinstance(deltas, list):
        raise ChunkCodecError("invalid chunk original lanes")
    if len(deltas) != len(values) - 1:
        raise ChunkCodecError("chunk delta/value length mismatch")
    v2s = doc.get("v2")
    if v2s is not None and (not isinstance(v2s, list) or len(v2s) != len(values)):
        raise ChunkCodecError("chunk value2/value length mismatch")
    if expected_count is not None and len(values) != expected_count:
        raise ChunkCodecError("chunk count mismatch")
    if type(doc.get("t0")) is not int or any(type(d) is not int or d < 0 for d in deltas):
        raise ChunkCodecError("invalid chunk timestamps")
    if doc["fmt"] == 2:
        for lane in ("cv", "cv2", "cu", "cs", "cver"):
            if not isinstance(doc.get(lane), list) or len(doc[lane]) != len(values):
                raise ChunkCodecError("chunk canonical lane length mismatch")
    originals = doc.get("ou", [legacy_original_unit] * len(values))
    if not isinstance(originals, list) or len(originals) != len(values):
        raise ChunkCodecError("chunk provenance lane length mismatch")
    cm = doc.get("cm")
    if cm is not None and not isinstance(cm, str):
        raise ChunkCodecError("invalid chunk custom_metric")
    times = [doc["t0"]]
    for d in deltas:
        times.append(times[-1] + d)
    samples = []
    for i, (t, v) in enumerate(zip(times, values, strict=True)):
        try:
            at = _from_epoch_us(t)
        except (OverflowError, ValueError, OSError) as exc:
            raise ChunkCodecError("invalid chunk timestamp range") from exc
        sample = ChunkSample(at, v, v2s[i] if v2s is not None else None)
        if doc["fmt"] == 2:
            sample = ChunkSample(
                at,
                v,
                sample.value2,
                doc["cv"][i],
                doc["cv2"][i],
                doc["cu"][i],
                doc["cs"][i],
                doc["cver"][i],
            )
        # Provenance is carried data; malformed metadata never invalidates values.
        sample = replace(
            sample,
            original_unit=originals[i] if isinstance(originals[i], str) else None,
            custom_metric=cm if doc["fmt"] == 2 else None,
        )
        _validate_sample(sample)
        samples.append(sample)
    return samples
