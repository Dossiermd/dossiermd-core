"""Email-in active-file policy. Stdlib-only: imported by the secret-free MIME child.

One bounded signature sweep judges every plaintext central/local ZIP header.
It never opens, decompresses or recursively inspects members.
"""

from __future__ import annotations

import base64
import contextlib
import mimetypes
import quopri
import re
import struct
from dataclasses import dataclass
from email import policy
from email.header import decode_header, make_header
from email.message import EmailMessage, Message
from email.parser import BytesParser
from itertools import islice

from app.services.inbound_mail.constants import SCAN_MAX_FILE_BYTES

# Folded fields have ample headroom over RFC 5322's 998-byte physical-line limit.
_HEADER_BLOCK_BYTES = 64 * 1024
_HEADER_FIELD_BYTES = 32 * 1024  # admits a 100-ID References chain (~13.5 KiB)
_HEADER_PARAMETERS = 128  # MIME parameters only; conservative count includes quoted semicolons

_BLOCKED_EXTENSIONS = frozenset(
    (
        "exe com scr pif dll ocx cpl sys drv msi msp mst appx appxbundle msix msixbundle "
        "bat cmd js jse vbs vbe wsf wsh ps1 psm1 psd1 hta sh bash zsh csh ksh fish "
        "py pyw pl rb php jar "
        "lnk url scf inf reg chm msc jnlp settingcontent-ms application xll "
        "wsc sct appref-ms library-ms searchconnector-ms diagcab gadget xbap hlp iqy slk "
        "msh msh1 msh2 mshxml msh1xml msh2xml ps1xml ps2 ps2xml psc1 psc2 "
        "iso img vhd vhdx dmg pkg deb rpm apk cab msu "
        "docm dotm xlsm xltm xlsb xlam xla pptm potm ppsm ppam ppa sldm one "
        "mde accde ade adp "
        "html htm xhtml shtml mht mhtml svg svgz"
    ).split()
)
# Browser documents are safe as embedded archive assets, but remain blocked loose
# (including members unpacked for storage). HTA is executable, not a web document.
_WEB_DOCUMENT_EXTENSIONS = frozenset("html htm xhtml shtml mht mhtml svg svgz".split())
_EXECUTABLE_EXTENSIONS = _BLOCKED_EXTENSIONS - _WEB_DOCUMENT_EXTENSIONS
_BLOCKED_CONTENT_TYPES = frozenset(
    (
        "application/x-msdownload application/x-msdos-program application/x-dosexec "
        "application/vnd.microsoft.portable-executable application/x-msi "
        "application/x-ms-installer "
        "application/x-executable application/x-sharedlib application/x-mach-binary "
        "application/x-sh application/x-shellscript application/x-bat application/x-powershell "
        "application/javascript text/javascript application/ecmascript text/ecmascript "
        "text/vbscript application/x-vbscript application/hta application/java-archive "
        "application/x-java-archive application/x-ms-shortcut application/internet-shortcut "
        "application/x-iso9660-image application/x-apple-diskimage application/x-virtualbox-vhd "
        "application/x-apple-installer application/vnd.debian.binary-package "
        "application/x-debian-package application/x-rpm application/vnd.android.package-archive "
        "application/onenote text/html application/xhtml+xml multipart/related image/svg+xml "
        "application/vnd.ms-cab-compressed application/x-ms-application application/x-ms-xbap "
        "text/scriptlet application/x-iqy"
    ).split()
)
_MACH_MAGICS = frozenset(
    bytes.fromhex(magic)
    for magic in (
        "feedface",
        "cefaedfe",
        "feedfacf",
        "cffaedfe",
        "cafebabe",
        "bebafeca",
        "cafebabf",
        "bfbafeca",
    )
)


def safe_filename(name: str | None, part_id: str, content_type: str) -> str:
    """The canonical Email-in display/storage filename, shared with filing and policy."""
    raw = name or ""
    # decode_header's regex is quadratic in unclosed encoded-word openers.
    if 0 < raw.count("=?") <= 10:
        with contextlib.suppress(Exception):
            raw = str(make_header(decode_header(raw)))
    raw = _clean_filename(raw)
    if raw:
        return raw
    extension = mimetypes.guess_extension(content_type) or ".bin"
    return f"attachment-{part_id.replace('.', '-')}{extension}"


