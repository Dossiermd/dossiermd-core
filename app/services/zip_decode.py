"""Child-only ZIP admission and bounded, single-layer upload preparation.

Directory records and physical ranges are checked without constructing a ZipFile.
Only stored/deflate reach a decoder; encryption uses pyzipper's crypto primitives,
never its codec dispatch or ZipExtFile buffering.
"""

from __future__ import annotations

import mimetypes
import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

from parser_runner.contract import (
    ParserCode,
    ParserFailure,
    PreparationResult,
    PreparedFile,
    ProtectionResult,
    UploadPart,
)

_CHUNK = 64 * 1024
_DIRECTORY_FILES = 4096
_DIRECTORY_BYTES = 4 * 1024**2


def _invalid() -> ParserFailure:
    return ParserFailure(ParserCode.invalid_archive)


@dataclass
class ZipBudget:
    max_files: int
    max_total_bytes: int
    max_file_bytes: int
    used_files: int = field(default=0, init=False)
    used_bytes: int = field(default=0, init=False)
    current_file_bytes: int = field(default=0, init=False)
    directory_records: int = field(default=0, init=False)
    directory_bytes: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        if any(
            type(n) is not int or n < 1
            for n in (self.max_files, self.max_total_bytes, self.max_file_bytes)
        ):
            raise ParserFailure(ParserCode.invalid_request)
        self.max_files = min(self.max_files, 200)
        self.max_total_bytes = min(self.max_total_bytes, 100 * 1024**2)
        self.max_file_bytes = min(self.max_file_bytes, 25 * 1024**2)

    @property
    def remaining(self) -> int:
        return max(
            0,
            min(
                self.max_total_bytes - self.used_bytes,
                self.max_file_bytes - self.current_file_bytes,
            ),
        )

    def start_file(self) -> None:
        self.used_files += 1
        self.current_file_bytes = 0
        if self.used_files > self.max_files:
            raise ParserFailure(ParserCode.input_limit_exceeded)

    def consume(self, chunk: bytes) -> None:
        self.used_bytes += len(chunk)
        self.current_file_bytes += len(chunk)
        if self.used_bytes > self.max_total_bytes or self.current_file_bytes > self.max_file_bytes:
            raise ParserFailure(ParserCode.input_limit_exceeded)

    def member_failed(self) -> None:
        """Failed decoding never refunds work already charged to the request."""


@dataclass(frozen=True)
class _Member:
    name: str
    flags: int
    method: int
    crc: int
    compressed: int
    size: int
    data_start: int
    data_end: int
    raw_time: int
    aes: tuple[int, int, int] | None
    keep: bool


@dataclass(frozen=True)
class AdmittedZip:
    data: bytes
    members: tuple[_Member, ...]

    @property
    def needs_password(self) -> bool:
        return any(m.flags & 1 for m in self.members if m.keep)


