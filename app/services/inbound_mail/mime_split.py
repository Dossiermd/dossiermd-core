# app/services/inbound_mail/mime_split.py
"""Email in — split a raw forwarded email into its readable body and its real attachments.

PURE and stdlib-only (including ``constants``/``types``/``type_policy``): this module runs inside
the sandbox child ``app/services/mail_split_worker.py``, which must never import config, the
DB or the KMS (tests/test_security_hardening.py). The bytes are hostile: nothing here raises
on malformed MIME, renders HTML, or follows a link.

* Part ids are the 1-based MIME tree path. A ``message/rfc822`` part's inner message continues
  the path (part "2" → its children "2.1", "2.2"), so processing and filing agree on ids.
* "Forward as attachment" is unwrapped up to MAX_NESTING levels (deeper: a bounded policy
  walk validates the opaque ``.eml`` before keeping it); inline forwards are recognised
  from the Gmail / Outlook / Apple Mail header blocks.
* Kept: PDFs, real images, office files, zips (unpacked at filing), ``.ics`` (as kind "ics").
  Dropped (recorded with a reason): tracking pixels, small cid/inline logos, S/MIME signature
  files, vCards, active file types, unvalidated message containers, and anything past
  MAX_ATTACHMENTS.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import html as htmllib
import re
import struct
from dataclasses import dataclass, field
from email import policy
from email.header import decode_header, make_header
from email.headerregistry import Address, AddressHeader
from email.message import EmailMessage, Message
from email.parser import BytesHeaderParser, BytesParser
from email.utils import format_datetime, getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

from app.services.inbound_mail.constants import (
    BODY_TEXT_MAX,
    INLINE_LOGO_MAX_BYTES,
    MAX_ATTACHMENTS,
    MAX_MIME_PARTS,
    MAX_NESTING,
    PIXEL_MAX_BYTES,
    PIXEL_MAX_DIM,
)
from app.services.inbound_mail.type_policy import (
    attachment_drop_reason,
    blocked_container,
    is_message_container,
    safe_filename,
)
from app.services.inbound_mail.types import SplitPart, SplitResult

_MAX_MULTIPART_DEPTH = 32
_IMAGE_PROBE_MAX = 64 * 1024
_SIGNATURE_TYPES = frozenset({"application/pkcs7-signature", "application/x-pkcs7-signature"})
_VCARD_TYPES = frozenset({"text/vcard", "text/x-vcard", "text/directory"})
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SURROGATES = re.compile(r"[\ud800-\udfff]")
_FORWARD_MARKER = re.compile(
    r"(?im)^[ \t>]*(?:-{2,}\s*(?:forwarded|original) message\s*-{2,}"
    r"|begin forwarded message:|_{10,})[ \t]*$"
)
_FROM_LINE = re.compile(r"(?im)^[ \t>*]*from:[ \t]*(.+?)[ \t]*$")
_DATE_LINE = re.compile(r"(?im)^[ \t>*]*(?:date|sent):[ \t]*(.+?)[ \t]*$")
_LOOSE_FORMATS = (
    "%a, %d %b %Y %H:%M",  # Gmail UK: Mon, 28 Sep 2026 at 09:12
    "%a, %d %b %Y %I:%M %p",
    "%a, %b %d, %Y %I:%M %p",  # Gmail US: Mon, Sep 28, 2026 at 9:12 AM
    "%A, %B %d, %Y %I:%M %p",  # Outlook US: Monday, September 28, 2026 9:12 AM
    "%A, %d %B %Y %H:%M",  # Outlook UK: Monday, 28 September 2026 09:12
    "%A, %d %B %Y %I:%M %p",
    "%d %B %Y %H:%M:%S",  # Apple UK: 28 September 2026 at 09:12:00 BST
    "%d %B %Y %H:%M",
    "%B %d, %Y %I:%M:%S %p",  # Apple US: September 28, 2026 at 9:12:00 AM PDT
    "%B %d, %Y %H:%M:%S",
)
_ZONE_HOURS = {
    "UTC": 0,
    "GMT": 0,
    "BST": 1,
    "CET": 1,
    "CEST": 2,
    "EST": -5,
    "EDT": -4,
    "CST": -6,
    "CDT": -5,
    "MST": -7,
    "MDT": -6,
    "PST": -8,
    "PDT": -7,
}


@dataclass
class _Level:
    plain: list[str] = field(default_factory=list)
    html: list[str] = field(default_factory=list)
    header: str = ""  # the forwarded-message block for levels ≥ 1


@dataclass
class _Walk:
    include_data: bool
    parts: list[SplitPart] = field(default_factory=list)
    levels: list[_Level] = field(default_factory=lambda: [_Level()])
    kept: int = 0
    truncated: bool = False  # MAX_MIME_PARTS reached: the walk records nothing more
    original_from: str | None = None
    original_sent_at: datetime.datetime | None = None


# --- small helpers ------------------------------------------------------------------------------


def _join(prefix: str, i: int) -> str:
    return f"{prefix}.{i}" if prefix else str(i)


def _valid_text(value: str) -> str:
    return _SURROGATES.sub("\ufffd", value)


def _nullable_text(value: str | None) -> str | None:
    return _valid_text(value) if value is not None else None


def _one_line(value: str) -> str:
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", _valid_text(value))).strip()


def _header(msg: Message, name: str, *, tolerant: bool = False, strict: bool = False) -> str:
    try:
        # Subject is unstructured. Decode its raw words before the header registry can
        # attempt to encode an invalid charset result (e.g. a UTF-7 surrogate).
        value = (
            next((v for k, v in msg.raw_items() if k.lower() == "subject"), None)
            if name.lower() == "subject"
            else msg.get(name)
        )
        if value is None:
            return ""
        # raw_items() represents raw header bytes with surrogateescape. Latin-1
        # carries those bytes through decode_header's raw-unicode-escape conversion,
        # including unlabelled fragments adjacent to RFC 2047 encoded words.
        raw = str(value).encode("utf-8", errors="surrogateescape").decode("latin-1")
        fragments = []
        for fragment, charset in decode_header(raw):
            if isinstance(fragment, str):
                fragment = fragment.encode("latin-1")
            try:
                fragment = fragment.decode(
                    charset or "utf-8", errors="strict" if strict else "replace"
                )
            except LookupError:
                if strict:
                    raise
                fragment = fragment.decode("utf-8", errors="replace")
            if strict and _SURROGATES.search(fragment):
                raise UnicodeError("undecodable header")
            fragments.append((_valid_text(fragment), None))
        return _one_line(str(make_header(fragments)))
    except Exception:  # noqa: BLE001 - only the opaque fallback may omit hostile metadata
        if tolerant:
            return ""
        raise


def _addr(value: str) -> str | None:
    try:
        pairs = getaddresses([value])
    except Exception:  # noqa: BLE001
        return None
    for _name, address in pairs:
        if "@" in address:
            return address.strip().lower()
    return None


def sender_address(msg: Message) -> str | None:
    """Single valid From mailbox for trust AND Always accept; display defects are harmless."""
    try:
        values = [value for name, value in msg.raw_items() if name.lower() == "from"]
        if len(values) != 1:
            return None
        value = values[0]
        if len(value) > 1024 or value.count("(") > 16:
            return None
        header = policy.default.header_factory("From", value)
        if (
            not isinstance(header, AddressHeader)
            or any(group.display_name is not None for group in header.groups)
            or len(header.addresses) != 1
        ):
            return None
        # The stdlib keeps each defect on its parse-tree token. Ignore only the
        # display-name subtree; repaired mailbox/address syntax still fails closed.
        pending = [header._parse_tree]
        while pending:
            token = pending.pop()
            if token.token_type == "display-name":  # noqa: S105 - stdlib grammar token
                continue
            if token.defects:
                return None
            if isinstance(token, list):
                pending.extend(token)
        address = Address(addr_spec=header.addresses[0].addr_spec)
        if not address.username or not address.domain:
            return None
        return address.addr_spec.lower()
    except Exception:  # noqa: BLE001 - hostile structured headers never grant trust
        return None


def _aware(dt: datetime.datetime) -> datetime.datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=datetime.UTC)


def _rfc2822_date(value: str) -> datetime.datetime | None:
    if not value:
        return None
    try:
        return _aware(parsedate_to_datetime(value))
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def _loose_date(value: str) -> datetime.datetime | None:
    """A date as a mail client prints it in a forwarded-header block."""
    cleaned = re.sub(r"\s+at\s+", " ", value.strip())
    cleaned = re.sub(r"\bSept\b", "Sep", cleaned)
    zone = None  # Override an RFC offset only for an explicitly extracted zone.
    suffix = re.search(r"\s+([A-Z]+|(?:GMT|UTC)?[+-]\d{1,2}(?::?\d{2})?)$", cleaned, re.I)
    if suffix and suffix[1].upper() not in ("AM", "PM"):
        token = suffix[1].upper()
        if token in _ZONE_HOURS:
            zone = datetime.timezone(datetime.timedelta(hours=_ZONE_HOURS[token]))
        else:
            numeric = re.fullmatch(r"(?:GMT|UTC)?([+-])(\d{1,2})(?::?(\d{2}))?", token)
            if numeric is None:
                return None  # An unknown explicit zone must not become UTC.
            hours, minutes = int(numeric[2]), int(numeric[3] or 0)
            if hours >= 24 or minutes >= 60:
                return None
            offset = datetime.timedelta(hours=hours, minutes=minutes)
            zone = datetime.timezone(offset if numeric[1] == "+" else -offset)
        cleaned = cleaned[: suffix.start()].strip()
    for fmt in _LOOSE_FORMATS:
        try:
            return datetime.datetime.strptime(cleaned, fmt).replace(tzinfo=zone or datetime.UTC)
        except ValueError:
            continue
    if re.search(r"\b(?:AM|PM)\b", cleaned):
        return None  # RFC 2822 parsing can silently misread an unsupported 12-hour format.
    parsed = _rfc2822_date(cleaned)
    return parsed.replace(tzinfo=zone) if parsed is not None and zone is not None else parsed


def _text_of(part: Any) -> str:
    # An unknown charset / broken transfer encoding falls back to the raw bytes.
    with contextlib.suppress(Exception):
        content = part.get_content()
        if isinstance(content, str):
            return _valid_text(content)
    data = part.get_payload(decode=True)
    return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else ""


def _image_dims(data: bytes) -> tuple[int, int] | None:
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return int(width), int(height)
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        width, height = struct.unpack("<HH", data[6:10])
        return int(width), int(height)
    if data[:2] == b"BM" and len(data) >= 22:
        dib_size = int.from_bytes(data[14:18], "little")
        if dib_size == 12:  # OS/2 BITMAPCOREHEADER
            width, height = struct.unpack("<HH", data[18:22])
            return int(width), int(height)
        if dib_size >= 40 and len(data) >= 26:
            width, height = struct.unpack("<ii", data[18:26])
            return int(width), abs(int(height))  # Negative height denotes a top-down BMP.
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        riff_end = min(len(data), int.from_bytes(data[4:8], "little") + 8)
        end = min(riff_end, _IMAGE_PROBE_MAX)
        offset = 12
        while offset + 8 <= end:
            tag = data[offset : offset + 4]
            size = int.from_bytes(data[offset + 4 : offset + 8], "little")
            payload = offset + 8
            if payload + size > riff_end:
                break
            if tag == b"VP8X" and size >= 10 and payload + 10 <= end:
                return (
                    int.from_bytes(data[payload + 4 : payload + 7], "little") + 1,
                    int.from_bytes(data[payload + 7 : payload + 10], "little") + 1,
                )
            if tag == b"VP8L" and size >= 5 and payload + 5 <= end and data[payload] == 0x2F:
                bits = int.from_bytes(data[payload + 1 : payload + 5], "little")
                if bits >> 29 == 0:  # lossless format version
                    return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if (
                tag == b"VP8 "
                and size >= 10
                and payload + 10 <= end
                and not data[payload] & 1
                and data[payload + 3 : payload + 6] == b"\x9d\x01\x2a"
            ):
                return (
                    int.from_bytes(data[payload + 6 : payload + 8], "little") & 0x3FFF,
                    int.from_bytes(data[payload + 8 : payload + 10], "little") & 0x3FFF,
                )
            offset = payload + size + (size & 1)  # RIFF chunks have even-byte alignment.
    if data[:2] == b"\xff\xd8":
        # JPEG dimensions are in a start-of-frame segment, before the compressed scan.
        # Read only segment headers; no image decoder belongs in this sandbox module.
        offset = 2
        while offset < len(data) and data[offset] == 0xFF:
            while offset < len(data) and data[offset] == 0xFF:
                offset += 1
            if offset >= len(data):
                break
            marker = data[offset]
            offset += 1
            if marker in (0xD9, 0xDA):  # end-of-image / start-of-scan
                break
            if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
                continue  # standalone marker, no segment length
            if offset + 2 > len(data):
                break
            length = int.from_bytes(data[offset : offset + 2], "big")
            if length < 2 or offset + length > len(data):
                break
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC) and length >= 8:
                height, width = struct.unpack(">HH", data[offset + 3 : offset + 7])
                return int(width), int(height)
            offset += length
    return None


def html_to_text(html: str) -> str:
    """Parse inert HTML; drop closed script/style blocks and retain unfinished text."""
    chunks: list[str] = []
    length = 0
    pending = ""

    def emit(text: str) -> None:
        nonlocal length, pending
        text = _valid_text(text).replace("\xa0", " ")
        for match in re.finditer(r"\s+|\S+", text):
            word = match[0]
            if word.isspace():
                if "\n" in word:
                    pending = "\n" * min(2, pending.count("\n") + word.count("\n"))
                elif not pending:
                    pending = " "
                continue
            if length and pending:
                separator = pending[: BODY_TEXT_MAX - length]
                chunks.append(separator)
                length += len(separator)
            pending = ""
            word = word[: BODY_TEXT_MAX - length]
            chunks.append(word)
            length += len(word)
            if length == BODY_TEXT_MAX:
                return

    raw_text_tags = {"script", "style"}
    blocks = {
        "address",
        "article",
        "aside",
        "blockquote",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tr",
        "ul",
    }

    class BodyParser(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.raw_tag: str | None = None

        def separator(self, tag: str) -> None:
            if self.raw_tag is not None or length == BODY_TEXT_MAX:
                return
            if tag == "br":
                emit("\n")
            elif tag in blocks:
                if "\n" not in pending:
                    emit("\n")
            else:
                emit(" ")

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            self.separator(tag)
            if tag in raw_text_tags:
                self.raw_tag = tag

        def handle_endtag(self, tag: str) -> None:
            self.separator(tag)
            if tag == self.raw_tag:
                self.raw_tag = None

        def handle_data(self, data: str) -> None:
            if length < BODY_TEXT_MAX:
                if self.raw_tag is None:
                    emit(data)

        def handle_comment(self, data: str) -> None:
            self.separator("")

    parser = BodyParser()
    cursor, step = 0, 8192
    while cursor < len(html):
        parser.feed(html[cursor : cursor + step])
        cursor += step
        # Geometric feeds keep rescanning an incomplete raw-text block linear.
        step *= 2
    # `close()` can consume unfinished markup without delivering callbacks.
    # Inspect BEFORE close; test_html_parser_eof_detection_internals_are_stable
    # pins these stdlib internals. Never use them for content parsing.
    unfinished = bool(parser.rawdata or parser.cdata_elem)
    parser.close()
    unfinished = unfinished or bool(parser.rawdata or parser.cdata_elem)
    if unfinished or not "".join(chunks).strip():
        chunks.clear()
        length, pending = 0, ""
        # Excluding both angle brackets avoids the quadratic unmatched-'<' regex.
        # Malformed structure must not turn available text into an empty file.
        emit(htmllib.unescape(re.sub(r"<[^<>]*>", " ", html)))
    return "".join(chunks).strip()


def parse_forward_block(text: str) -> tuple[str | None, datetime.datetime | None]:
    """The original sender + date from an inline-forward header block (Gmail, Outlook,
    Apple Mail), or (None, None) when the text has no such block."""
    marker = _FORWARD_MARKER.search(text)
    if marker is None:
        return None, None
    block = text[marker.end() : marker.end() + 1500]
    from_line = _FROM_LINE.search(block)
    date_line = _DATE_LINE.search(block)
    sender = _addr(from_line.group(1)) if from_line else None
    when = _loose_date(date_line.group(1)) if date_line else None
    return sender, when


# --- the walk ---------------------------------------------------------------------------------


def _classify(
    content_type: str, filename: str, disposition: str | None, has_cid: bool, data: bytes
) -> tuple[str, str | None]:
    if reason := attachment_drop_reason(filename, content_type, data):
        return "dropped", reason
    lower = filename.lower()
    if content_type in _SIGNATURE_TYPES or lower.endswith(".p7s"):
        return "dropped", "signature"
    if content_type in _VCARD_TYPES or lower.endswith(".vcf"):
        return "dropped", "vcard"
    if content_type == "text/calendar" or lower.endswith(".ics"):
        return "ics", None
    if content_type.startswith("image/"):
        dims = _image_dims(data)
        tiny = dims is not None and dims[0] <= PIXEL_MAX_DIM and dims[1] <= PIXEL_MAX_DIM
        if len(data) < PIXEL_MAX_BYTES or tiny:
            return "dropped", "tracking_pixel"
        if (has_cid or disposition == "inline") and len(data) < INLINE_LOGO_MAX_BYTES:
            return "dropped", "logo"
    return "attachment", None


def _add_part(
    st: _Walk,
    *,
    part_id: str,
    filename: str,
    content_type: str,
    data: bytes,
    kind: str,
    reason: str | None,
) -> None:
    if st.truncated:
        return
    if len(st.parts) >= MAX_MIME_PARTS:
        # One marker says the rest was left out; the walk then stops.
        st.truncated = True
        kind, reason = "dropped", "too_many_parts"
    if (
        kind != "dropped"
        and is_message_container(filename, content_type)
        and blocked_container(data)
    ):
        kind, reason = "dropped", "blocked_container"
    if kind != "dropped":
        if st.kept >= MAX_ATTACHMENTS:
            kind, reason = "dropped", "too_many_parts"
        else:
            st.kept += 1
    st.parts.append(
        SplitPart(
            part_id=part_id,
            filename=filename,
            content_type=content_type,
            size=len(data),
            kind=kind,  # type: ignore[arg-type]
            drop_reason=reason,
            data=data if (st.include_data and kind != "dropped") else None,
        )
    )


# A media type the parent's frame check accepts; anything else is filed as opaque bytes,
# so one malformed header never fails the whole message in the sandbox.
_MEDIA_TYPE = re.compile(r"[a-z0-9!#$%&'*+.^_`|~-]+/[a-z0-9!#$%&'*+.^_`|~-]+")


def _leaf(part: Any, part_id: str, level: int, st: _Walk) -> None:
    content_type = part.get_content_type().lower()
    if not _MEDIA_TYPE.fullmatch(content_type):
        content_type = "application/octet-stream"
    disposition = part.get_content_disposition()
    raw_name = part.get_filename()
    if content_type in ("text/plain", "text/html") and disposition != "attachment" and not raw_name:
        if st.include_data:
            target = st.levels[level]
            (target.plain if content_type == "text/plain" else target.html).append(_text_of(part))
        return
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes):
        _opaque(part, part_id, st)
        return
    data = payload
    filename = safe_filename(raw_name, part_id, content_type)
    kind, reason = _classify(
        content_type, filename, disposition, part.get("Content-ID") is not None, data
    )
    if not data and kind != "dropped":
        _opaque(part, part_id, st)
        return
    _add_part(
        st,
        part_id=part_id,
        filename=filename,
        content_type=content_type,
        data=data,
        kind=kind,
        reason=reason,
    )


def _inner_message(part: Any) -> Message | None:
    payload = part.get_payload()
    if isinstance(payload, list) and payload and isinstance(payload[0], Message):
        return payload[0]
    return None


def _forward_header(inner: Message) -> str:
    lines = ["---------- Forwarded message ----------"]
    for name in ("From", "Date", "Subject"):
        value = _header(inner, name)
        if value:
            lines.append(f"{name}: {value}")
    return "\n".join(lines)


def _opaque(part: Message, part_id: str, st: _Walk, *, inner: Message | None = None) -> None:
    # Let serialization/header errors reach the whole-raw fallback. Never substitute b"".
    data = (inner if inner is not None else part).as_bytes()
    if not data:
        raise ValueError("empty opaque email")
    filename = safe_filename(part.get_filename(), part_id, "message/rfc822")
    if not filename.lower().endswith(".eml"):
        filename = safe_filename(filename + ".eml", part_id, "message/rfc822")
    _add_part(
        st,
        part_id=part_id,
        filename=filename,
        content_type="message/rfc822",
        data=data,
        kind="attachment",
        reason=None,
    )


def _walk(part: Any, part_id: str, level: int, fwd_depth: int, mp_depth: int, st: _Walk) -> None:
    if st.truncated:
        return
    content_type = part.get_content_type().lower()
    if content_type == "message/rfc822":
        inner = _inner_message(part)
        if inner is None or fwd_depth >= MAX_NESTING:
            _opaque(part, part_id, st, inner=inner)
            return
        st.levels.append(_Level(header=_forward_header(inner)))
        new_level = len(st.levels) - 1
        if new_level == 1:
            st.original_from = _addr(_header(inner, "From"))
            st.original_sent_at = _rfc2822_date(_header(inner, "Date"))
        _walk_container(inner, part_id, new_level, fwd_depth + 1, st)
        return
    if part.is_multipart():
        if mp_depth >= _MAX_MULTIPART_DEPTH:
            _opaque(part, part_id, st)
            return
        for i, child in enumerate(part.iter_parts(), 1):
            if st.truncated:
                break
            _walk(child, _join(part_id, i), level, fwd_depth, mp_depth + 1, st)
        return
    _leaf(part, part_id, level, st)


def _walk_container(msg: Any, prefix: str, level: int, fwd_depth: int, st: _Walk) -> None:
    if msg.is_multipart() and msg.get_content_type().lower() != "message/rfc822":
        for i, child in enumerate(msg.iter_parts(), 1):
            if st.truncated:
                break
            _walk(child, _join(prefix, i), level, fwd_depth, 1, st)
    else:
        _walk(msg, _join(prefix, 1), level, fwd_depth, 1, st)


def _level_text(level: _Level) -> str:
    plain = [t.strip() for t in level.plain if t.strip()]
    if plain:
        return "\n\n".join(plain)
    return "\n\n".join(html_to_text(h) for h in level.html if h.strip()).strip()


def split_message(raw: bytes, *, include_data: bool = True) -> SplitResult:
    st = _Walk(include_data=include_data)
    try:
        msg: Message = BytesParser(policy=policy.default).parsebytes(raw)
        _walk_container(msg, "", 0, 0, st)
        return _split_result(msg, st)
    except Exception:  # noqa: BLE001 - hostile deferred headers/serialization can fail too
        # Discard partial walk state: the whole raw message already contains every part.
        st = _Walk(include_data=include_data)
        # compat32 avoids deferred Content-Type parsing even during parser.close().
        # Only the four display headers are decoded below; the body stays opaque.
        msg = BytesHeaderParser(policy=policy.compat32).parsebytes(raw)
        _add_part(
            st,
            part_id="1",
            filename=safe_filename(None, "1", "message/rfc822"),
            content_type="message/rfc822",
            data=raw,
            kind="attachment",
            reason=None,
        )
        return _split_result(msg, st, tolerant_headers=True)


def _split_result(msg: Message, st: _Walk, *, tolerant_headers: bool = False) -> SplitResult:
    chunks: list[str] = []
    for index, level in enumerate(st.levels if st.include_data else []):
        text = _level_text(level)
        if index == 0:
            if text:
                chunks.append(text)
        else:
            chunks.append(level.header + (f"\n\n{text}" if text else ""))
    body = "\n\n".join(chunks)[:BODY_TEXT_MAX]

    original_from, original_sent_at = st.original_from, st.original_sent_at
    if st.include_data and original_from is None and original_sent_at is None:
        original_from, original_sent_at = parse_forward_block(_level_text(st.levels[0]))
    message_id = (
        _header(msg, "Message-ID", tolerant=tolerant_headers).strip("<>").strip()[:255] or None
    )
    try:
        subject = _header(msg, "Subject", strict=True)
        subject_undecodable = False
    except Exception:  # noqa: BLE001 - an unreadable privacy marker must fail closed
        subject = _header(msg, "Subject", tolerant=True)
        subject_undecodable = True
    return SplitResult(
        from_address=sender_address(msg),
        # Privacy is decided by the parent on the COMPLETE decoded subject.
        # Display/storage summaries and minimal_email cap it only afterwards.
        subject=subject,
        sent_at=_rfc2822_date(_header(msg, "Date", tolerant=tolerant_headers)),
        message_id=message_id,
        original_from=original_from,
        original_sent_at=original_sent_at,
        body_text=body,
        parts=st.parts,
        subject_undecodable=subject_undecodable,
    )


# --- transport (sandbox child → parent) and the filed email document ----------------------------


def result_to_json(r: SplitResult) -> dict[str, Any]:
    def when(dt: datetime.datetime | None) -> str | None:
        return dt.isoformat() if dt is not None else None

    return {
        "from_address": _nullable_text(r.from_address),
        "subject": _valid_text(r.subject),
        "subject_undecodable": r.subject_undecodable,
        "sent_at": when(r.sent_at),
        "message_id": _nullable_text(r.message_id),
        "original_from": _nullable_text(r.original_from),
        "original_sent_at": when(r.original_sent_at),
        "body_text": _valid_text(r.body_text),
        "parts": [
            {
                "part_id": _valid_text(p.part_id),
                "filename": _valid_text(p.filename),
                "content_type": _valid_text(p.content_type),
                "size": p.size,
                "kind": _valid_text(p.kind),
                "drop_reason": _nullable_text(p.drop_reason),
                "data": base64.b64encode(p.data).decode() if p.data is not None else None,
            }
            for p in r.parts
        ],
    }


def result_from_json(d: dict[str, Any]) -> SplitResult:
    if type(d["subject_undecodable"]) is not bool:
        raise ValueError("invalid subject flag")

    def when(value: object) -> datetime.datetime | None:
        return datetime.datetime.fromisoformat(value) if isinstance(value, str) else None

    return SplitResult(
        from_address=_nullable_text(d.get("from_address")),
        subject=_valid_text(str(d.get("subject") or "")),
        sent_at=when(d.get("sent_at")),
        message_id=_nullable_text(d.get("message_id")),
        original_from=_nullable_text(d.get("original_from")),
        original_sent_at=when(d.get("original_sent_at")),
        body_text=_valid_text(str(d.get("body_text") or "")),
        parts=[
            SplitPart(
                part_id=_valid_text(str(p["part_id"])),
                filename=_valid_text(str(p["filename"])),
                content_type=_valid_text(str(p["content_type"])),
                size=int(p["size"]),
                kind=_valid_text(p["kind"]),  # type: ignore[arg-type]
                drop_reason=_nullable_text(p.get("drop_reason")),
                data=base64.b64decode(p["data"]) if p.get("data") is not None else None,
            )
            for p in d.get("parts", [])
        ],
        subject_undecodable=d["subject_undecodable"],
    )


def minimal_email(r: SplitResult, saved: list[str]) -> bytes:
    """The filed email document: a single-part text/plain UTF-8 (8bit) RFC 822 message with
    From/Date/Subject/Message-ID and the body, plus a note naming the attachments that were
    saved as their own documents. Readable by every client's email preview and by extract_text."""
    msg = EmailMessage()
    if r.from_address:
        msg["From"] = _one_line(r.from_address)
    if r.sent_at is not None:
        msg["Date"] = format_datetime(_aware(r.sent_at))
    msg["Subject"] = _one_line(r.subject)[:998]
    if r.message_id:
        try:
            message_id = _one_line(r.message_id)
            message_id.encode("ascii")  # Message-ID cannot use encoded words.
            msg["Message-ID"] = f"<{message_id}>"
        except Exception:  # noqa: BLE001 - an unparseable id is simply left out
            del msg["Message-ID"]
    body = r.body_text
    if saved:
        body += "\n\n— Attachments saved separately: " + ", ".join(saved)
    msg.set_content(_valid_text(body), charset="utf-8", cte="8bit")
    return msg.as_bytes()