def _clean_filename(raw: str) -> str:
    """Filename cleanup without interpreting encoded words again."""
    raw = re.sub(r"[\x00-\x1f\x7f]", "", re.sub(r"[\ud800-\udfff]", "\ufffd", raw))
    raw = raw.replace("\\", "/").rsplit("/", 1)[-1]
    raw = re.sub(r"\s+", " ", raw).strip().lstrip(".").strip()
    if len(raw) > 200:
        stem, dot, ext = raw.rpartition(".")
        raw = stem[: 200 - len(ext) - 1] + "." + ext if dot and 0 < len(ext) <= 10 else raw[:200]
    return raw


def _download_filename(name: str | None) -> str:
    # Stdlib-only twin of documents.safe_header_filename; pinned by a drift test.
    cleaned = "".join(c for c in (name or "") if c >= " " and c != "\x7f" and c not in {'"', "\\"})
    return cleaned or "file"


def _effective_names(filename: str) -> tuple[str, ...] | None:
    pending = [safe_filename(filename, "1", "application/octet-stream")]
    seen: set[str] = set()
    names: set[str] = set()
    # Judge both browser paths after the download edge, then cleaned decodings
    # to a bounded fixpoint. Canonicalise the raw name only once.
    for _ in range(201):
        if not pending:
            return tuple(names)
        stored = pending.pop()
        seen.add(stored)
        for candidate in dict.fromkeys((stored, _download_filename(stored))):
            openers = candidate.count("=?")
            if openers > 10:
                return None
            decoded = candidate
            if openers:
                with contextlib.suppress(Exception):
                    decoded = str(make_header(decode_header(candidate)))
            names.update((candidate, candidate.rstrip(" ."), decoded, decoded.rstrip(" .")))
            cleaned = _clean_filename(decoded) or "attachment-1.bin"
            if cleaned not in seen and cleaned not in pending:
                pending.append(cleaned)
    return None if pending else tuple(names)  # bounded interpretation cannot be proved safe


def _blocked_name(filename: str) -> bool:
    names = _effective_names(filename)
    return names is None or any(
        name.rpartition(".")[2].lower() in _BLOCKED_EXTENSIONS for name in names
    )


def _blocked_member(name: str) -> bool:
    # Match the name users receive after ZIP filename sanitisation on either platform.
    name = name.partition("\x00")[0]
    names = _effective_names(name)
    return names is None or any(
        n.rpartition(".")[2].lower() in _EXECUTABLE_EXTENSIONS or n.lower() == "vbaproject.bin"
        for n in names
    )


# A zero-width match advances one byte per hit, including headers inside headers.
_ZIP_HEADERS = re.compile(rb"(?=PK(?:\x01\x02|\x03\x04))")
_ZIP_HITS = 131_070
_ZIP_HEADER_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class ZipResolution:
    drop_reason: str | None = None
    largest_member: int = 0
    total_size: int = 0


def _blocked_zip_name(raw: bytes) -> bool:
    """Judge both reader decodes; ASCII has the same interpretation in either."""
    if not raw:
        return False
    try:
        if _blocked_member(raw.decode("utf-8")):
            return True
    except UnicodeDecodeError:
        pass
    return not raw.isascii() and _blocked_member(raw.decode("cp437"))