def _directory(data: bytes) -> tuple[int, int, int]:
    # EOCD is the only backwards search: nested stored ZIP signatures are data.
    end = len(data)
    pos = data.rfind(b"PK\x05\x06", max(0, end - 65557))
    while pos >= 0:
        if pos + 22 <= end and pos + 22 + struct.unpack_from("<H", data, pos + 20)[0] == end:
            break
        pos = data.rfind(b"PK\x05\x06", max(0, end - 65557), pos)
    if pos < 0:
        raise _invalid()
    disk, directory_disk, disk_count, count, size, offset = struct.unpack_from(
        "<4H2I", data, pos + 4
    )
    if disk or directory_disk or disk_count != count:
        raise _invalid()
    directory_end = pos
    locator = pos - 20
    has_zip64 = locator >= 0 and data[locator : locator + 4] == b"PK\x06\x07"
    if count == 0xFFFF or size == 0xFFFFFFFF or offset == 0xFFFFFFFF or has_zip64:
        if not has_zip64:
            raise _invalid()
        disk64, record, disks = struct.unpack_from("<IQI", data, locator + 4)
        if (
            disk64
            or disks != 1
            or record + 56 > locator
            or data[record : record + 4] != b"PK\x06\x06"
        ):
            raise _invalid()
        record_size = struct.unpack_from("<Q", data, record + 4)[0]
        if (
            record_size < 44
            or record_size > _DIRECTORY_BYTES
            or record + 12 + record_size != locator
        ):
            raise _invalid()
        disk64, start_disk64, disk_count64, count64, size64, offset64 = struct.unpack_from(
            "<2I4Q", data, record + 16
        )
        if disk64 or start_disk64 or disk_count64 != count64:
            raise _invalid()
        if any(
            v != sentinel and v != actual
            for v, sentinel, actual in (
                (count, 0xFFFF, count64),
                (size, 0xFFFFFFFF, size64),
                (offset, 0xFFFFFFFF, offset64),
            )
        ):
            raise _invalid()
        count, size, offset = count64, size64, offset64
        directory_end = record
    if count > _DIRECTORY_FILES or size > _DIRECTORY_BYTES:
        raise ParserFailure(ParserCode.input_limit_exceeded)
    if offset > directory_end or size != directory_end - offset:
        raise _invalid()
    return offset, directory_end, count


def _extras(
    raw: bytes, *, method: int, size: int, compressed: int, offset: int = 0, disk: int = 0
) -> tuple[int, int, int, tuple[int, int, int] | None]:
    pos, zip64, aes = 0, None, None
    while pos < len(raw):
        if pos + 4 > len(raw):
            raise _invalid()
        tag, length = struct.unpack_from("<HH", raw, pos)
        pos += 4
        if pos + length > len(raw):
            raise _invalid()
        value = raw[pos : pos + length]
        pos += length
        if tag == 1:
            if zip64 is not None:
                raise _invalid()
            zip64 = value
        elif tag == 0x9901:
            if aes is not None or length != 7:
                raise _invalid()
            version, vendor, strength, codec = struct.unpack("<H2sBH", value)
            if (
                version not in (1, 2)
                or vendor != b"AE"
                or strength not in (1, 2, 3)
                or codec not in (0, 8)
            ):
                raise _invalid()
            aes = (version, strength, codec)
    if (method == 99) != (aes is not None):
        raise _invalid()
    values = [size, compressed, offset, disk]
    cursor = 0
    for i, declared_value in enumerate(values):
        if declared_value == (0xFFFF if i == 3 else 0xFFFFFFFF):
            width = 4 if i == 3 else 8
            if zip64 is None or cursor + width > len(zip64):
                raise _invalid()
            values[i] = int.from_bytes(zip64[cursor : cursor + width], "little")
            cursor += width
    if values[3] != 0:
        raise _invalid()
    return values[0], values[1], values[2], aes


def _descriptor_end(
    data: bytes, start: int, stop: int, crc: int, compressed: int, size: int
) -> int:
    if data[start : start + 4] == b"PK\x07\x08":
        start += 4
    for fmt in ("<III", "<IQQ"):
        length = struct.calcsize(fmt)
        if start + length <= stop and struct.unpack_from(fmt, data, start) == (
            crc,
            compressed,
            size,
        ):
            return start + length
    raise _invalid()


def admit_zip(data: bytes, *, budget: ZipBudget) -> AdmittedZip:
    """Validate bounded inventory, codec declarations and physical ranges only."""
    return _admit_zip(data, budget=budget, preserve_protected=False)


