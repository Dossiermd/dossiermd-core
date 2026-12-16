"""Format-boundary output encoders.

Each helper encodes for exactly ONE output format, at the point bytes leave in that format.
They are deliberately separate: a ZIP entry name, a header parameter, markup text and a CSV
cell have different hazards, and one generic "escape" would be wrong for at least three of
them. None of them decides access, type or inline/attachment: ``file_safety`` already
made that decision, and encoding never widens it.

ZIP: ``ZipEntries`` is the only code that writes ZIP members for patient data. One instance
per archive owns that archive's name namespace.
HTTP: ``content_disposition`` builds every outbound Content-Disposition value.
Markup: ``markup_text`` escapes text for an XML/XHTML/HTML text node or quoted attribute.
"""

from __future__ import annotations

import html
import re
import unicodedata
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import IO, Literal
from urllib.parse import quote

_COMPONENT_BYTES = 180
_PATH_BYTES = 1024
_FORBIDDEN = frozenset('<>:"/\\|?*')
# Controls, format (bidi/zero-width), surrogates, line/paragraph separators, private-use
# and unassigned code points never belong in a saved file name.
_DROPPED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp", "Co", "Cn"})
# Windows reserves these stems on every volume, including the superscript-digit ports.
_DEVICES = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"{port}{i}" for port in ("com", "lpt") for i in (*range(1, 10), "¹", "²", "³")}
)
_EXTENSION = re.compile(r"[A-Za-z0-9]{1,16}", re.ASCII)
_GENERATED = re.compile(r"[A-Za-z0-9._-]+", re.ASCII)


def _invalid() -> ValueError:
    # Fixed text: a refused name is often patient-supplied and must not reach a log.
    return ValueError("invalid ZIP entry")


def _duplicate() -> ValueError:
    return ValueError("duplicate ZIP entry")


def _key(name: str) -> str:
    """What common extraction filesystems treat as the same name."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def _trim_edges(text: str, *, leading: bool = True) -> str:
    """Strip edge dots and any Unicode whitespace (NBSP and U+3000 included)."""
    end = len(text)
    while end and (text[end - 1] == "." or text[end - 1].isspace()):
        end -= 1
    start = 0
    while leading and start < end and (text[start] == "." or text[start].isspace()):
        start += 1
    return text[start:end]


def _is_device(name: str) -> bool:
    # Windows reserves the stem even before an extension ("CON.pdf", "aux.tar.gz").
    return _trim_edges(name.split(".", 1)[0]).lower() in _DEVICES


def _fit(text: str, budget: int) -> str:
    """The longest prefix of ``text`` in ``budget`` UTF-8 bytes; never splits a code point."""
    raw = text.encode("utf-8")
    if len(raw) <= budget:
        return text
    return raw[:budget].decode("utf-8", errors="ignore")


def _split_extension(name: str) -> tuple[str, str]:
    stem, dot, extension = name.rpartition(".")
    if dot and stem and _EXTENSION.fullmatch(extension):
        return stem, "." + extension
    return name, ""


def _bounded(stem: str, extension: str, suffix: str = "") -> str:
    """Fit ``stem`` + ``suffix`` + ``extension`` in the byte budget, then judge the RESULT:
    truncation and the trailing trim can expose a device stem ("CON   x.pdf" → "CON.pdf")
    or leave nothing, so the device check runs on what is emitted, never before."""
    budget = _COMPONENT_BYTES - len(extension) - len(suffix)
    fitted = _trim_edges(_fit(stem, budget), leading=False)
    if not fitted and not suffix:
        fitted = "file"
    name = fitted + suffix + extension
    if _is_device(name):
        return _bounded("file-" + fitted, extension, suffix)
    return name


def canonical_flat_name(name: str) -> str:
    """One flat, extraction-safe file name component (no collision handling)."""
    text = unicodedata.normalize("NFC", name)
    parts = [part for part in re.split(r"[/\\]", text) if part]
    text = parts[-1] if parts else ""
    text = "".join(
        c
        for c in text
        if c not in _FORBIDDEN and unicodedata.category(c) not in _DROPPED_CATEGORIES
    )
    return _bounded(*_split_extension(_trim_edges(text)))


def _components(path: str) -> list[str]:
    """A generated path's components, refused (never rewritten) unless already canonical."""
    if len(path.encode("utf-8")) > _PATH_BYTES:
        raise _invalid()
    parts = path.split("/")
    for part in parts:
        if (
            not _GENERATED.fullmatch(part)
            or len(part) > _COMPONENT_BYTES
            or part.startswith(".")
            or part.endswith(".")
            or _is_device(part)
        ):
            raise _invalid()
    return parts