def resolve_zip(data: bytes) -> ZipResolution:
    """Sweep every central/local header; no archive or end-record parsing."""
    header_bytes = largest = total = 0
    # Byte keys give exact-name equality, with both count and retained bytes bounded
    # by the existing hit/header caps. Collect first: local hits can follow centrals.
    local_names: set[bytes] = set()
    central_sizes: list[tuple[bytes, int]] = []
    try:
        for hits, match in enumerate(_ZIP_HEADERS.finditer(data), 1):
            if hits > _ZIP_HITS:
                return ZipResolution("blocked_container")
            pos = match.start()
            central = data[pos + 2] == 1
            fixed = 46 if central else 30
            name_start = pos + fixed
            if name_start > len(data):
                continue
            header_bytes += fixed
            if header_bytes > _ZIP_HEADER_BYTES:
                return ZipResolution("blocked_container")
            name_size, extra_size = struct.unpack_from("<HH", data, pos + (28 if central else 26))
            name_end = name_start + name_size
            if name_end > len(data):
                # Readers can list the available name bytes; skipping loses names/sizes.
                return ZipResolution("blocked_container")
            extra_end = min(name_end + extra_size, len(data))
            header_bytes += extra_end - name_start
            if header_bytes > _ZIP_HEADER_BYTES:
                return ZipResolution("blocked_container")
            name = data[name_start:name_end]
            if _blocked_zip_name(name):
                return ZipResolution("blocked_type")
            size = struct.unpack_from("<I", data, pos + 24)[0] if central else 0
            size64 = None
            extra_pos = name_end
            while extra_pos + 4 <= extra_end:
                tag, length = struct.unpack_from("<HH", data, extra_pos)
                value_start = extra_pos + 4
                value_end = value_start + length
                if value_end > extra_end:
                    break
                if tag == 0x7075 and length >= 5:
                    try:
                        alternate = data[value_start + 5 : value_end].decode("utf-8")
                    except UnicodeDecodeError:
                        pass
                    else:
                        if _blocked_member(alternate):
                            return ZipResolution("blocked_type")
                elif central and tag == 1 and size == 0xFFFFFFFF and length >= 8:
                    # Uncompressed size is the first ZIP64 value when its field is a sentinel.
                    value = struct.unpack_from("<Q", data, value_start)[0]
                    size64 = value if size64 is None else max(size64, value)
                extra_pos = value_end
            if central:
                # An unresolved sentinel is already above both configured scan limits.
                size = size64 if size64 is not None else size
                central_sizes.append((name, size))
            else:
                local_names.add(name)
        for name, size in central_sizes:
            if name in local_names:
                largest = max(largest, size)
                total += size
        return ZipResolution(largest_member=largest, total_size=total)
    except Exception:  # noqa: BLE001 - bounded inspection/resource failures cannot be kept
        return ZipResolution("blocked_container")


def zip_exceeds_scan_limits(data: bytes, max_file_bytes: int, max_total_bytes: int) -> bool:
    """Consumes central sizes from the same sweep used by the type policy."""
    result = resolve_zip(data)
    return (
        result.drop_reason == "blocked_container"
        or result.largest_member > max_file_bytes
        or result.total_size > max_total_bytes
    )


def is_message_container(filename: str, content_type: str) -> bool:
    return content_type == "message/rfc822" or any(
        name.lower().endswith(".eml") for name in (_effective_names(filename) or ())
    )