def _admit_zip(data: bytes, *, budget: ZipBudget, preserve_protected: bool) -> AdmittedZip:
    directory, end, count = _directory(data)
    budget.directory_bytes += end - directory
    if (
        budget.directory_bytes > _DIRECTORY_BYTES
        or budget.directory_records + count > _DIRECTORY_FILES
    ):
        raise ParserFailure(ParserCode.input_limit_exceeded)
    pos, storable, declared = directory, 0, 0
    members: list[_Member] = []
    ranges: list[tuple[int, int]] = []
    names: set[str] = set()
    offsets: set[int] = set()
    while pos < end:
        budget.directory_records += 1
        if budget.directory_records > _DIRECTORY_FILES:
            raise ParserFailure(ParserCode.input_limit_exceeded)
        if pos + 46 > end or data[pos : pos + 4] != b"PK\x01\x02":
            raise _invalid()
        fields = struct.unpack_from("<6H3I5H2I", data, pos + 4)
        (
            _,
            _,
            flags,
            method,
            raw_time,
            _,
            crc,
            compressed,
            size,
            name_length,
            extra_length,
            comment_length,
            disk,
            _,
            _,
            offset,
        ) = fields
        next_pos = pos + 46 + name_length + extra_length + comment_length
        if next_pos > end or not name_length or method not in (0, 8, 99) or flags & ~0x080F:
            raise _invalid()
        raw_name = data[pos + 46 : pos + 46 + name_length]
        extra = data[pos + 46 + name_length : pos + 46 + name_length + extra_length]
        size, compressed, offset, aes = _extras(
            extra, method=method, size=size, compressed=compressed, offset=offset, disk=disk
        )
        if (method == 99 and not flags & 1) or (aes and aes[0] == 2 and crc != 0):
            raise _invalid()
        if flags & 6 and (aes[2] if aes else method) != 8:
            raise _invalid()
        try:
            name = raw_name.decode("utf-8" if flags & 0x800 else "cp437")
        except UnicodeDecodeError as exc:
            raise _invalid() from exc
        name = name.replace("\\", "/")
        if "\0" in name or name in names or offset in offsets:
            raise _invalid()
        names.add(name)
        offsets.add(offset)
        if offset + 30 > directory or data[offset : offset + 4] != b"PK\x03\x04":
            raise _invalid()
        (
            _,
            local_flags,
            local_method,
            local_time,
            _,
            local_crc,
            local_compressed,
            local_size,
            local_name_length,
            local_extra_length,
        ) = struct.unpack_from("<5H3I2H", data, offset + 4)
        data_start = offset + 30 + local_name_length + local_extra_length
        if (
            data_start > directory
            or flags != local_flags
            or method != local_method
            or raw_time != local_time
            or raw_name != data[offset + 30 : offset + 30 + local_name_length]
        ):
            raise _invalid()
        local_extra = data[offset + 30 + local_name_length : data_start]
        local_size, local_compressed, _, local_aes = _extras(
            local_extra, method=local_method, size=local_size, compressed=local_compressed
        )
        if aes != local_aes:
            raise _invalid()
        if flags & 8:
            if (
                local_crc not in (0, crc)
                or local_compressed not in (0, compressed)
                or local_size not in (0, size)
            ):
                raise _invalid()
        elif (local_crc, local_compressed, local_size) != (crc, compressed, size):
            raise _invalid()
        data_end = data_start + compressed
        if data_end > directory:
            raise _invalid()
        range_end = (
            _descriptor_end(data, data_end, directory, crc, compressed, size)
            if flags & 8
            else data_end
        )
        ranges.append((offset, range_end))
        base = name.rsplit("/", 1)[-1]
        keep = bool(base) and not base.startswith("._") and not name.startswith("__MACOSX/")
        if keep:
            storable += 1
            declared += size
        members.append(
            _Member(
                name,
                flags,
                method,
                crc,
                compressed,
                size,
                data_start,
                data_end,
                raw_time,
                aes,
                keep,
            )
        )
        pos = next_pos
    if len(members) != count:
        raise _invalid()
    ranges.sort()
    if any(right[0] < left[1] for left, right in zip(ranges, ranges[1:], strict=False)):
        raise _invalid()
    admitted = AdmittedZip(data, tuple(members))
    if not (preserve_protected and admitted.needs_password) and (
        storable + budget.used_files > budget.max_files
        or any(m.size > budget.max_file_bytes for m in members if m.keep)
        or declared + budget.used_bytes > budget.max_total_bytes
    ):
        raise ParserFailure(ParserCode.input_limit_exceeded)
    return admitted


