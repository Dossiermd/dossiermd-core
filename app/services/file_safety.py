"""Bounded, decoder-free identification; scan approval is a separate decision."""

import codecs
import re
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.services.output_encoding import content_disposition


@dataclass(frozen=True)
class FileSafety:
    content_type: str
    suffix: str
    preview_kind: Literal[
        "image", "pdf", "text", "docx", "rtf", "email", "cda", "dicom", "unsupported"
    ]
    disposition: Literal["inline", "attachment"]
    scan_eligible: bool = True


FILE_SECURITY_HEADERS = {
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "content-security-policy": "default-src 'none'; sandbox; frame-ancestors 'none'",
}
ZIP_SAFETY = FileSafety("application/zip", "zip", "unsupported", "attachment", False)
SIGNATURE_BYTES = 65_536
_BINARY = FileSafety("application/octet-stream", "bin", "unsupported", "attachment")
_TYPES = {
    "png": ("image/png", "png", "image"),
    "jpg": ("image/jpeg", "jpg", "image"),
    "jpeg": ("image/jpeg", "jpg", "image"),
    "webp": ("image/webp", "webp", "image"),
    "gif": ("image/gif", "gif", "image"),
    "bmp": ("image/bmp", "bmp", "image"),
    # Named, but never inline: only Safari can draw it.
    "heic": ("image/heic", "heic", "unsupported"),
    "heif": ("image/heic", "heic", "unsupported"),
    "pdf": ("application/pdf", "pdf", "pdf"),
    "txt": ("text/plain", "txt", "text"),
    "csv": ("text/csv", "txt", "text"),
    "md": ("text/markdown", "txt", "text"),
    "log": ("text/plain", "txt", "text"),
    "json": ("application/json", "txt", "text"),
    "ket": ("text/plain", "txt", "text"),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "docx",
        "docx",
    ),
    "rtf": ("application/rtf", "rtf", "rtf"),
    "eml": ("message/rfc822", "eml", "email"),
    "cda": ("application/x-cdax", "cdax", "cda"),
    "cdax": ("application/x-cdax", "cdax", "cda"),
    "dcm": ("application/dicom", "dcm", "dicom"),
    "dicom": ("application/dicom", "dcm", "dicom"),
}
_VR = frozenset(
    {
        b"AE",
        b"AS",
        b"AT",
        b"CS",
        b"DA",
        b"DS",
        b"DT",
        b"FD",
        b"FL",
        b"IS",
        b"LO",
        b"LT",
        b"OB",
        b"OD",
        b"OF",
        b"OL",
        b"OV",
        b"OW",
        b"PN",
        b"SH",
        b"SL",
        b"SQ",
        b"SS",
        b"ST",
        b"SV",
        b"TM",
        b"UC",
        b"UI",
        b"UL",
        b"UN",
        b"UR",
        b"US",
        b"UT",
        b"UV",
    }
)
_LONG_VR = frozenset({b"OB", b"OD", b"OF", b"OL", b"OV", b"OW", b"SQ", b"UC", b"UN", b"UR", b"UT"})


def _dicom(head: bytes) -> bool:
    head = head[:132]
    if head[128:132] == b"DICM":
        return True
    if len(head) < 8:
        return False
    for order in ("little", "big"):
        group = int.from_bytes(head[:2], order)
        element = int.from_bytes(head[2:4], order)
        if group not in (2, 8):
            continue
        vr = head[4:6]
        if vr in _VR:
            if vr in _LONG_VR:
                if len(head) < 12 or head[6:8] != b"\0\0":
                    continue
                start, length = 12, int.from_bytes(head[8:12], order)
            else:
                start, length = 8, int.from_bytes(head[6:8], order)
            if length <= len(head) - start:
                return True
        elif group == 8 and element in (0x0005, 0x0016, 0x0018):
            if int.from_bytes(head[4:8], order) <= len(head) - 8:
                return True
    return False


def _utf8(head: bytes) -> bool:
    if not head or b"\0" in head:
        return False
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=len(head) < SIGNATURE_BYTES)
    except UnicodeDecodeError:
        return False
    return True


def _email(head: bytes) -> bool:
    if b"\0" in head:
        return False
    normalized = head.replace(b"\r\n", b"\n")
    end = normalized.find(b"\n\n")
    if end < 0:
        return False
    seen = False
    for line in normalized[:end].split(b"\n"):
        if line.startswith((b" ", b"\t")):
            if not seen:
                return False
            continue
        field, sep, _ = line.partition(b":")
        if not sep or not field or any(c < 33 or c > 126 for c in field):
            return False
        seen = True
    return seen


