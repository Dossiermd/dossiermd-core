"""Bounded catalogue typeahead.

The three reference catalogues (food, supplement/medication, exercise) can hold millions of
imported rows. Two rules keep one keystroke cheap:

* A query shorter than three characters (counted BEFORE case folding or escaping) searches
  bounded suggestions only: at most 128 of the family's own items and 128 curated
  ``source='seed'`` globals, each picked by its own limited subquery before ranking. No
  imported row (OFF/USDA/DSLD/…) is ever ranked for a short query.
* Every pattern is a literal: ``\\``, ``%`` and ``_`` are escaped and every LIKE passes
  ``escape="\\"``, so ``%`` searches for a percent sign instead of matching everything.

On PostgreSQL the catalogue statement runs inside a savepoint with a transaction-local
2 s ``statement_timeout``; a timeout becomes the typed 503 ``catalogue_busy`` and the
connection's previous timeout is restored, so the pooled transaction stays usable.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from sqlalchemy import ColumnElement, CompoundSelect, and_, select, text, union_all
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.read_budgets import CATALOGUE_BUSY_MESSAGE

CATALOGUE_FULL_SEARCH_MIN = 3
CATALOGUE_SUGGESTION_CANDIDATES = 128
CATALOGUE_STATEMENT_TIMEOUT_MS = 2_000
CATALOGUE_SCOPE_HEADER = "X-Catalogue-Scope"
CATALOGUE_BUSY_CODE: Literal["catalogue_busy"] = "catalogue_busy"
LIKE_ESCAPE = "\\"

CatalogueScope = Literal["suggestions", "full"]


class CatalogueBusy(RuntimeError):
    """The catalogue statement hit its timeout. Carries no query or driver text."""


def catalogue_is_short(query: str) -> bool:
    """True below three characters of the STRIPPED query, before folding or escaping."""
    return len(query.strip()) < CATALOGUE_FULL_SEARCH_MIN


def catalogue_scope(query: str) -> CatalogueScope:
    return "suggestions" if catalogue_is_short(query) else "full"


def literal_catalogue_query(query: str) -> tuple[str, str]:
    """Return ``(folded, like_body)``: the stripped lower-cased query, and the same text with
    ``\\`` escaped first, then ``%`` and ``_``, for use inside a LIKE pattern."""
    folded = query.strip().lower()
    body = (
        folded.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )
    return folded, body


def suggestion_candidate_ids(
    model: Any,
    family_id: Any,
    *predicates: ColumnElement[bool] | None,
) -> CompoundSelect[Any]:
    """Ids of at most 128 family items plus 128 curated ``source='seed'`` globals, each
    chosen by its own limited, stably ordered ``(name, id)`` subquery BEFORE any ranking.
    Imported rows can never enter: neither branch selects them."""
    filters = [p for p in predicates if p is not None]

    def part(scope: ColumnElement[bool]) -> Any:
        inner = (
            select(model.id)
            .where(scope, *filters)
            .order_by(model.name, model.id)
            .limit(CATALOGUE_SUGGESTION_CANDIDATES)
            .subquery()
        )
        return select(inner.c.id)

    return union_all(
        part(model.family_id == family_id),
        part(and_(model.family_id.is_(None), model.source == "seed")),
    )


def _is_statement_timeout(exc: DBAPIError) -> bool:
    for err in (exc.orig, getattr(exc.orig, "__cause__", None)):
        if err is None:
            continue
        code = getattr(err, "sqlstate", None) or getattr(err, "pgcode", None)
        if code == "57014":  # query_canceled (statement_timeout)
            return True
    return False


async def _set_timeout(session: AsyncSession, value: str) -> None:
    await session.execute(
        text("SELECT set_config('statement_timeout', :value, true)"), {"value": value}
    )


@asynccontextmanager
async def catalogue_statement_budget(session: AsyncSession) -> AsyncIterator[None]:
    """Run the catalogue statement(s) under a 2 s PostgreSQL timeout inside a savepoint.

    SQLite has no statement timeout; the same query branching runs without one (and claims
    no timeout evidence)."""
    if session.get_bind().dialect.name != "postgresql":
        yield
        return
    prior = str((await session.execute(text("SHOW statement_timeout"))).scalar_one())
    nested = await session.begin_nested()
    timed_out = cancelled = False
    try:
        await _set_timeout(session, f"{CATALOGUE_STATEMENT_TIMEOUT_MS}ms")
        yield
    except DBAPIError as exc:
        await nested.rollback()
        if not _is_statement_timeout(exc):
            raise
        timed_out = True
    except BaseException:
        cancelled = True
        # Cancellation or any other failure: undo the savepoint (which also undoes the
        # SET LOCAL) before propagating.
        # A cancelled driver call can leave the connection invalid; the caller's own
        # rollback then cleans up, and the original exception must not be masked.
        with contextlib.suppress(Exception):
            if nested.is_active:
                await nested.rollback()
        raise
    else:
        await nested.commit()
    finally:
        # A released savepoint keeps a SET LOCAL for the rest of the transaction; put the
        # caller's timeout back explicitly on every path that leaves the session usable.
        if not nested.is_active and session.in_transaction() and not cancelled:
            await _set_timeout(session, prior)
    if timed_out:
        raise CatalogueBusy()


def catalogue_busy_body() -> dict[str, Any]:
    return {"detail": {"code": CATALOGUE_BUSY_CODE, "message": CATALOGUE_BUSY_MESSAGE}}
