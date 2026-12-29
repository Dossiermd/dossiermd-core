"""The decrypted readings of one archive, kept in a private temporary file.

A family can hold millions of readings, so an export or import never has them all in memory.
SQLite removes the file's name when it opens it, so nothing is left behind when the process
dies, and it writes to disk only what does not fit its small cache.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import math
import re
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator, Set
from typing import IO, Any

from app.services.archive_import import ArchiveTooLarge

FIELDS = (
    "id",
    "member_id",
    "metric_type",
    "custom_metric",
    "unit",
    "original_unit",
    "measured_at",
    "source",
    "source_app",
    "total_day",
    "document_id",
    "value",
    "value2",
    "notes",
    "canonical_value",
    "canonical_value2",
    "canonical_unit",
    "canonical_status",
    "canonical_version",
)
_JSON_BYTES = 1 << 20
# For a flat object these separators give the same text as ``indent``, much faster.
_INDENTED = json.JSONEncoder(separators=(",\n    ", ": "))


def _digest(key: tuple[Any, ...]) -> bytes:
    return hashlib.blake2b(repr(key).encode(), digest_size=16).digest()


class StagedReadings:
    """Every reading once, by series and then by time. ``add`` and ``finish`` are slow: call
    them in a thread, one at a time."""

    def __init__(self) -> None:
        self._db = sqlite3.connect("", isolation_level=None, check_same_thread=False)
        for statement in (
            "PRAGMA journal_mode = OFF",
            "PRAGMA temp_store = FILE",
            "PRAGMA cache_size = -8192",
            f"CREATE TABLE readings ({', '.join(FIELDS)}, packed, copy_of, same_as)",
            "BEGIN",
        ):
            self._db.execute(statement)
        self._count = 0

    def add(
        self,
        readings: Iterable[tuple[dict[str, Any], tuple[Any, ...], tuple[Any, ...]]],
        *,
        packed: bool,
    ) -> None:
        """Each reading comes with two keys. The first matches a copy from another unit with the
        unit's own packed reading, and is empty for a row that is no copy. The second matches a
        row with a packed reading, and is empty for a copy."""
        self._db.executemany(
            f"INSERT INTO readings VALUES ({', '.join('?' * (len(FIELDS) + 3))})",  # noqa: S608
            (
                (
                    *(row[field] for field in FIELDS),
                    packed,
                    _digest(copy_of) if copy_of else None,
                    _digest(same_as) if same_as else None,
                )
                for row, copy_of, same_as in readings
            ),
        )

    def finish(self) -> None:
        """Keep one of each reading: the unit's own packed one instead of a copy from another
        unit, and a row instead of the same reading in a packed day."""
        for statement in (
            "DELETE FROM readings WHERE NOT packed AND copy_of IN"
            " (SELECT copy_of FROM readings WHERE packed)",
            "DELETE FROM readings WHERE packed AND same_as IN"
            " (SELECT same_as FROM readings WHERE NOT packed AND same_as IS NOT NULL)",
            "CREATE INDEX by_series ON readings"
            " (member_id, metric_type, ifnull(custom_metric, ''), measured_at)",
            "COMMIT",
        ):
            self._db.execute(statement)
        (self._count,) = self._db.execute("SELECT count(*) FROM readings").fetchone()

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> Iterator[dict[str, Any]]:
        for row in self._db.execute(
            f"SELECT {', '.join(FIELDS)} FROM readings ORDER BY"  # noqa: S608
            " member_id, metric_type, ifnull(custom_metric, ''), measured_at, rowid"
        ):
            yield dict(zip(FIELDS, row, strict=True))

    def json(self) -> Iterator[bytes]:
        """``json.dumps(list(self), indent=2)`` in pieces of about 1 MiB."""
        parts, size, separator = ["["], 0, "\n  "
        for row in self:
            fields = _INDENTED.encode(row)[1:-1]
            text = f"{separator}{{\n    {fields}\n  }}"
            separator = ",\n  "
            parts.append(text)
            size += len(text)
            if size >= _JSON_BYTES:
                yield "".join(parts).encode()
                parts, size = [], 0
        parts.append("\n]" if self._count else "]")
        yield "".join(parts).encode()

    def close(self) -> None:
        self._db.close()


_WHERE = "data/measurements.json"
_READ_BYTES = 64 * 1024
# Far above a reading with the longest note.
_ROW_CHARACTERS = 1024 * 1024
_MAX_SERIES = 10_000
_BLANK = re.compile(r"[ \t\n\r]*")
_BROKEN_TEXT = re.compile("[\ud800-\udfff]")
_JSON = json.JSONDecoder()


class _NotAList(ValueError):
    pass


class _JsonRows:
    """The values of a JSON list, one at a time. Python's own decoder reads each, so they are
    what ``json.loads`` would give, and it stops at deep nesting instead of using up memory."""

    def __init__(self, source: IO[bytes], max_bytes: int) -> None:
        self._source = source
        self._left = max_bytes
        self._decoder = codecs.getincrementaldecoder("utf-8-sig")()
        self._text = ""
        self._at = 0

    def _more(self) -> bool:
        # A long row is decoded again after each piece, so the pieces grow with it.
        chunk = self._source.read(max(_READ_BYTES, len(self._text) - self._at))
        self._left -= len(chunk)
        if self._left < 0:
            raise ArchiveTooLarge()
        self._text = self._text[self._at :] + self._decoder.decode(chunk, final=not chunk)
        self._at = 0
        return bool(chunk)

    def _next(self) -> str:
        """Move to the next character that is not blank; empty at the end."""
        while True:
            self._at = _BLANK.match(self._text, self._at).end()  # type: ignore[union-attr]
            if self._at < len(self._text):
                return self._text[self._at]
            if not self._more():
                return ""

    def _value(self) -> Any:
        self._next()
        while True:
            try:
                value, self._at = _JSON.raw_decode(self._text, self._at)
                return value
            except ValueError:  # it may go on in the next piece
                if len(self._text) - self._at > _ROW_CHARACTERS or not self._more():
                    raise

    def __iter__(self) -> Iterator[Any]:
        if self._next() != "[":
            raise _NotAList(f"{_WHERE} is not a list")
        self._at += 1
        closing = self._next() == "]"
        while not closing:
            yield self._value()
            separator = self._next()
            if separator not in ("]", ","):
                raise ValueError("no separator")
            closing = separator == "]"
            self._at += not closing
        self._at += 1
        if self._next():
            raise ValueError("text after the list")


def _storable(field: str, value: Any) -> bool:
    if isinstance(value, str):
        longest = {"notes": _ROW_CHARACTERS, "custom_metric": 60}.get(field, 4000)
        return len(value) <= longest and not _BROKEN_TEXT.search(value)
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, int):
        return -(2**63) <= value < 2**63
    return value is None


class ImportedReadings:
    """The checked readings of an archive that is being imported, one JSON line each."""

    def __init__(self) -> None:
        self._file = tempfile.TemporaryFile()
        self._count = 0
        self.series_names: dict[str, set[str]] = {}  # custom series by the archive's person id

    def load(
        self, source: IO[bytes], *, member_ids: Set[str], max_bytes: int, max_rows: int
    ) -> None:
        """Keep the readings of ``member_ids``, the people of the archive.

        Slow: call it in a thread. A refusal names the row, never a value."""
        rows = iter(_JsonRows(source, max_bytes))
        number = series = 0
        while True:
            try:
                row = next(rows)
            except StopIteration:
                return
            except (ArchiveTooLarge, _NotAList):
                raise
            except (ValueError, RecursionError):
                raise ValueError(f"{_WHERE} can't be read after row {number}") from None
            number += 1
            if number > max_rows:
                raise ArchiveTooLarge()
            if not isinstance(row, dict):
                raise ValueError(f"{_WHERE}, row {number} is not an object")
            known = {field: row[field] for field in FIELDS if field in row}
            if not all(_storable(*item) for item in known.items()):
                raise ValueError(f"{_WHERE}, row {number} has a value that cannot be stored")
            person, name = known.get("member_id"), known.get("custom_metric")
            if person not in member_ids:
                continue
            if name:
                names = self.series_names.setdefault(person, set())
                series += name not in names
                if series > _MAX_SERIES:
                    raise ValueError(f"{_WHERE} has more than {_MAX_SERIES} custom series")
                names.add(name)
            self._count += 1
            self._file.write(json.dumps(known, ensure_ascii=False).encode() + b"\n")

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> Iterator[dict[str, Any]]:
        self._file.seek(0)
        for line in self._file:
            yield json.loads(line)

    def close(self) -> None:
        self._file.close()