def _crypto(data: bytes, member: _Member, password: str | None) -> tuple[int, int, Any]:
    if not member.flags & 1:
        return member.data_start, member.data_end, None
    if not password:
        raise ParserFailure(ParserCode.password_required)
    info = SimpleNamespace(
        filename=member.name,
        CRC=member.crc,
        use_datadescripter=bool(member.flags & 8),
        _raw_time=member.raw_time,
    )
    if member.aes:
        from pyzipper.zipfile_aes import AESZipDecrypter  # type: ignore[import-untyped]

        info.wz_aes_strength = member.aes[1]
        length = AESZipDecrypter.encryption_header_length(info)
        end = member.data_end - AESZipDecrypter.hmac_size
        primitive = AESZipDecrypter
    else:
        from pyzipper.zipfile import CRCZipDecrypter  # type: ignore[import-untyped]

        length, end, primitive = 12, member.data_end, CRCZipDecrypter
    start = member.data_start + length
    if start > end:
        raise _invalid()
    try:
        # These constructors perform the identified password/key-verification check.
        crypto = primitive(info, password.encode(), data[member.data_start : start])
    except RuntimeError as exc:
        if str(exc).startswith("Bad password for file "):
            raise ParserFailure(ParserCode.zip_password_invalid) from exc
        raise _invalid() from exc
    return start, end, crypto


def _decode_chunks(
    data: bytes, member: _Member, *, budget: ZipBudget, password: str | None
) -> Iterator[bytes]:
    from pyzipper.zipfile import BadZipFile

    start, end, crypto = _crypto(data, member, password)
    codec = member.aes[2] if member.aes else member.method
    decoder = zlib.decompressobj(-15) if codec == 8 else None
    output_size = 0
    crc = 0

    try:
        while start < end:
            length = (
                min(_CHUNK, end - start, budget.remaining + 1)
                if decoder is None
                else min(_CHUNK, end - start)
            )
            chunk = data[start : start + length]
            start += length
            if crypto:
                chunk = crypto.decrypt(chunk)
            if decoder is None:
                budget.consume(chunk)
                crc = zlib.crc32(chunk, crc)
                output_size += len(chunk)
                yield chunk
                continue
            while chunk:
                previous = len(chunk)
                plain = decoder.decompress(chunk, min(_CHUNK, budget.remaining + 1))
                budget.consume(plain)
                crc = zlib.crc32(plain, crc)
                output_size += len(plain)
                yield plain
                chunk = decoder.unconsumed_tail
                if (
                    decoder.unused_data
                    or len(chunk) > _CHUNK
                    or (len(chunk) == previous and not plain)
                ):
                    raise _invalid()
        if decoder is not None:
            while True:
                plain = decoder.decompress(b"", min(_CHUNK, budget.remaining + 1))
                budget.consume(plain)
                crc = zlib.crc32(plain, crc)
                output_size += len(plain)
                yield plain
                if not plain:
                    break
            if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                raise _invalid()
        if crypto and member.aes:
            crypto.check_hmac(data[end : member.data_end])
    except (zlib.error, BadZipFile) as exc:
        raise _invalid() from exc
    if output_size != member.size or (
        not (member.aes and member.aes[0] == 2) and crc != member.crc
    ):
        raise _invalid()


def _decode(data: bytes, member: _Member, *, budget: ZipBudget, password: str | None) -> bytes:
    return b"".join(_decode_chunks(data, member, budget=budget, password=password))


