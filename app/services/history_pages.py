"""Metadata-first keyset pages for decrypted histories.

Every history list reads ONE page: ``(date, id)`` newest first, ``LIMIT limit + 1`` over
Tier-0 columns only, the sentinel dropped before any ciphertext is selected, then the
retained rows' ciphertext lengths checked against the page byte budget. Only after that are
the retained rows loaded (and decrypted by the caller). Responses stay plain JSON arrays;
the continuation travels in ``X-Next-Cursor``.

The cursor is a NAVIGATION token, not an authority: it carries a digest of the list it
belongs to (route, path family, every filter) and the last ``(date, id)`` seen. The SQL
still enforces the path family and every filter on every page; a cursor from another list,
family or filter set is refused (422 ``invalid_history_cursor``) before any work.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
import json
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import HTTPException, Response, status
from sqlalchemy import func, literal, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.read_budgets import (
    HISTORY_PAGE_TOO_LARGE_MESSAGE,
    INVALID_HISTORY_CURSOR_MESSAGE,
)
from app.services.read_budgets import (
    HISTORY_CHILD_CAP,
    HISTORY_DEFAULT_LIMIT,
    HISTORY_MAX_LIMIT,
    HISTORY_PAGE_BYTE_CAP,
)

NEXT_CURSOR_HEADER = "X-Next-Cursor"
CURSOR_MAX_CHARS = 1_024
_CURSOR_VERSION = 1

DateKind = Literal["date", "datetime"]


@dataclass(frozen=True)
class HistoryScope:
    route: str
    family_id: uuid.UUID
    filters: tuple[tuple[str, str], ...] = ()

    def digest(self) -> str:
        raw = json.dumps(
            [self.route, str(self.family_id), sorted(self.filters)], separators=(",", ":")
        )
        return hashlib.sha256(raw.encode()).hexdigest()[:32]


def history_scope(route: str, family_id: uuid.UUID, **filters: object) -> HistoryScope:
    """Build a scope from every filter the request applied (``None`` values included, so a
    cursor from an unfiltered walk cannot continue a filtered one)."""
    return HistoryScope(
        route,
        family_id,
        tuple(sorted((k, "" if v is None else str(v)) for k, v in filters.items())),
    )


@dataclass(frozen=True)
class HistoryCursor:
    scope: HistoryScope
    date: str
    id: uuid.UUID


@dataclass(frozen=True)
class HistoryPage[T]:
    items: list[T]
    next_cursor: str | None


class HistoryReadError(HTTPException):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"code": code, "message": message},
            headers={"Cache-Control": "no-store"},
        )


def invalid_cursor() -> HistoryReadError:
    return HistoryReadError("invalid_history_cursor", INVALID_HISTORY_CURSOR_MESSAGE)


def page_too_large() -> HistoryReadError:
    return HistoryReadError("history_page_too_large", HISTORY_PAGE_TOO_LARGE_MESSAGE)


def encode_history_cursor(cursor: HistoryCursor) -> str:
    body = json.dumps(
        {"v": _CURSOR_VERSION, "s": cursor.scope.digest(), "d": cursor.date, "i": str(cursor.id)},
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")


def decode_history_cursor(token: str, scope: HistoryScope) -> HistoryCursor:
    if not token or len(token) > CURSOR_MAX_CHARS or not token.isascii():
        raise invalid_cursor()
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        data = json.loads(raw)
    except (binascii.Error, ValueError):
        raise invalid_cursor() from None
    if (
        not isinstance(data, dict)
        or set(data) != {"v", "s", "d", "i"}
        or data["v"] != _CURSOR_VERSION
        or data["s"] != scope.digest()
        or not isinstance(data["d"], str)
        or not isinstance(data["i"], str)
    ):
        raise invalid_cursor()
    try:
        cursor_id = uuid.UUID(data["i"])
    except ValueError:
        raise invalid_cursor() from None
    return HistoryCursor(scope, data["d"], cursor_id)


def _parse_date(value: str, kind: DateKind) -> datetime.date | datetime.datetime:
    try:
        if kind == "date":
            return datetime.date.fromisoformat(value)
        return datetime.datetime.fromisoformat(value)
    except ValueError:
        raise invalid_cursor() from None


def _date_text(value: Any) -> str:
    if isinstance(value, datetime.datetime | datetime.date):
        return value.isoformat()
    return str(value)


def check_limit(limit: int) -> int:
    # The Query bounds already refuse 0 and > 500; this keeps direct callers honest too.
    if not 1 <= limit <= HISTORY_MAX_LIMIT:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "limit out of range")
    return limit


#: Builds, for a page's parent ids, ``SELECT parent_id, count(child), sum(child bytes)
#: ... GROUP BY parent_id`` — a bounded aggregate (≤ 500 groups), nothing materialised.
ChildCost = Callable[[list[Any]], Any]


def child_cost(
    parent_fk: Any, child_id: Any, ciphertext: Sequence[Any] = (), *, join: Any = None
) -> ChildCost:
    """A ``ChildCost`` over one child table. ``parent_fk`` is the column holding the page
    parent's id (through ``join``, an extra joined table, for grandchildren)."""

    def build(ids: list[Any]) -> Any:
        size: Any = literal(0)
        for col in ciphertext:
            size = size + func.coalesce(func.length(col), 0)
        stmt = select(parent_fk, func.count(child_id), func.coalesce(func.sum(size), 0))
        if join is not None:
            stmt = stmt.select_from(child_id.class_).join(join)
        return stmt.where(parent_fk.in_(ids)).group_by(parent_fk)

    return build


