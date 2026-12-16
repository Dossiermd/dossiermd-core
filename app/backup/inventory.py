"""Inventory before inflation; actual-byte checks before yielding any output.

This module and limits are deliberately stdlib-only. They run in the isolated
operator image, never importing application settings, models or credentials.
"""

from __future__ import annotations

import json
import math
import stat
import struct
import uuid
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, BinaryIO

from app.backup.limits import BackupLimits, BackupValidationError, DecodeBudget

CHUNK = 65536


@dataclass(frozen=True)
class InventoryEntry:
    name: str
    offset: int
    compressed_bytes: int
    decoded_bytes: int
    crc: int
    codec: int
    max_bytes: int


@dataclass(frozen=True)
class ZipInventory:
    entries: tuple[InventoryEntry, ...]


def _read(source: BinaryIO, offset: int, size: int) -> bytes:
    if offset < 0 or size < 0:
        raise BackupValidationError()
    if not size:
        return b""
    source.seek(offset)
    raw = b"".join(source.read(min(CHUNK, size - at)) for at in range(0, size, CHUNK))
    if len(raw) != size:
        raise BackupValidationError()
    return raw


def canonical_name(name: str) -> bool:
    if name == "manifest.json":
        return True
    if not name.startswith("documents/") or not name.endswith(".bin"):
        return False
    try:
        return name == f"documents/{uuid.UUID(name[10:-4])}.bin"
    except ValueError:
        return False


def _zip64(extra: bytes, values: list[int], sentinels: list[int]) -> list[int]:
    found = None
    at = 0
    while at < len(extra):
        if at + 4 > len(extra):
            raise BackupValidationError()
        kind, size = struct.unpack_from("<HH", extra, at)
        at += 4
        if at + size > len(extra):
            raise BackupValidationError()
        if kind == 1:
            if found is not None:
                raise BackupValidationError()
            found = extra[at : at + size]
        at += size
    pos = 0
    for i, sentinel in enumerate(sentinels):
        if values[i] == sentinel:
            width = 4 if sentinel == 0xFFFF else 8
            if found is None or pos + width > len(found):
                raise BackupValidationError()
            values[i] = int.from_bytes(found[pos : pos + width], "little")
            pos += width
    return values


def inventory_zip(source: BinaryIO, limits: BackupLimits) -> ZipInventory:
    try:
        return _inventory_zip(source, limits)
    except BackupValidationError:
        raise
    except (ValueError, OSError, struct.error, UnicodeError, OverflowError):
        raise BackupValidationError() from None