def _cda(head: bytes) -> bool:
    prefix = head.removeprefix(b"\xef\xbb\xbf").lstrip(b" \t\r\n")
    if prefix.startswith(b"<?xml "):
        end = prefix.find(b"?>")
        if end < 0:
            return False
        prefix = prefix[end + 2 :].lstrip(b" \t\r\n")
    return (
        re.match(rb"<(?:[A-Za-z_][A-Za-z0-9_.-]*:)?ClinicalDocument(?=[ \t\r\n/>])", prefix)
        is not None
    )


def _heic(head: bytes) -> bool:
    """An ISO file whose ``ftyp`` box names an HEVC still-image brand (AVIF names none)."""
    if head[4:8] != b"ftyp":
        return False
    end = min(len(head), int.from_bytes(head[:4], "big"))
    # The major brand, then (past the 4-byte minor version) the compatible brands.
    return any(
        head[i : i + 4] in (b"heic", b"heix", b"heim", b"heis")
        for i in range(8, end - 3, 4)
        if i != 12
    )


def _signature(suffix: str, kind: str, head: bytes) -> bool:
    if kind == "text":
        return _utf8(head)
    if kind == "email":
        return _email(head)
    if kind == "cda":
        return _cda(head)
    if kind == "dicom":
        return _dicom(head)
    if suffix == "heic":
        return _heic(head)
    if suffix == "webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if suffix == "gif":
        return head.startswith((b"GIF87a", b"GIF89a"))
    return head.startswith(
        {
            "png": b"\x89PNG\r\n\x1a\n",
            "jpg": b"\xff\xd8\xff",
            "bmp": b"BM",
            "pdf": b"%PDF-",
            "docx": b"PK\x03\x04",
            "rtf": b"{\\rtf",
        }[suffix]
    )


def _metadata_type(filename: str | None, declared_type: str | None) -> tuple[str, str, str] | None:
    name = (filename or "").rstrip(". \t\r\n\v\f")
    if any(ord(c) < 32 or ord(c) == 127 or c in "/\\" for c in name):
        return None
    suffix = name.rpartition(".")[2].lower() if "." in name else ""
    spec = _TYPES.get(suffix)
    if spec is None:
        return None
    mime = (declared_type or "").split(";", 1)[0].strip(" \t").lower()
    expected, canonical, kind = spec
    compatible = {"", "application/octet-stream", expected}
    if kind == "text":
        compatible.add("text/plain")  # Canonical storage type for every approved text suffix.
    if canonical == "heic":
        compatible.add("image/heif")
    if kind == "rtf":
        compatible.add("text/rtf")
    if kind == "cda":
        compatible.add("application/hl7-v3+xml")
    return spec if mime.isascii() and mime in compatible else None


def metadata_content_type(filename: str | None, declared_type: str | None) -> str:
    """Metadata hint only. Byte writers must use classify_file instead."""
    spec = _metadata_type(filename, declared_type)
    return ("text/plain" if spec[2] == "text" else spec[0]) if spec else _BINARY.content_type


def classify_file(filename: str | None, declared_type: str | None, head: bytes) -> FileSafety:
    if len(head) > SIGNATURE_BYTES:
        raise ValueError("file_signature_limit")
    spec = _metadata_type(filename, declared_type)
    if spec is None:
        return _BINARY
    expected, canonical, kind = spec
    if not _signature(canonical, kind, head):
        return _BINARY
    return FileSafety(
        "text/plain" if kind == "text" else expected,
        canonical,
        kind,  # type: ignore[arg-type] # closed table above
        "inline" if kind in {"image", "pdf", "text"} else "attachment",
    )


def safe_file_name(file_id: UUID, safety: FileSafety) -> str:
    return f"{file_id}.{safety.suffix}"


def classify_stored_file(filename: str | None, content_type: str | None, head: bytes) -> FileSafety:
    """Do not promote a persisted unsupported decision back to a generic upload hint.

    New uploads use classify_file, which resolves generic declarations before storage.
    Archive/import consumers preserve that decision, including conservative legacy rows.
    """
    decision = classify_file(filename, content_type, head)
    if (content_type or "").partition(";")[0].strip().lower() == "application/octet-stream":
        return _BINARY
    return decision


def file_response_headers(file_id: UUID, safety: FileSafety, *, download: bool) -> dict[str, str]:
    disposition: Literal["inline", "attachment"] = "attachment" if download else safety.disposition
    return {
        "content-disposition": content_disposition(
            safe_file_name(file_id, safety), disposition=disposition
        ),
        **FILE_SECURITY_HEADERS,
    }
