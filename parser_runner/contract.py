"""Version-one extraction protocol. No application settings, keys or persistence."""

from __future__ import annotations

import io
import json
import math
import struct
from collections.abc import AsyncIterator, Buffer, Callable, Iterator
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    from parser_runner.algorithms import AlgorithmResult, HealthResult
    from parser_runner.file_previews import PreviewResult, SanitizedImage, StrippedImage

MIB = 1024**2
META_MAX = 64 * 1024
#: Full-resolution metadata strip for images leaving through a share link or the public API
#:. Here, not in file_previews, because the broker validates image_strip job
#: headers and its image ships only this module (deploy/parser-runner/Dockerfile).
STRIP_FORMATS = frozenset({"jpeg", "png", "webp", "gif", "bmp", "tiff", "heif"})
STRIP_MAX_INPUT_BYTES = 20 * MIB
STRIP_MAX_OUTPUT_BYTES = 15 * MIB
#: Just over the largest "50-megapixel" sensors (8192 x 6144, 8272 x 6200). The ceiling is what
#: keeps a decompression bomb small: at this size a JPEG job peaks near 700 MiB of its 2 GiB.
STRIP_MAX_PIXELS = 52_000_000
STRIP_MAX_PAGES = 64
STRIP_WALL_SECONDS = 60
FRAME_MAX = MIB
RESULT_MAX = 16 * MIB
TEXT_MAX = 4 * MIB
PREPARATION_MAX = 113 * MIB


class Operation(StrEnum):
    document_extract = "document_extract"
    protection_probe = "protection_probe"
    upload_prepare = "upload_prepare"
    route_import = "route_import"
    health_import = "health_import"
    candidates = "candidates"
    voice_member = "voice_member"
    voice_parse = "voice_parse"
    image_sanitize = "image_sanitize"
    dicom_preview = "dicom_preview"
    image_strip = "image_strip"


class ParserCode(StrEnum):
    password_required = "password_required"  # noqa: S105 -- fixed protocol code
    password_incorrect = "password_incorrect"  # noqa: S105 -- fixed protocol code
    zip_password_invalid = "zip_password_invalid"  # noqa: S105 -- fixed protocol code
    invalid_archive = "invalid_archive"
    invalid_request = "invalid_request"
    input_limit_exceeded = "input_limit_exceeded"
    parser_busy = "parser_busy"
    parser_unavailable = "parser_unavailable"


_MESSAGES = {
    ParserCode.password_required: "password_required",
    ParserCode.password_incorrect: "password_incorrect",
    ParserCode.zip_password_invalid: "Incorrect password — please try again.",
    ParserCode.invalid_archive: (
        "We could not read this file safely. Try a supported format or a smaller file."
    ),
    ParserCode.invalid_request: (
        "We could not read this file safely. Try a supported format or a smaller file."
    ),
    ParserCode.input_limit_exceeded: (
        "We could not read this file safely. Try a supported format or a smaller file."
    ),
    ParserCode.parser_busy: "Document processing is busy. Please try again.",
    ParserCode.parser_unavailable: "Document processing is unavailable. Please try again.",
}


class ParserFailure(Exception):
    def __init__(self, code: ParserCode):
        self.code = ParserCode(code)
        super().__init__(self.code.value)

    @property
    def detail(self) -> dict[str, str]:
        return {"code": self.code.value, "message": _MESSAGES[self.code]}


class ParserProtocolFailure(ParserFailure):
    """Malformed peer framing; clients report infrastructure failure, never user content."""


def invalid() -> ParserFailure:
    return ParserProtocolFailure(ParserCode.invalid_request)