def _inventory_zip(source: BinaryIO, limits: BackupLimits) -> ZipInventory:
    source.seek(0, 2)
    length = source.tell()
    # Normal archives have no comment: do not read payload in a speculative tail.
    end = length - 22
    footer = _read(source, end, 22)
    if footer[:4] != b"PK\x05\x06" or struct.unpack_from("<H", footer, 20)[0] != 0:
        tail = _read(source, max(0, length - 65557), min(length, 65557))
        at = tail.rfind(b"PK\x05\x06")
        if at < 0 or at + 22 > len(tail):
            raise BackupValidationError()
        footer = tail[at : at + 22]
        end = length - len(tail) + at
        if end + 22 + struct.unpack_from("<H", footer, 20)[0] != length:
            raise BackupValidationError()
    _, disk, cd_disk, disk_count, count, cd_size, cd_offset, _ = struct.unpack("<4s4H2IH", footer)
    if disk or cd_disk or disk_count != count:
        raise BackupValidationError()
    boundary = end
    if count == 0xFFFF or cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
        locator = _read(source, end - 20, 20)
        signature, start_disk, pos, disks = struct.unpack("<4sIQI", locator)
        if signature != b"PK\x06\x07" or start_disk or disks != 1:
            raise BackupValidationError()
        record = _read(source, pos, 56)
        sig, size, _, _, d, cdd, dc, count, cd_size, cd_offset = struct.unpack("<4sQ2H2I4Q", record)
        if sig != b"PK\x06\x06" or size != 44 or d or cdd or dc != count or pos + 56 != end - 20:
            raise BackupValidationError()
        boundary = pos
    if count > limits.max_members:
        raise BackupValidationError("input_limit_exceeded")
    if count < 1 or cd_offset + cd_size != boundary:
        raise BackupValidationError()
    pos = cd_offset
    entries = []
    names: set[str] = set()
    intervals = []
    declared = DecodeBudget(limits.max_decoded_bytes)
    for _ in range(count):
        if pos + 46 > boundary:
            raise BackupValidationError()
        header = _read(source, pos, 46)
        fields = struct.unpack("<4s6H3I5H2I", header)
        (
            sig,
            _,
            _,
            flags,
            codec,
            _,
            _,
            crc,
            compressed,
            decoded,
            nl,
            el,
            cl,
            disk,
            _,
            attrs,
            local,
        ) = fields
        if sig != b"PK\x01\x02" or codec not in {0, 8} or flags & ~0x80E:
            raise BackupValidationError()
        # Old writers may omit the Unix type bits; explicit types must be regular
        # files, regardless of the claimed creator OS. Refuse DOS directory,
        # volume-label, device and NTFS reparse-point attributes too.
        if stat.S_IFMT(attrs >> 16) not in {0, stat.S_IFREG} or attrs & 0x458:
            raise BackupValidationError()
        if flags & 6 and codec != 8 or not 1 <= nl <= 58 or pos + 46 + nl + el + cl > boundary:
            raise BackupValidationError()
        raw_name = _read(source, pos + 46, nl)
        name = raw_name.decode("ascii")
        if not canonical_name(name) or name in names:
            raise BackupValidationError()
        names.add(name)
        extra = _read(source, pos + 46 + nl, el)
        decoded, compressed, local, disk = _zip64(
            extra, [decoded, compressed, local, disk], [0xFFFFFFFF] * 3 + [0xFFFF]
        )
        if disk:
            raise BackupValidationError()
        maximum = limits.max_manifest_bytes if name == "manifest.json" else limits.max_member_bytes
        if decoded > maximum:
            raise BackupValidationError("input_limit_exceeded")
        declared.consume(decoded)
        lh = _read(source, local, 30)
        ls, _, lf, lc, _, _, lcrc, lcompressed, ldecoded, lnl, lel = struct.unpack("<4s5H3I2H", lh)
        if ls != b"PK\x03\x04" or lf != flags or lc != codec or lnl != nl:
            raise BackupValidationError()
        if _read(source, local + 30, lnl) != raw_name:
            raise BackupValidationError()
        lextra = _read(source, local + 30 + lnl, lel)
        ldecoded, lcompressed = _zip64(lextra, [ldecoded, lcompressed], [0xFFFFFFFF] * 2)
        if not flags & 8 and (lcrc, lcompressed, ldecoded) != (crc, compressed, decoded):
            raise BackupValidationError()
        data = local + 30 + lnl + lel
        stop = data + compressed
        if flags & 8:
            descriptor = _read(source, stop, 4)
            prefix = 4 if descriptor == b"PK\x07\x08" else 0
            wide = compressed > 0xFFFFFFFF or decoded > 0xFFFFFFFF or b"\x01\x00" == lextra[:2]
            fmt = "<IQQ" if wide else "<III"
            size = struct.calcsize(fmt)
            if struct.unpack(fmt, _read(source, stop + prefix, size)) != (crc, compressed, decoded):
                raise BackupValidationError()
            stop += prefix + size
        if local < 0 or stop > cd_offset:
            raise BackupValidationError()
        intervals.append((local, stop))
        entries.append(InventoryEntry(name, data, compressed, decoded, crc, codec, maximum))
        pos += 46 + nl + el + cl
    if pos != boundary or "manifest.json" not in names:
        raise BackupValidationError()
    cursor = 0
    for start, stop in sorted(intervals):
        if start != cursor:
            raise BackupValidationError()
        cursor = stop
    if cursor != cd_offset:
        raise BackupValidationError()
    return ZipInventory(tuple(entries))


def iter_decoded_member(
    source: BinaryIO, entry: InventoryEntry, budget: DecodeBudget
) -> Iterator[bytes]:
    member = DecodeBudget(entry.max_bytes)
    decoder = zlib.decompressobj(-15) if entry.codec == 8 else None
    crc = 0
    try:
        offset, remaining = entry.offset, entry.compressed_bytes
        while remaining:
            raw = _read(source, offset, min(CHUNK, remaining))
            remaining -= len(raw)
            offset += len(raw)
            while raw:
                data = decoder.decompress(raw, CHUNK) if decoder else raw
                raw = decoder.unconsumed_tail if decoder else b""
                budget.consume(len(data))
                member.consume(len(data))
                crc = zlib.crc32(data, crc)
                if data:
                    yield data
                if decoder and decoder.unused_data:
                    raise BackupValidationError()
        # zlib can retain decoded bytes after consuming all compressed input.
        # Drain with bounded empty-input calls before accepting EOF/CRC/length.
        while decoder and not decoder.eof:
            data = decoder.decompress(b"", CHUNK)
            if not data:
                break
            budget.consume(len(data))
            member.consume(len(data))
            crc = zlib.crc32(data, crc)
            yield data
        if decoder and not decoder.eof:
            raise BackupValidationError()
        if member.used != entry.decoded_bytes or crc != entry.crc:
            raise BackupValidationError()
    except (zlib.error, OSError, OverflowError):
        raise BackupValidationError() from None