def iter_zip_files(
    admitted: AdmittedZip, *, budget: ZipBudget, password: str | None
) -> Iterator[PreparedFile]:
    from zipfile import BadZipFile

    yielded = False
    for member in admitted.members:
        if not member.keep:
            continue
        budget.start_file()
        try:
            content = _decode(admitted.data, member, budget=budget, password=password)
        except ParserFailure:
            budget.member_failed()
            raise
        except (zlib.error, EOFError, OSError, ValueError, RuntimeError, BadZipFile) as exc:
            budget.member_failed()
            raise _invalid() from exc
        name = member.name.rsplit("/", 1)[-1]
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if name.lower().endswith((".html", ".htm", ".svg", ".xhtml", ".xml")) or ctype in (
            "text/html",
            "image/svg+xml",
            "application/xhtml+xml",
            "text/xml",
            "application/xml",
        ):
            ctype = "application/octet-stream"
        yielded = True
        yield PreparedFile(0, name, ctype, content)
    if not yielded:
        raise _invalid()


def _is_zip(name_hint: str, content_type: str) -> bool:
    return name_hint.lower().endswith(".zip") or content_type in (
        "application/zip",
        "application/x-zip-compressed",
        "multipart/x-zip",
    )


def probe_protection(data: bytes, content_type: str, name_hint: str) -> ProtectionResult:
    from app.services.decrypt import detect_protected_kind

    if _is_zip(name_hint, content_type):
        try:
            admitted = _admit_zip(
                data,
                budget=ZipBudget(200, 100 * 1024**2, 25 * 1024**2),
                preserve_protected=True,
            )
        except ParserFailure as exc:
            if exc.code not in (ParserCode.invalid_archive, ParserCode.input_limit_exceeded):
                raise
            # Detection admits no output. Keep opaque preview compatibility for a
            # malformed/over-budget directory; preparation independently refuses it.
            return ProtectionResult("zip", False)
        return ProtectionResult("zip", admitted.needs_password)
    kind = detect_protected_kind(data)
    return ProtectionResult(kind, kind is not None)


def prepare_upload(
    parts: tuple[UploadPart, ...], *, budget: ZipBudget, preserve_protected: bool = False
) -> PreparationResult:
    from app.services.decrypt import WrongPassword, decrypt_file, detect_protected_kind

    files: list[PreparedFile] = []
    for index, part in enumerate(parts):
        if _is_zip(part.name_hint, part.content_type):
            admitted = _admit_zip(
                part.data,
                budget=budget,
                preserve_protected=preserve_protected and not part.password,
            )
            if not (preserve_protected and admitted.needs_password and not part.password):
                files.extend(
                    replace(f, part_index=index)
                    for f in iter_zip_files(admitted, budget=budget, password=part.password)
                )
                continue
            data = part.data
        else:
            data = part.data
        budget.start_file()
        kind = None if _is_zip(part.name_hint, part.content_type) else detect_protected_kind(data)
        if kind:
            if not part.password:
                if not preserve_protected:
                    raise ParserFailure(ParserCode.password_required)
            else:
                try:
                    data = decrypt_file(
                        data, part.password, kind, max_output_bytes=budget.remaining
                    )
                except WrongPassword as exc:
                    raise ParserFailure(ParserCode.password_incorrect) from exc
        for pos in range(0, len(data), _CHUNK):
            budget.consume(data[pos : pos + _CHUNK])
        files.append(PreparedFile(index, None, part.content_type, data))
    return PreparationResult(tuple(files), budget.used_files, budget.used_bytes)


@dataclass
class HealthDecodeBudget(ZipBudget):
    """Fixed selected-member profile; document output limits remain unchanged."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.max_file_bytes = self.max_total_bytes


def admit_health_zip(data: bytes, *, budget: HealthDecodeBudget) -> AdmittedZip:
    return admit_zip(data, budget=budget)


def health_member_names(admitted: AdmittedZip) -> tuple[str, ...]:
    return tuple(member.name for member in admitted.members if member.keep)


def iter_admitted_member_chunks(
    admitted: AdmittedZip, member_name: str, *, budget: HealthDecodeBudget
) -> Iterator[bytes]:
    member = next((m for m in admitted.members if m.keep and m.name == member_name), None)
    if member is None:
        raise _invalid()
    budget.start_file()
    yield from _decode_chunks(admitted.data, member, budget=budget, password=None)