def integer(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


@dataclass(frozen=True)
class ExtractionCoverage:
    method: str = "unknown"
    pages_total: int | None = None
    pages_read: int | None = None
    text_truncated: bool = False
    completeness: str = "unknown"

    def __post_init__(self) -> None:
        if (
            self.method not in ("unknown", "text", "pdf_text", "ocr", "vision_ocr")
            or self.completeness not in ("unknown", "partial", "complete")
            or type(self.text_truncated) is not bool
            or any(
                v is not None and not integer(v, 0, 1000000)
                for v in (self.pages_read, self.pages_total)
            )
            or (
                self.pages_read is not None
                and self.pages_total is not None
                and self.pages_read > self.pages_total
            )
        ):
            raise invalid()


@dataclass(frozen=True)
class ParsedDocument:
    text: str
    pages: tuple[bytes, ...] = ()
    coverage: ExtractionCoverage = field(default_factory=ExtractionCoverage)


@dataclass(frozen=True)
class JobLimits:
    max_files: int = 1
    input_file_bytes: int = 25 * MIB
    input_total_bytes: int = 25 * MIB
    output_file_bytes: int = 25 * MIB
    output_total_bytes: int = 100 * MIB
    result_bytes: int = RESULT_MAX
    text_bytes: int = TEXT_MAX
    wall_seconds: float = 120.0

    def __post_init__(self) -> None:
        caps = {
            "max_files": 200,
            "input_file_bytes": 25 * MIB,
            "input_total_bytes": 100 * MIB,
            "output_file_bytes": 25 * MIB,
            "output_total_bytes": 100 * MIB,
            "result_bytes": RESULT_MAX,
            "text_bytes": TEXT_MAX,
        }
        if any(not integer(getattr(self, k), 1, cap) for k, cap in caps.items()):
            raise invalid()
        if (
            type(self.wall_seconds) not in (int, float)
            or not math.isfinite(self.wall_seconds)
            or not 0 < self.wall_seconds <= 120
        ):
            raise invalid()


@dataclass(frozen=True)
class JobHeader:
    family_id: UUID
    version: int = 1
    operation: Operation = Operation.document_extract
    part_count: int = 1
    limits: JobLimits = field(default_factory=JobLimits)
    want_pages: bool = False
    max_pages: int = 8
    preserve_protected: bool = False
    algorithm_options: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.operation == Operation.health_import:
            options = self.algorithm_options
            if options is not None and (
                type(options) is not dict
                or set(options) - {"format"}
                or (
                    options.get("format") is not None
                    and (
                        type(options["format"]) is not str
                        or options["format"]
                        not in (
                            "csv",
                            "apple_health",
                            "google_fit",
                            "libreview",
                            "dexcom",
                            "fitbit",
                            "garmin",
                        )
                    )
                )
            ):
                raise invalid()
        elif self.operation == Operation.candidates:
            options = self.algorithm_options
            if options is not None and (
                type(options) is not dict
                or set(options) - {"day_first", "mode"}
                or type(options.get("day_first", True)) is not bool
                or options.get("mode", "extract") not in ("extract", "second_read", "review")
            ):
                raise invalid()
            if self.part_count == 2 and (options or {}).get("mode", "extract") == "extract":
                raise invalid()
            if (options or {}).get("mode") == "second_read" and self.part_count != 2:
                raise invalid()
        elif self.operation in (Operation.image_sanitize, Operation.dicom_preview):
            options = self.algorithm_options
            image = self.operation == Operation.image_sanitize
            if (
                type(options) is not dict
                or set(options) != {"max_px"}
                or not integer(options["max_px"], 1, 1024)
                or self.limits.max_files > (1 if image else 32)
                or self.limits.input_file_bytes > (5 if image else 25) * MIB
                or self.limits.input_total_bytes > (5 if image else 64) * MIB
                or self.limits.output_file_bytes > 4 * MIB
                or self.limits.output_total_bytes > 16 * MIB
                or self.limits.wall_seconds > (30 if image else 120)
            ):
                raise invalid()
        elif self.operation == Operation.image_strip:
            options = self.algorithm_options
            if (
                type(options) is not dict
                or set(options) != {"format"}
                or type(options["format"]) is not str
                or options["format"] not in STRIP_FORMATS
                or self.limits.max_files != 1
                or self.limits.input_file_bytes > STRIP_MAX_INPUT_BYTES
                or self.limits.input_total_bytes > STRIP_MAX_INPUT_BYTES
                or self.limits.output_file_bytes > STRIP_MAX_OUTPUT_BYTES
                or self.limits.output_total_bytes > STRIP_MAX_OUTPUT_BYTES
                or self.limits.wall_seconds > STRIP_WALL_SECONDS
            ):
                raise invalid()
        elif self.algorithm_options is not None:
            raise invalid()
        if (
            type(self.version) is not int
            or self.version != 1
            or not isinstance(self.family_id, UUID)
            or self.family_id.int == 0
            or not isinstance(self.operation, Operation)
            or type(self.part_count) is not int
            or not 1 <= self.part_count <= self.limits.max_files
            or (
                self.operation
                not in (Operation.upload_prepare, Operation.candidates, Operation.dicom_preview)
                and self.part_count != 1
            )
            or (self.operation == Operation.candidates and self.part_count > 2)
            or not isinstance(self.limits, JobLimits)
            or type(self.want_pages) is not bool
            or not integer(self.max_pages, 1, 8)
            or type(self.preserve_protected) is not bool
            or (self.operation != Operation.upload_prepare and self.preserve_protected)
            or (self.operation != Operation.document_extract and self.want_pages)
        ):
            raise invalid()


@dataclass(frozen=True)
class UploadPart:
    data: bytes
    content_type: str
    name_hint: str
    password: str | None = None


@dataclass(frozen=True)
class PreparedFile:
    part_index: int
    filename: str | None
    content_type: str
    data: bytes


@dataclass(frozen=True)
class PreparationResult:
    files: tuple[PreparedFile, ...]
    used_files: int
    used_bytes: int


@dataclass(frozen=True)
class ProtectionResult:
    kind: str | None
    needs_password: bool

    def __post_init__(self) -> None:
        if (
            self.kind not in (None, "pdf", "office", "zip")
            or type(self.needs_password) is not bool
            or (self.kind is None and self.needs_password)
        ):
            raise invalid()


def wire_limit(header: JobHeader) -> int:
    return (
        PREPARATION_MAX
        if header.operation == Operation.upload_prepare
        else header.limits.result_bytes
    )


def request_wire_limit(header: JobHeader) -> int:
    return (
        header.limits.input_total_bytes
        + 3 * META_MAX
        + 4 * (header.limits.input_total_bytes // FRAME_MAX + 2 * header.part_count)
    )


def metadata(value: object) -> bytes:
    result = json.dumps(
        value, ensure_ascii=True, allow_nan=False, separators=(",", ":"), default=str
    ).encode()
    if len(result) > META_MAX:
        raise ParserFailure(ParserCode.input_limit_exceeded)
    return result


def decode_metadata(raw: bytes, *, maximum: int = META_MAX) -> Any:
    if len(raw) > maximum:
        raise ParserFailure(ParserCode.input_limit_exceeded)
    depth, quoted, escaped = 0, False, False
    for b in raw:
        if quoted:
            if escaped:
                escaped = False
            elif b == 92:
                escaped = True
            elif b == 34:
                quoted = False
        elif b == 34:
            quoted = True
        elif b in (91, 123):
            depth += 1
            if depth > 8:
                raise invalid()
        elif b in (93, 125):
            depth -= 1

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in items:
            if key in result:
                raise invalid()
            result[key] = value
        return result

    def constant(_: str) -> Any:
        raise invalid()

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, UnicodeError, RecursionError):
        raise invalid() from None


def fields(value: object, allowed: set[str], required: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - allowed or (required or set()) - set(value):
        raise invalid()
    return value


def decode_header(raw: bytes) -> JobHeader:
    value = fields(
        decode_metadata(raw),
        set(JobHeader.__dataclass_fields__),
        set(JobHeader.__dataclass_fields__) - {"algorithm_options"},
    )
    try:
        return JobHeader(
            **{
                **value,
                "family_id": UUID(value["family_id"]),
                "operation": Operation(value["operation"]),
                "limits": JobLimits(**value["limits"]),
            }
        )
    except (ValueError, TypeError, AttributeError):
        raise invalid() from None


def header_metadata(header: JobHeader) -> bytes:
    return metadata(asdict(header))


def frame(raw: bytes) -> bytes:
    return struct.pack(">I", len(raw)) + raw


class FrameReader:
    def __init__(self, source: AsyncIterator[bytes], *, total_max: int = 26 * MIB):
        self.source = source.__aiter__()
        self.pending = memoryview(b"")
        self.total, self.total_max, self.received = 0, total_max, 0

    async def _read(self, size: int) -> bytes:
        result = bytearray()
        while len(result) < size:
            if not self.pending:
                try:
                    chunk = await anext(self.source)
                except StopAsyncIteration:
                    raise invalid() from None
                if self.received + len(chunk) > self.total_max:
                    raise ParserProtocolFailure(ParserCode.input_limit_exceeded)
                self.received += len(chunk)
                self.pending = memoryview(chunk)
                if not chunk:
                    continue
            n = min(size - len(result), len(self.pending))
            result.extend(self.pending[:n])
            self.pending = self.pending[n:]
        return bytes(result)

    async def read_frame(self, *, maximum: int) -> bytes:
        length = struct.unpack(">I", await self._read(4))[0]
        if length > maximum or self.total + length + 4 > self.total_max:
            raise ParserProtocolFailure(ParserCode.input_limit_exceeded)
        self.total += length + 4
        return await self._read(length)

    async def finish(self) -> None:
        if self.pending:
            raise invalid()
        async for chunk in self.source:
            if chunk:
                raise invalid()


def part_metadata(part: UploadPart, header: JobHeader) -> bytes:
    if (
        type(part.data) is not bytes
        or not part.data
        or len(part.data) > min(header.limits.input_file_bytes, header.limits.input_total_bytes)
        or type(part.content_type) is not str
        or type(part.name_hint) is not str
        or (
            part.password is not None
            and (type(part.password) is not str or len(part.password.encode()) > 1024)
        )
    ):
        raise ParserFailure(ParserCode.input_limit_exceeded)
    return metadata(
        {
            "type": "part",
            "size": len(part.data),
            "content_type": part.content_type,
            "name_hint": part.name_hint,
            "password": part.password,
        }
    )


def encode_parts(header: JobHeader, parts: tuple[UploadPart, ...]) -> Iterator[bytes]:
    if len(parts) != header.part_count:
        raise invalid()
    metas, used_meta, used_bytes = [], 0, 0
    for part in parts:
        meta = part_metadata(part, header)
        used_meta += len(meta)
        used_bytes += len(part.data)
        if used_meta > META_MAX or used_bytes > header.limits.input_total_bytes:
            raise ParserFailure(ParserCode.input_limit_exceeded)
        metas.append(meta)
    for part, meta in zip(parts, metas, strict=True):
        yield frame(meta)
        for offset in range(0, len(part.data), FRAME_MAX):
            yield frame(part.data[offset : offset + FRAME_MAX])
    yield frame(metadata({"type": "end"}))


async def read_parts(reader: FrameReader, header: JobHeader) -> tuple[UploadPart, ...]:
    parts, used_bytes, used_meta = [], 0, 0
    for _ in range(header.part_count):
        raw_meta = await reader.read_frame(maximum=META_MAX - used_meta)
        used_meta += len(raw_meta)
        value = fields(
            decode_metadata(raw_meta),
            {"type", "size", "content_type", "name_hint", "password"},
            {"type", "size", "content_type", "name_hint", "password"},
        )
        if value["type"] != "part" or not integer(
            value["size"],
            1,
            min(header.limits.input_file_bytes, header.limits.input_total_bytes - used_bytes),
        ):
            raise invalid()
        if (
            type(value["content_type"]) is not str
            or type(value["name_hint"]) is not str
            or (
                value["password"] is not None
                and (type(value["password"]) is not str or len(value["password"].encode()) > 1024)
            )
        ):
            raise invalid()
        data = bytearray()
        while len(data) < value["size"]:
            raw = await reader.read_frame(maximum=min(FRAME_MAX, value["size"] - len(data)))
            if not raw:
                raise invalid()
            data.extend(raw)
        part = UploadPart(bytes(data), value["content_type"], value["name_hint"], value["password"])
        part_metadata(part, header)
        parts.append(part)
        used_bytes += len(data)
    if decode_metadata(await reader.read_frame(maximum=META_MAX)) != {"type": "end"}:
        raise invalid()
    await reader.finish()
    return tuple(parts)


def encode_result(result: ParsedDocument, *, maximum: int = RESULT_MAX) -> Iterator[bytes]:
    text = result.text.encode("utf-8")
    if len(text) > TEXT_MAX or len(result.pages) > 8:
        raise ParserFailure(ParserCode.input_limit_exceeded)
    blobs = (text, *result.pages)
    first = metadata(
        {
            "type": "document",
            "text_bytes": len(text),
            "pages": [len(p) for p in result.pages],
            "coverage": asdict(result.coverage),
        }
    )
    end = metadata({"type": "success"})
    size = (
        len(first)
        + len(end)
        + 8
        + sum(len(b) + 4 * ((len(b) + FRAME_MAX - 1) // FRAME_MAX) for b in blobs)
    )
    if size > maximum:
        raise ParserFailure(ParserCode.input_limit_exceeded)
    yield frame(first)
    for blob in blobs:
        for offset in range(0, len(blob), FRAME_MAX):
            yield frame(blob[offset : offset + FRAME_MAX])
    yield frame(end)


async def read_document_result(reader: FrameReader, header: JobHeader) -> ParsedDocument:
    value = decode_metadata(await reader.read_frame(maximum=META_MAX))
    if isinstance(value, dict) and value.get("type") == "failure":
        fields(value, {"type", "code"}, {"type", "code"})
        try:
            code = ParserCode(value["code"])
        except ValueError:
            raise invalid() from None
        raise ParserFailure(code)
    value = fields(
        value, {"type", "text_bytes", "pages", "coverage"}, {"type", "text_bytes", "pages"}
    )
    if value["type"] != "document" or not integer(value["text_bytes"], 0, header.limits.text_bytes):
        raise invalid()
    pages = value["pages"]
    if (
        not isinstance(pages, list)
        or len(pages) > (header.max_pages if header.want_pages else 0)
        or any(not integer(p, 1, header.limits.result_bytes) for p in pages)
    ):
        raise invalid()
    if sum(pages) + value["text_bytes"] > header.limits.result_bytes:
        raise ParserFailure(ParserCode.input_limit_exceeded)
    try:
        coverage = ExtractionCoverage(**value.get("coverage", {}))
    except TypeError:
        raise invalid() from None
    blobs = []
    for size in (value["text_bytes"], *pages):
        blob = bytearray()
        while len(blob) < size:
            raw = await reader.read_frame(maximum=min(FRAME_MAX, size - len(blob)))
            if not raw:
                raise invalid()
            blob.extend(raw)
        blobs.append(bytes(blob))
    if decode_metadata(await reader.read_frame(maximum=META_MAX)) != {"type": "success"}:
        raise invalid()
    await reader.finish()
    try:
        text = blobs[0].decode("utf-8")
    except UnicodeError:
        raise invalid() from None
    return ParsedDocument(text, tuple(blobs[1:]), coverage)


def encode_preparation(result: PreparationResult, header: JobHeader) -> Iterator[bytes]:
    used_bytes, used_files, wire_bytes = 0, 0, 0
    for file in result.files:
        used_files += 1
        used_bytes += len(file.data)
        if (
            used_files > header.limits.max_files
            or used_bytes > header.limits.output_total_bytes
            or len(file.data) > header.limits.output_file_bytes
        ):
            raise ParserFailure(ParserCode.input_limit_exceeded)
        meta = metadata(
            {
                "type": "file",
                "part_index": file.part_index,
                "filename": file.filename,
                "content_type": file.content_type,
                "size": len(file.data),
            }
        )
        chunk = frame(meta)
        wire_bytes += len(chunk)
        if wire_bytes > wire_limit(header):
            raise ParserFailure(ParserCode.input_limit_exceeded)
        yield chunk
        for offset in range(0, len(file.data), FRAME_MAX):
            chunk = frame(file.data[offset : offset + FRAME_MAX])
            wire_bytes += len(chunk)
            if wire_bytes > wire_limit(header):
                raise ParserFailure(ParserCode.input_limit_exceeded)
            yield chunk
    if (used_files, used_bytes) != (result.used_files, result.used_bytes):
        raise invalid()
    end = frame(metadata({"type": "success", "used_files": used_files, "used_bytes": used_bytes}))
    if wire_bytes + len(end) > wire_limit(header):
        raise ParserFailure(ParserCode.input_limit_exceeded)
    yield end


def encode_protection(result: ProtectionResult) -> Iterator[bytes]:
    yield frame(
        metadata(
            {"type": "protection", "kind": result.kind, "needs_password": result.needs_password}
        )
    )
    yield frame(metadata({"type": "success"}))


def result_failure(value: object) -> None:
    if isinstance(value, dict) and value.get("type") == "failure":
        fields(value, {"type", "code"}, {"type", "code"})
        try:
            code = ParserCode(value["code"])
        except (ValueError, TypeError):
            raise invalid() from None
        raise ParserFailure(code)


async def read_result(
    reader: FrameReader, header: JobHeader, *, staging_observer: Callable[[int], None] | None = None
) -> (
    ParsedDocument
    | ProtectionResult
    | PreparationResult
    | dict[str, Any]
    | HealthResult
    | AlgorithmResult
    | tuple[SanitizedImage | StrippedImage | PreviewResult, ...]
):
    if header.operation in (
        Operation.image_sanitize,
        Operation.dicom_preview,
        Operation.image_strip,
    ):
        from parser_runner.file_previews import read_previews

        return await read_previews(reader, header)
    if header.operation in (Operation.candidates, Operation.voice_member, Operation.voice_parse):
        from parser_runner.algorithms import read_algorithm_result

        return await read_algorithm_result(reader, header)
    if header.operation == Operation.document_extract:
        return await read_document_result(reader, header)
    if header.operation == Operation.health_import:
        from parser_runner.algorithms import read_health

        return await read_health(reader, header)
    if header.operation == Operation.route_import:
        from parser_runner.algorithms import read_route

        return await read_route(reader, header)
    files: list[PreparedFile] = []
    used_bytes = 0
    try:
        while True:
            value = decode_metadata(await reader.read_frame(maximum=META_MAX))
            result_failure(value)
            if header.operation == Operation.protection_probe:
                value = fields(
                    value, {"type", "kind", "needs_password"}, {"type", "kind", "needs_password"}
                )
                if value["type"] != "protection":
                    raise invalid()
                result = ProtectionResult(value["kind"], value["needs_password"])
                if decode_metadata(await reader.read_frame(maximum=META_MAX)) != {
                    "type": "success"
                }:
                    raise invalid()
                await reader.finish()
                return result
            if isinstance(value, dict) and value.get("type") == "success":
                fields(
                    value,
                    {"type", "used_files", "used_bytes"},
                    {"type", "used_files", "used_bytes"},
                )
                if (
                    not integer(value["used_files"], 0, header.limits.max_files)
                    or not integer(value["used_bytes"], 0, header.limits.output_total_bytes)
                    or (value["used_files"], value["used_bytes"]) != (len(files), used_bytes)
                ):
                    raise invalid()
                await reader.finish()
                return PreparationResult(tuple(files), len(files), used_bytes)
            value = fields(
                value,
                {"type", "part_index", "filename", "content_type", "size"},
                {"type", "part_index", "filename", "content_type", "size"},
            )
            if (
                value["type"] != "file"
                or len(files) >= header.limits.max_files
                or not integer(value["part_index"], 0, header.part_count - 1)
                or (value["filename"] is not None and type(value["filename"]) is not str)
                or type(value["content_type"]) is not str
                or not integer(
                    value["size"],
                    0,
                    min(
                        header.limits.output_file_bytes,
                        header.limits.output_total_bytes - used_bytes,
                    ),
                )
            ):
                raise invalid()
            # A unique, exact-size BytesIO backing buffer becomes immutable on getvalue;
            # CPython shares it with the returned bytes, avoiding bytearray growth/copies.
            with io.BytesIO(b"\0" * value["size"]) as data:
                if staging_observer:
                    staging_observer(used_bytes + value["size"])
                while data.tell() < value["size"]:
                    chunk = await reader.read_frame(
                        maximum=min(FRAME_MAX, value["size"] - data.tell())
                    )
                    if not chunk:
                        raise invalid()
                    data.write(chunk)
                files.append(
                    PreparedFile(
                        value["part_index"],
                        value["filename"],
                        value["content_type"],
                        data.getvalue(),
                    )
                )
            used_bytes += value["size"]
    finally:
        files.clear()
        if staging_observer:
            staging_observer(0)


class TextSink:
    mode = "w"
    """UTF-8 cap applied incrementally before retaining each parser write."""

    def __init__(self, maximum: int = TEXT_MAX):
        self.maximum = maximum
        self.retained_bytes = 0
        self.truncated = False
        self._pieces: list[str] = []

    def write(self, text: str) -> int:
        if self.truncated:
            return len(text)
        for offset in range(0, len(text), 4096):
            chunk = text[offset : offset + 4096]
            raw = chunk.encode("utf-8", errors="replace")
            remaining = self.maximum - self.retained_bytes
            if len(raw) > remaining:
                chunk = raw[:remaining].decode("utf-8", errors="ignore")
                self.truncated = True
            self._pieces.append(chunk)
            self.retained_bytes += len(chunk.encode("utf-8"))
            if self.truncated:
                break
        return len(text)

    def getvalue(self) -> str:
        return "".join(self._pieces)

    def flush(self) -> None:
        pass


class BinarySink(io.BytesIO):
    """PNG encoders cannot retain a write beyond their remaining result budget."""

    def __init__(self, maximum: int):
        super().__init__()
        self.maximum = maximum

    def write(self, data: Buffer) -> int:
        data = memoryview(data)
        if self.tell() + len(data) > self.maximum:
            raise ParserFailure(ParserCode.input_limit_exceeded)
        return super().write(data)


def failure_status(code: ParserCode) -> int:
    if code in (ParserCode.password_required, ParserCode.password_incorrect):
        return 422
    if code == ParserCode.input_limit_exceeded:
        return 413
    if code in (
        ParserCode.invalid_request,
        ParserCode.invalid_archive,
        ParserCode.zip_password_invalid,
    ):
        return 400
    return 503