def _scan_json(text: str, max_bytes: int, max_depth: int) -> None:
    # A grammar-aware allocation-free pass bounds containers and values before
    # json.loads builds Python lists/dicts. Strings are scanned, never sliced.
    stack: list[list[Any]] = []
    total = 0
    root = False
    pos = 0
    length = len(text)

    def value() -> None:
        nonlocal total, root
        total += 1
        if total > max_bytes:
            raise BackupValidationError("input_limit_exceeded")
        if not stack:
            if root:
                raise BackupValidationError()
            root = True
        else:
            parent = stack[-1]
            if parent[1] not in {"value", "first"}:
                raise BackupValidationError()
            parent[2] += 1
            if parent[2] > max_bytes // 2:
                raise BackupValidationError("input_limit_exceeded")
            parent[1] = "comma"

    while pos < length:
        char = text[pos]
        if char in " \t\r\n":
            pos += 1
            continue
        if char in "{[":
            value()
            stack.append([char, "key_first" if char == "{" else "first", 0])
            if len(stack) > max_depth:
                raise BackupValidationError("input_limit_exceeded")
            pos += 1
        elif char == '"':
            key = bool(stack and stack[-1][0] == "{" and stack[-1][1] in {"key", "key_first"})
            if key:
                stack[-1][1] = "colon"
            else:
                value()
            pos += 1
            while pos < length and text[pos] != '"':
                if text[pos] == "\\":
                    pos += 1
                pos += 1
            if pos == length:
                raise BackupValidationError()
            pos += 1
        elif char in "}]":
            if not stack:
                raise BackupValidationError()
            opening, state, _ = stack.pop()
            if (opening, char) not in {("{", "}"), ("[", "]")} or state not in {
                "comma",
                "first",
                "key_first",
            }:
                raise BackupValidationError()
            pos += 1
        elif char == ":":
            if not stack or stack[-1][1] != "colon":
                raise BackupValidationError()
            stack[-1][1] = "value"
            pos += 1
        elif char == ",":
            if not stack or stack[-1][1] != "comma":
                raise BackupValidationError()
            stack[-1][1] = "key" if stack[-1][0] == "{" else "value"
            pos += 1
        else:
            value()
            start = pos
            while pos < length and text[pos] not in ",]} \t\r\n":
                pos += 1
            if start == pos:
                raise BackupValidationError()
    if stack or not root:
        raise BackupValidationError()


def read_bounded_json(chunks: Iterable[bytes], *, max_bytes: int, max_depth: int) -> dict[str, Any]:
    budget = DecodeBudget(max_bytes)
    raw = bytearray()
    for chunk in chunks:
        budget.consume(len(chunk))
        raw.extend(chunk)
    try:
        text = raw.decode("utf-8")
        del raw
        _scan_json(text, max_bytes, max_depth)

        def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
            result = {}
            for key, value in items:
                if key in result:
                    raise BackupValidationError()
                result[key] = value
            return result

        def finite(value: str) -> float:
            result = float(value)
            if not math.isfinite(result):
                raise BackupValidationError()
            return result

        def constant(value: str) -> Any:
            raise BackupValidationError()

        result = json.loads(
            text, object_pairs_hook=pairs, parse_constant=constant, parse_float=finite
        )
        if not isinstance(result, dict):
            raise BackupValidationError()

        def unicode_values(value: Any) -> None:
            if isinstance(value, str):
                value.encode("utf-8")
            elif isinstance(value, dict):
                for key, item in value.items():
                    key.encode("utf-8")
                    unicode_values(item)
            elif isinstance(value, list):
                for item in value:
                    unicode_values(item)

        unicode_values(result)
        return result
    except BackupValidationError:
        raise
    except (ValueError, UnicodeError, RecursionError):
        raise BackupValidationError() from None


def check_json_shape(value: Any, limits: BackupLimits) -> None:
    """Bound the already-materialized compatibility adapter before encoding it."""
    tokens = DecodeBudget(limits.max_legacy_bytes)

    def visit(current: Any, depth: int) -> None:
        tokens.consume(1)
        if isinstance(current, (dict, list)):
            depth += 1
            if depth > limits.max_json_depth or len(current) > limits.max_legacy_bytes // 2:
                raise BackupValidationError("input_limit_exceeded")
            if isinstance(current, dict):
                for key, item in current.items():
                    if not isinstance(key, str):
                        raise BackupValidationError()
                    if len(key) > limits.max_legacy_bytes:
                        raise BackupValidationError("input_limit_exceeded")
                    visit(item, depth)
            else:
                for item in current:
                    visit(item, depth)
        elif isinstance(current, str):
            if len(current) > limits.max_legacy_bytes:
                raise BackupValidationError("input_limit_exceeded")
        elif current is not None and type(current) not in {int, float, bool}:
            raise BackupValidationError()

    visit(value, 0)


def iter_legacy_json(source: BinaryIO, limits: BackupLimits) -> Iterator[bytes]:
    """Read at most the legacy ceiling plus one sentinel byte, never read()."""
    seen = 0
    while True:
        raw = source.read(min(CHUNK, limits.max_legacy_bytes - seen + 1))
        if not raw:
            return
        seen += len(raw)
        yield raw
        if seen > limits.max_legacy_bytes:
            raise BackupValidationError("input_limit_exceeded")