async def read_history_page(
    session: AsyncSession,
    *,
    model: Any,
    where: Sequence[Any],
    date_key: Any,
    date_kind: DateKind,
    scope: HistoryScope,
    limit: int = HISTORY_DEFAULT_LIMIT,
    cursor: str | None = None,
    ciphertext: Iterable[Any] = (),
    children: Sequence[ChildCost] = (),
    options: Sequence[Any] = (),
) -> HistoryPage[Any]:
    """One page of ``model`` rows, newest ``(date_key, id)`` first.

    ``where`` MUST include the path-family predicate (and any readable-source filter).
    ``ciphertext`` names the parent's encrypted columns and ``children`` the child tables
    whose rows load with each parent. Their LENGTHS and counts are read first; the page then
    ENDS at the last parent that keeps it within 8 MiB and 10,000 child rows, and
    ``next_cursor`` continues from there — so a large ``limit`` simply yields a shorter page.
    Only a single parent that alone exceeds the budget refuses (``history_page_too_large``);
    the complete record stays available through export. ``options`` are loader options for
    the retained rows (a metadata-only list defers its ciphertext with raiseload)."""
    check_limit(limit)
    after = decode_history_cursor(cursor, scope) if cursor is not None else None
    id_col = model.id
    size: Any = literal(0)
    for col in ciphertext:
        size = size + func.coalesce(func.length(col), 0)
    meta = select(id_col, date_key, size).where(*where)
    if after is not None:
        meta = meta.where(
            tuple_(date_key, id_col)
            < tuple_(literal(_parse_date(after.date, date_kind), date_key.type), after.id)
        )
    meta = meta.order_by(date_key.desc(), id_col.desc()).limit(limit + 1)
    found = (await session.execute(meta)).all()
    more = len(found) > limit
    kept = list(found[:limit])  # the sentinel is dropped BEFORE any ciphertext is touched
    ids = [row[0] for row in kept]
    cost: dict[Any, list[int]] = {row[0]: [int(row[2] or 0), 0] for row in kept}
    if ids:
        for build in children:
            for parent_id, count, nbytes in (await session.execute(build(ids))).all():
                cost[parent_id][0] += int(nbytes or 0)
                cost[parent_id][1] += int(count or 0)
    fit = 0
    total_bytes = total_children = 0
    for row in kept:
        nbytes, nchildren = cost[row[0]]
        if (
            total_bytes + nbytes > HISTORY_PAGE_BYTE_CAP
            or total_children + nchildren > HISTORY_CHILD_CAP
        ):
            if fit == 0:
                raise page_too_large()  # this one parent alone is over the budget
            break
        total_bytes += nbytes
        total_children += nchildren
        fit += 1
    if fit < len(kept):
        kept = kept[:fit]
        more = True
    ids = [row[0] for row in kept]
    rows: list[Any] = []
    if ids:
        by_id = {
            row.id: row
            for row in (
                await session.execute(
                    select(model).options(*options).where(id_col.in_(ids), *where)
                )
            )
            .scalars()
            .all()
        }
        rows = [by_id[i] for i in ids if i in by_id]
    next_cursor = (
        encode_history_cursor(HistoryCursor(scope, _date_text(kept[-1][1]), kept[-1][0]))
        if more
        else None
    )
    return HistoryPage(rows, next_cursor)


def set_next_cursor(response: Response, page: HistoryPage[Any]) -> None:
    if page.next_cursor is not None:
        response.headers[NEXT_CURSOR_HEADER] = page.next_cursor


class DerivedHistoryTooLarge(RuntimeError):
    """A direct (non-paginated) clinical-history reader would exceed its row/byte ceiling."""


async def preflight_rows(
    session: AsyncSession,
    stmt: Any,
    *,
    model: Any,
    ciphertext: Sequence[Any],
    row_cap: int,
    byte_cap: int,
) -> list[Any]:
    """Load the rows ``stmt`` selects, but only after a metadata probe (ids + ciphertext
    LENGTHS, ``LIMIT row_cap + 1``) admits them; refuse with ``DerivedHistoryTooLarge`` on a
    sentinel or byte overrun without selecting any ciphertext. ``stmt`` must already carry
    every family/member/window/source predicate. Admitted rows are fetched in groups of at
    most 500 under the same predicates, in ``stmt``'s order; the set can only shrink."""
    lengths = [func.coalesce(func.length(col), 0) for col in ciphertext]
    probe = stmt.with_only_columns(model.id, *lengths, maintain_column_froms=True).limit(
        max(row_cap, 0) + 1
    )
    meta = (await session.execute(probe)).all()
    if len(meta) > row_cap or sum(sum(int(v or 0) for v in row[1:]) for row in meta) > byte_cap:
        raise DerivedHistoryTooLarge()
    ids = [row[0] for row in meta]
    out: list[Any] = []
    for i in range(0, len(ids), 500):
        group = ids[i : i + 500]
        by_id = {
            row.id: row
            for row in (await session.execute(stmt.where(model.id.in_(group)))).scalars().all()
        }
        out.extend(by_id[g] for g in group if g in by_id)
    return out
