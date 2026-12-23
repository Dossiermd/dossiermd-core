"""The revision of a one-row-per-day entry (a cycle day, a journal day).

``updated_at`` is the revision. A whole-day replace names the one it read, so an old offline
capture or a stale tab is refused instead of erasing a newer day."""

from __future__ import annotations

import datetime

from app.models.base import Timestamps


def _utc(value: datetime.datetime) -> datetime.datetime:
    # SQLite hands back a naive UTC value; PostgreSQL an aware one.
    return value if value.tzinfo else value.replace(tzinfo=datetime.UTC)


def same_revision(stored: datetime.datetime | None, expected: datetime.datetime | None) -> bool:
    """None means "no saved day": it matches only when there is none, so a write that saw no day
    may create one but never replace one."""
    if stored is None or expected is None:
        return stored is expected
    return _utc(stored) == _utc(expected)


def stamp_revision(entry: Timestamps) -> None:
    """Stamp the new revision here, to the microsecond: SQLite's ``now()`` has whole seconds and
    PostgreSQL's is the transaction's start, so neither tells two quick writes apart.

    Call it after the last change to the row: opening the family cipher can flush, and a change
    flushed later would put the column's own ``now()`` over this stamp."""
    entry.updated_at = datetime.datetime.now(tz=datetime.UTC)
