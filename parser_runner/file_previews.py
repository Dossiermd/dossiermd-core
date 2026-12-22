"""Pure, bounded binary preview protocol shared by the broker client and decoder child."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from parser_runner.contract import (
    FRAME_MAX,
    META_MAX,
    MIB,
    STRIP_MAX_INPUT_BYTES,
    STRIP_MAX_OUTPUT_BYTES,
    STRIP_MAX_PAGES,
    STRIP_MAX_PIXELS,
    STRIP_WALL_SECONDS,
    FrameReader,
    JobHeader,
    JobLimits,
    Operation,
    decode_metadata,
    fields,
    frame,
    integer,
    invalid,
    metadata,
    result_failure,
)
from parser_runner.heif import heif_clean

MAX_IMAGE_BYTES = 5 * MIB
MAX_PREVIEW_BYTES = 4 * MIB
MAX_PIXELS = 25_000_000
REASONS = frozenset(
    {
        "preview rendering is unavailable",
        "unreadable DICOM",
        "unsupported transfer syntax",
        "unsupported photometric interpretation",
        "invalid image dimensions",
        "invalid samples per pixel",
        "image larger than 25 megapixels",
        "file larger than 25 MB",
        "preview output limit reached",
        "image cannot be sanitized",
    }
)


@dataclass(frozen=True)
class SanitizedImage:
    jpeg: bytes
    width: int
    height: int

    @property
    def content_type(self) -> str:
        return "image/jpeg"


@dataclass(frozen=True)
class StrippedImage:
    """The same image, same format and pixel size, with every metadata container removed."""

    data: bytes
    format: str
    width: int
    height: int


@dataclass(frozen=True)
class PreviewResult:
    png: bytes | None = None
    width: int | None = None
    height: int | None = None
    skipped: str | None = None


Preview = SanitizedImage | StrippedImage | PreviewResult


# --- Image formats and metadata-free structure (pure byte walks, no decoding) ----------------

_HEIF_BRANDS = frozenset(
    {
        b"heic",
        b"heix",
        b"hevc",
        b"hevx",
        b"heim",
        b"heis",
        b"hevm",
        b"hevs",
        b"mif1",
        b"mif2",
        b"msf1",
        b"avif",
        b"avis",
    }
)
_BMP_HEADERS = frozenset({12, 40, 52, 56, 64, 108, 124})


def image_format(head: bytes) -> str | None:
    """The image container these bytes start with, or None for anything that is not an image.

    Formats outside ``STRIP_FORMATS`` (JPEG 2000, JPEG XL) are still named, so a caller can
    refuse them rather than serve their metadata. "heif" is the whole container family: HEIC is
    cleaned, AVIF is refused by the cleaner. A DICOM file whose 128-byte preamble
    happens to hold a TIFF header is DICOM, not an image here.
    """
    if len(head) >= 132 and head[128:132] == b"DICM":
        return None
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        return "tiff"
    if (
        head[:2] == b"BM"
        and len(head) >= 18
        and int.from_bytes(head[14:18], "little") in _BMP_HEADERS
    ):
        return "bmp"
    if head.startswith((b"\x00\x00\x00\x0cjP  \r\n\x87\n", b"\xff\x4f\xff\x51")):
        return "jpeg2000"
    if head.startswith((b"\xff\x0a", b"\x00\x00\x00\x0cJXL \r\n\x87\n")):
        return "jpegxl"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        box = int.from_bytes(head[:4], "big")
        brands = {head[8:12]} | {
            head[i : i + 4] for i in range(16, min(len(head), max(box, 16)) - 3, 4)
        }
        if brands & _HEIF_BRANDS:
            return "heif"
    return None


# Only image-structure segments: JFIF, the ICC profile and the Adobe colour transform. EXIF and
# XMP (APP1), IPTC/Photoshop (APP13), maker data in other APPn and comments (COM) are refused.
_JPEG_APP = {0xE0: b"JFIF\x00", 0xE2: b"ICC_PROFILE\x00", 0xEE: b"Adobe"}


def _jpeg_clean(data: bytes) -> bool:
    n = len(data)
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        return False
    i = 2
    while i < n:
        if data[i] != 0xFF:
            return False
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            return False
        marker = data[i]
        i += 1
        if marker == 0xD9:
            return i == n
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            continue
        if marker == 0xFE or i + 2 > n:
            return False
        length = int.from_bytes(data[i : i + 2], "big")
        if length < 2 or i + length > n:
            return False
        if 0xE0 <= marker <= 0xEF:
            prefix = _JPEG_APP.get(marker)
            if prefix is None or not data[i + 2 : i + length].startswith(prefix):
                return False
        i += length
        if marker == 0xDA:
            # Entropy-coded data: a 0xFF is stuffed (FF00) or a restart marker until the next
            # real marker, which the loop above then reads (progressive files have several).
            while True:
                j = data.find(b"\xff", i)
                if j < 0 or j + 1 >= n:
                    return False
                follower = data[j + 1]
                if follower == 0x00 or 0xD0 <= follower <= 0xD7:
                    i = j + 2
                    continue
                i = j
                break
    return False


# Critical chunks plus colour/transparency/density ancillaries. Text (tEXt/zTXt/iTXt, which
# carries XMP), eXIf, tIME and anything unknown, animation included, are refused.
_PNG_CHUNKS = frozenset(
    {
        b"IHDR",
        b"PLTE",
        b"IDAT",
        b"IEND",
        b"tRNS",
        b"iCCP",
        b"pHYs",
        b"gAMA",
        b"cHRM",
        b"sRGB",
        b"sBIT",
        b"bKGD",
    }
)


def _png_clean(data: bytes) -> bool:
    n, i = len(data), 8
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    while i + 12 <= n:
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8]
        i += 12 + length
        if kind not in _PNG_CHUNKS or i > n:
            return False
        if kind == b"IEND":
            return i == n
    return False


_WEBP_CHUNKS = frozenset({b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ICCP"})


def _webp_clean(data: bytes) -> bool:
    n = len(data)
    if n < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return False
    if int.from_bytes(data[4:8], "little") + 8 != n:
        return False
    i = 12
    while i < n:
        if i + 8 > n:
            return False
        kind, length = data[i : i + 4], int.from_bytes(data[i + 4 : i + 8], "little")
        if kind not in _WEBP_CHUNKS:
            return False
        # VP8X flags: EXIF 0x08, XMP 0x04 and animation 0x02 must all be clear.
        if kind == b"VP8X" and (length < 10 or i + 9 > n or data[i + 8] & 0x0E):
            return False
        i += 8 + length + (length & 1)
    return i == n


def _gif_sub_blocks(data: bytes, i: int) -> int:
    while i < len(data):
        size = data[i]
        i += 1 + size
        if size == 0:
            return i
    return -1


def _gif_clean(data: bytes) -> bool:
    n = len(data)
    if n < 14 or not data.startswith((b"GIF87a", b"GIF89a")):
        return False
    flags, i, images = data[10], 13, 0
    if flags & 0x80:
        i += 3 * (2 << (flags & 7))
    while 0 <= i < n:
        block = data[i]
        if block == 0x3B:
            return i + 1 == n and images == 1
        if block == 0x21:
            # Graphic control (transparency) only: comment, application (XMP, NETSCAPE loop)
            # and plain-text extensions are refused.
            if i + 1 >= n or data[i + 1] != 0xF9:
                return False
            i = _gif_sub_blocks(data, i + 2)
        elif block == 0x2C:
            if i + 11 > n:
                return False
            local = data[i + 9]
            i += 10
            if local & 0x80:
                i += 3 * (2 << (local & 7))
            i = _gif_sub_blocks(data, i + 1)
            images += 1
        else:
            return False
    return False


# Baseline image-structure tags only: no EXIF/GPS IFD pointers, XMP, IPTC, Photoshop, make,
# model, software, date, artist, host or description tags.
_TIFF_TAGS = frozenset(
    {254, 255, 256, 257, 258, 259, 262, 263, 266, 273, 277, 278, 279, 280, 281, 282, 283, 284}
    | {290, 291, 292, 293, 296, 297, 317, 318, 319, 320, 321, 322, 323, 324, 325}
    | {338, 339, 340, 341, 529, 530, 531, 532, 34675}
)


def _tiff_clean(data: bytes) -> bool:
    n = len(data)
    order: Literal["little", "big"]
    if data[:4] == b"II*\x00":
        order = "little"
    elif data[:4] == b"MM\x00*":
        order = "big"
    else:
        return False
    offset, pages, seen = int.from_bytes(data[4:8], order), 0, set()
    while offset:
        if offset in seen or pages >= STRIP_MAX_PAGES or offset + 2 > n:
            return False
        seen.add(offset)
        count = int.from_bytes(data[offset : offset + 2], order)
        end = offset + 2 + 12 * count
        if count == 0 or end + 4 > n:
            return False
        if any(
            int.from_bytes(data[entry : entry + 2], order) not in _TIFF_TAGS
            for entry in range(offset + 2, end, 12)
        ):
            return False
        offset = int.from_bytes(data[end : end + 4], order)
        pages += 1
    return pages >= 1


def _bmp_clean(data: bytes) -> bool:
    return image_format(data[:18]) == "bmp"


_CLEAN = {
    "jpeg": _jpeg_clean,
    "png": _png_clean,
    "webp": _webp_clean,
    "gif": _gif_clean,
    "bmp": _bmp_clean,
    "tiff": _tiff_clean,
    "heif": heif_clean,
}


def metadata_free(data: bytes, image_format: str) -> bool:
    """True only when ``data`` is a structurally complete ``image_format`` file holding no
    metadata container. A pure byte walk, safe in the parent: it decodes no pixels."""
    check = _CLEAN.get(image_format)
    return check is not None and check(data)


def preview_header(
    family_id: UUID, operation: str, *, count: int = 1, max_px: int = 1024, timeout: float = 30.0
) -> JobHeader:
    operation_value = Operation(operation)
    image = operation_value == Operation.image_sanitize
    return JobHeader(
        family_id=family_id,
        operation=operation_value,
        part_count=count,
        algorithm_options={"max_px": max_px},
        limits=JobLimits(
            max_files=1 if image else 32,
            input_file_bytes=MAX_IMAGE_BYTES if image else 25 * MIB,
            input_total_bytes=MAX_IMAGE_BYTES if image else 64 * MIB,
            output_file_bytes=MAX_PREVIEW_BYTES,
            output_total_bytes=16 * MIB,
            wall_seconds=timeout,
        ),
    )


def strip_header(
    family_id: UUID, image_format: str, *, timeout: float = STRIP_WALL_SECONDS
) -> JobHeader:
    return JobHeader(
        family_id=family_id,
        operation=Operation.image_strip,
        part_count=1,
        algorithm_options={"format": image_format},
        limits=JobLimits(
            max_files=1,
            input_file_bytes=STRIP_MAX_INPUT_BYTES,
            input_total_bytes=STRIP_MAX_INPUT_BYTES,
            output_file_bytes=STRIP_MAX_OUTPUT_BYTES,
            output_total_bytes=STRIP_MAX_OUTPUT_BYTES,
            wall_seconds=timeout,
        ),
    )


def _payload(value: Preview) -> bytes:
    if isinstance(value, SanitizedImage):
        return value.jpeg
    if isinstance(value, StrippedImage):
        return value.data
    return value.png or b""


def _output_ceiling(header: JobHeader) -> int:
    return (
        STRIP_MAX_OUTPUT_BYTES if header.operation == Operation.image_strip else MAX_PREVIEW_BYTES
    )


def _meta(value: Preview) -> tuple[dict[str, Any], bytes]:
    data = _payload(value)
    skipped = value.skipped if isinstance(value, PreviewResult) else None
    return {
        "type": "preview",
        "version": 1,
        "size": len(data),
        "width": value.width,
        "height": value.height,
        "skipped": skipped,
    }, data


def _validate(value: object, header: JobHeader) -> dict[str, Any]:
    keys = {"type", "version", "size", "width", "height", "skipped"}
    m = fields(value, keys, keys)
    if m["type"] != "preview" or type(m["version"]) is not int or m["version"] != 1:
        raise invalid()
    if not integer(m["size"], 0, min(_output_ceiling(header), header.limits.output_file_bytes)):
        raise invalid()
    if m["skipped"] is not None:
        if (
            type(m["skipped"]) is not str
            or m["skipped"] not in REASONS
            or m["size"] != 0
            or m["width"] is not None
            or m["height"] is not None
        ):
            raise invalid()
    elif header.operation == Operation.image_strip:
        if (
            not m["size"]
            or not integer(m["width"], 1, STRIP_MAX_PIXELS)
            or not integer(m["height"], 1, STRIP_MAX_PIXELS)
            or m["width"] * m["height"] > STRIP_MAX_PIXELS
        ):
            raise invalid()
    elif not m["size"] or any(
        not integer(m[key], 1, (header.algorithm_options or {}).get("max_px", 1024))
        for key in ("width", "height")
    ):
        raise invalid()
    return m


def _signature(data: bytes, header: JobHeader) -> bool:
    if header.operation == Operation.image_strip:
        # A hostile child cannot hand back the original: the output must be the requested
        # format with no metadata container anywhere in its structure.
        return metadata_free(data, (header.algorithm_options or {}).get("format", ""))
    return data.startswith(
        b"\xff\xd8\xff" if header.operation == Operation.image_sanitize else b"\x89PNG\r\n\x1a\n"
    )


def encode_previews(results: Iterable[Preview], header: JobHeader) -> Iterator[bytes]:
    iterator = iter(results)
    terminal = frame(metadata({"type": "success"}))
    skip, _ = _meta(PreviewResult(skipped="preview output limit reached"))
    skip_frame = frame(metadata(skip))
    used = 0
    payload_bytes = 0
    exhausted = False
    for index in range(header.part_count):
        if exhausted:
            m, data = skip, b""
        else:
            result = next(iterator)
            m, data = _meta(result)
            wire_size = (
                len(frame(metadata(m))) + len(data) + 4 * ((len(data) + FRAME_MAX - 1) // FRAME_MAX)
            )
            reserve = len(terminal) + (header.part_count - index - 1) * len(skip_frame)
            if (
                len(data) > _output_ceiling(header)
                or payload_bytes + len(data) > header.limits.output_total_bytes
                or used + wire_size + reserve > header.limits.result_bytes
            ):
                exhausted = True
                m, data = skip, b""
        _validate(m, header)
        payload_bytes += len(data)
        if data and not _signature(data, header):
            raise invalid()
        chunks = [frame(metadata(m))]
        chunks.extend(
            frame(data[start : start + FRAME_MAX]) for start in range(0, len(data), FRAME_MAX)
        )
        for chunk in chunks:
            used += len(chunk)
            if used + len(terminal) > header.limits.result_bytes:
                raise invalid()
            yield chunk
    yield terminal


async def read_previews(reader: FrameReader, header: JobHeader) -> tuple[Preview, ...]:
    reader.total_max = min(reader.total_max, header.limits.result_bytes)
    results: list[Preview] = []
    payload_bytes = 0
    for _ in range(header.part_count):
        value = decode_metadata(await reader.read_frame(maximum=META_MAX))
        result_failure(value)
        m = _validate(value, header)
        payload_bytes += m["size"]
        if payload_bytes > header.limits.output_total_bytes:
            raise invalid()
        data = bytearray()
        while len(data) < m["size"]:
            chunk = await reader.read_frame(maximum=min(FRAME_MAX, m["size"] - len(data)))
            if not chunk:
                raise invalid()
            data.extend(chunk)
        raw = bytes(data)
        if raw and not _signature(raw, header):
            raise invalid()
        if header.operation == Operation.image_sanitize and raw:
            results.append(SanitizedImage(raw, m["width"], m["height"]))
        elif header.operation == Operation.image_strip and raw:
            image_format = (header.algorithm_options or {})["format"]
            results.append(StrippedImage(raw, image_format, m["width"], m["height"]))
        else:
            results.append(PreviewResult(raw or None, m["width"], m["height"], m["skipped"]))
    if decode_metadata(await reader.read_frame(maximum=META_MAX)) != {"type": "success"}:
        raise invalid()
    await reader.finish()
    return tuple(results)