def _leaf_bytes(part: Message, limit: int, *, complete: bool = False) -> bytes:
    # The parser keeps undecoded bytes as surrogateescaped text. get_payload() would
    # replace non-ASCII binary magic before we could inspect it.
    payload = part._payload
    if not isinstance(payload, str):
        raise ValueError("not a leaf")
    encoding = str(part.get("Content-Transfer-Encoding", "")).strip().lower()
    if encoding == "base64":
        encoded_limit = 4 * ((limit + 2) // 3)
        sample = "".join(
            islice((c for c in payload if not c.isspace()), encoded_limit + int(complete))
        )
        if len(sample) > encoded_limit:
            raise ValueError("container leaf size limit")
        decoded = base64.b64decode(sample, validate=True)
        if complete and len(decoded) > limit:
            raise ValueError("container leaf size limit")
        return decoded if complete else decoded[:limit]
    if encoding == "quoted-printable":
        out = bytearray()
        pending = b""
        for pos in range(0, len(payload), 4096):
            chunk = pending + payload[pos : pos + 4096].encode("ascii", "surrogateescape")
            last = chunk.rfind(b"=")
            stop = last if last >= 0 and len(chunk) - last <= 3 else len(chunk)
            out.extend(quopri.decodestring(chunk[:stop])[: limit + int(complete) - len(out)])
            pending = chunk[stop:]
            if len(out) > limit:
                raise ValueError("container leaf size limit")
            if len(out) == limit and not complete:
                return bytes(out)
        out.extend(quopri.decodestring(pending)[: limit + int(complete) - len(out)])
        if len(out) > limit:
            raise ValueError("container leaf size limit")
        return bytes(out)
    if encoding not in ("", "7bit", "8bit", "binary"):
        raise ValueError("unknown transfer encoding")
    if complete and len(payload) > limit:
        raise ValueError("container leaf size limit")
    return payload[:limit].encode("ascii", "surrogateescape")


def blocked_container(data: bytes) -> bool:
    """Bound message/header parsing, magic probes and complete potential-ZIP leaves."""
    try:
        created = 0
        header_bytes = 0

        def message_factory(*, policy: policy.Policy | None = None) -> EmailMessage:
            nonlocal created, header_bytes
            if created >= 100:
                raise ValueError("container part limit")
            created += 1
            # FeedParser constructs each message immediately before reading its headers.
            header_bytes = 0
            return EmailMessage(policy=policy)

        def header_source_parse(lines: list[str]) -> tuple[str, str]:
            nonlocal header_bytes
            size = sum(len(line) for line in lines)  # raw ASCII/surrogateescaped bytes
            header_bytes += size
            name = lines[0].partition(":")[0].lower()
            if (
                header_bytes > _HEADER_BLOCK_BYTES
                or size > _HEADER_FIELD_BYTES
                or (
                    name in ("content-type", "content-disposition")
                    and sum(line.count(";") for line in lines) > _HEADER_PARAMETERS
                )
            ):
                raise ValueError("container header limit")
            # This hook runs before even FeedParser's structured Content-Type access.
            return policy.default.header_source_parse(lines)

        parser = BytesParser(
            policy=policy.default.clone(
                message_factory=message_factory, header_source_parse=header_source_parse
            )
        )
        root = parser.parsebytes(data)
        stack = [(root, 1)]
        seen = 0
        while stack:
            part, depth = stack.pop()
            seen += 1
            if depth > 10 or seen > 100 or part.defects:
                return True
            content_type = part.get_content_type().lower()
            filename = part.get_filename() or ""
            payload = part._payload  # inspecting shape must not decode an entire leaf
            container = is_message_container(filename, content_type)
            body = (
                content_type in ("text/plain", "text/html")
                and not filename
                and part.get_content_disposition() != "attachment"
            )
            if not body and blocked_type(
                filename,
                content_type,
                b"" if isinstance(payload, list) or container else _leaf_bytes(part, 4096),
            ):
                return True
            if not body and not container and not isinstance(payload, list):
                # Complete bounded bytes also expose PE targets beyond the prefix.
                leaf = _leaf_bytes(part, SCAN_MAX_FILE_BYTES, complete=True)
                if attachment_drop_reason(filename, content_type, leaf) is not None:
                    return True
            if isinstance(payload, list):
                if len(payload) + seen + len(stack) > 100:
                    return True
                stack.extend((child, depth + 1) for child in reversed(payload))
            elif container:
                nested = _leaf_bytes(part, SCAN_MAX_FILE_BYTES, complete=True)
                stack.append((parser.parsebytes(nested), depth + 1))
            elif content_type.startswith("multipart/"):
                return True
        return False
    except Exception:  # noqa: BLE001 - an unvalidated container is quarantined, never kept
        return True


def attachment_drop_reason(filename: str, content_type: str, data: bytes) -> str | None:
    """Effective names/types/magic precede the shared ZIP signature sweep."""
    content_type = content_type.partition(";")[0].strip().lower()
    if (
        _blocked_name(filename)
        or content_type in _BLOCKED_CONTENT_TYPES
        or "macroenabled" in content_type
    ):
        return "blocked_type"
    if data.startswith((b"\x7fELF", b"#!")) or data[:4] in _MACH_MAGICS:
        return "blocked_type"
    if data.startswith(b"MZ") and len(data) >= 64:
        offset = struct.unpack_from("<I", data, 0x3C)[0]
        if 64 <= offset <= len(data) - 4 and data[offset : offset + 4] == b"PE\0\0":
            return "blocked_type"
    return resolve_zip(data).drop_reason


def blocked_type(filename: str, content_type: str, data: bytes) -> bool:
    """Compatibility predicate for active types, separate from ZIP ambiguity."""
    return attachment_drop_reason(filename, content_type, data) == "blocked_type"
