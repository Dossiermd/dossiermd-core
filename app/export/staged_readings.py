"""The decrypted readings of one archive, kept in a private temporary file.

A family can hold millions of readings, so an export or import never has them all in memory.
SQLite removes the file's name when it opens it, so nothing is left behind when the process
dies, and it writes to disk only what does not fit its small cache.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator
from typing import IO, Any

import ijson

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
_ROW_BYTES = 4 * 1024 * 1024


class _Bounded:
    """The member's decompressed bytes for the JSON parser, counted as they come."""

    def __init__(self, source: IO[bytes], max_bytes: int) -> None:
        self._source = source
        self._left = max_bytes
        self._started = False
        self.since_row = 0

    def read(self, size: int = -1) -> bytes:
        if size == 0:  # ijson asks whether it gets text or bytes
            return b""
        chunk = self._source.read(_READ_BYTES)
        self._left -= len(chunk)
        self.since_row += len(chunk)
        if self._left < 0 or self.since_row > _ROW_BYTES:
            raise ArchiveTooLarge()
        if not self._started and (start := chunk.lstrip()):
            self._started = True
            if not start.startswith(b"["):
                raise ValueError(f"{_WHERE} is not a list")
        return chunk


class ImportedReadings:
    """The checked readings of an archive that is being imported, one JSON line each."""

    def __init__(self) -> None:
        self._file = tempfile.TemporaryFile()
        self._count = 0

    def load(self, source: IO[bytes], *, max_bytes: int, max_rows: int) -> None:
        """Slow: call it in a thread. A refusal names the row, never a value."""
        bounded = _Bounded(source, max_bytes)
        try:
            for row in ijson.items(bounded, "item", use_float=True, buf_size=_READ_BYTES):
                bounded.since_row = 0
                self._count += 1
                if self._count > max_rows:
                    raise ArchiveTooLarge()
                if not isinstance(row, dict):
                    raise ValueError(f"{_WHERE}, row {self._count} is not an object")
                known = {field: row[field] for field in FIELDS if field in row}
                if any(isinstance(value, (dict, list)) for value in known.values()):
                    raise ValueError(f"{_WHERE}, row {self._count} has a value of the wrong type")
                self._file.write(json.dumps(known).encode() + b"\n")
        except ijson.JSONError:
            raise ValueError(f"{_WHERE} can't be read after row {self._count}") from None

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> Iterator[dict[str, Any]]:
        self._file.seek(0)
        for line in self._file:
            yield json.loads(line)

    def close(self) -> None:
        self._file.close()