class ZipNames:
    """One archive's name namespace, with no archive attached.

    Whole-path keys catch case/normalisation twins; per-parent directory spellings catch
    ``Data/a.json`` beside ``data/b.json`` and a name used both as a file and a directory,
    which would merge or collide when extracted even though the leaves differ.
    """

    def __init__(self) -> None:
        self._files: set[tuple[str, ...]] = set()
        self._dirs: dict[tuple[str, ...], str] = {}

    def _taken(self, keys: tuple[str, ...]) -> bool:
        return keys in self._files or keys in self._dirs

    def check_path(self, path: str) -> str:
        parts = _components(path)
        keys = tuple(_key(part) for part in parts)
        if self._taken(keys):
            raise _duplicate()
        for depth in range(1, len(parts)):
            parent = keys[:depth]
            if parent in self._files:
                raise _duplicate()
            spelling = self._dirs.get(parent)
            if spelling is not None and spelling != parts[depth - 1]:
                raise _duplicate()
        return path

    def add(self, path: str) -> None:
        """Record a path ``check_path`` accepted (call only once its bytes were written)."""
        parts = path.split("/")
        keys = tuple(_key(part) for part in parts)
        for depth in range(1, len(parts)):
            self._dirs.setdefault(keys[:depth], parts[depth - 1])
        self._files.add(keys)

    def allocate_flat(self, name: str) -> str:
        """A free canonical root-level name for ``name``: ``_2``, ``_3``… before the extension."""
        candidate = canonical_flat_name(name)
        stem, extension = _split_extension(candidate)
        n = 1
        while self._taken((_key(candidate),)):
            n += 1
            candidate = _bounded(stem, extension, f"_{n}")
        return candidate


class ZipEntries:
    """The only writer of patient-data ZIP members; one per archive.

    ``write_flat`` allocates a canonical flat name (collections). ``write_path`` and
    ``open_path`` accept only already-canonical generated hierarchy (manifest, data files,
    shards, UUID document paths) and refuse rather than rename, because those paths are
    referenced from JSON. Each returns or writes the exact name stored in the archive.
    The caller owns the ZipFile and its spool.
    """

    def __init__(self, archive: zipfile.ZipFile) -> None:
        self._archive = archive
        self._names = ZipNames()

    def write_flat(self, name: str, data: str | bytes) -> str:
        entry = self._names.allocate_flat(name)
        self._archive.writestr(entry, data)
        self._names.add(entry)
        return entry

    def write_path(self, path: str, data: str | bytes) -> str:
        self._names.check_path(path)
        self._archive.writestr(path, data)
        self._names.add(path)
        return path

    @contextmanager
    def open_path(self, path: str, *, force_zip64: bool = False) -> Iterator[IO[bytes]]:
        """Stream one generated member. zipfile records the member when it closes, even
        on error, so the name is taken from the moment it opens."""
        self._names.check_path(path)
        with self._archive.open(path, "w", force_zip64=force_zip64) as member:
            self._names.add(path)
            yield member


_FALLBACK_UNSAFE = re.compile(r"[^A-Za-z0-9._ -]", re.ASCII)


def content_disposition(
    filename: str, *, disposition: Literal["inline", "attachment"] = "attachment"
) -> str:
    """One ASCII Content-Disposition value: a quoted ASCII fallback AND an RFC 5987
    ``filename*=UTF-8''…`` parameter, always both.

    The name is canonicalised exactly like a flat ZIP name, so no control, separator,
    quote, CR/LF or unbounded label can reach the header. ``disposition`` comes from the file-safety
    policy; the filename can never change it, nor the type or the approved suffix.
    """
    if disposition not in ("inline", "attachment"):
        raise ValueError("invalid disposition")
    name = canonical_flat_name(filename)
    stem, extension = _split_extension(name)
    ascii_stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode("ascii")
    # NFKD can produce a new device stem ("ＣＯＮ") or edge dots ("…abc"): same rules again.
    fallback = _bounded(_trim_edges(_FALLBACK_UNSAFE.sub("_", ascii_stem)), extension)
    encoded = quote(name, safe="", encoding="utf-8", errors="strict")
    return f"{disposition}; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


# XML 1.0 Char: #x9 | #xA | #xD | [#x20-#xD7FF] | [#xE000-#xFFFD] | [#x10000-#x10FFFF].
_REPLACEMENT = chr(0xFFFD)


def _xml_char(c: str) -> bool:
    o = ord(c)
    return (
        o in (0x9, 0xA, 0xD)
        or 0x20 <= o <= 0xD7FF
        or 0xE000 <= o <= 0xFFFD
        or 0x10000 <= o <= 0x10FFFF
    )


def markup_text(value: str) -> str:
    """Escape ``value`` once for an XML/XHTML/HTML text node or quoted attribute.

    Scalars XML 1.0 forbids (NUL and other C0 controls, lone surrogates, U+FFFE/U+FFFF)
    become U+FFFD, so the document still parses; CR becomes ``&#13;`` so an XML parser
    returns it instead of normalising it away. Never for URLs, JavaScript or CSS, and never
    over text that is already markup. TWIN: web ``src/lib/outputEncoding.ts``
    ``escapeMarkupText``, pinned by ``tests/fixtures/output_encoding.json``.
    """
    valid = "".join(c if _xml_char(c) else _REPLACEMENT for c in value)
    return html.escape(valid, quote=True).replace(chr(13), "&#13;")


_FORMULA_TRIGGERS = frozenset("=+-@")


def csv_cell(value: str | int | float | None) -> str | int | float | None:
    """One CSV cell, safe to open in a spreadsheet.

    A string whose first character after leading whitespace, controls or format characters
    (a BOM, a bidi mark) is ``=``, ``+``, ``-`` or ``@`` gets ONE leading apostrophe, so a
    spreadsheet shows it as text instead of evaluating it. Numbers and None pass through with
    their type: an actual negative reading stays a number. Quoting, CR/LF and embedded quotes
    stay with the csv module. Applied per emitted cell only — never to stored values or JSON.
    """
    if not isinstance(value, str):
        return value
    for c in value:
        if c.isspace() or unicodedata.category(c) in ("Cc", "Cf"):
            continue
        return "'" + value if c in _FORMULA_TRIGGERS else value
    return value
