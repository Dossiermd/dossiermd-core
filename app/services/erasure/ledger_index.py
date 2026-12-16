"""The append-only erasure ledger index and its bounded verification.

External history (``ledger_index_store``) is the authority: an identity, immutable
sequence-addressed pages of complete canonical entries chained by SHA-256, and a head
moved forward only by compare-and-swap. The SQL tables are an installation-local cache
(``ErasureLedgerEntry``) plus a singleton checkpoint (``ErasureLedgerCheckpoint``); both are
excluded from backups and archives, so an old database can never certify itself.

Verification runs in passes that share ONE :class:`VerificationBudget` (2 s, 32 pages,
5,000 SQL rows, 8 MiB canonical bytes, 500-row sub-batches). Each pass:

1. **sync** — the cache follows the external head page by page (validating ledger id,
   sequence, previous hash and the head's hash), then probes one sequence past the head
   for a crashed writer's unpublished page and adopts it;
2. **compare** — walks the cache from the durable cursor in ``(sequence, offset)`` order,
   checking contiguity and digests, and compares each entry with its ``ErasureRequest``
   by primary key: identical advances, different is inconsistent history (fail closed),
   absent stops the walk (``missing``: the history must be replayed);
3. **complete** — synced to the head, cursor at the end, history revision unchanged.

A cache gap or corrupt cached row restarts the sync from page 1 (pages win). Budget
exhaustion is incomplete progress, never an error and never permission to serve.
Missing or unreadable history is never treated as empty, in any environment.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import hashlib
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

from sqlalchemy import delete, exists, func, select, text, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

import app.db as _db
from app.models.erasure import (
    ERASURE_SCOPES,
    STAYS_VALUES,
    ErasureLedgerCheckpoint,
    ErasureLedgerEntry,
    ErasureRequest,
    ErasureSideEffect,
)
from app.security.locks import ERASURE_INDEX_LOCK_KEY
from app.services.erasure.ledger_index_store import (
    STORE_CALL_SECONDS,
    LedgerHistoryIncomplete,
    LedgerIndexStore,
    LedgerIndexUnavailable,
    VersionedHead,
    ledger_index_store,
)

__all__ = [
    "LEDGER_VERIFICATION_SENTINEL",
    "IndexProgress",
    "LedgerHistoryIncomplete",
    "LedgerIndexUnavailable",
    "VerificationBudget",
    "append_index_entry",
    "ensure_initialized",
    "find_family_erasure",
    "index_status",
    "invalidate_verification",
    "iter_missing_history",
    "reset_for_rebuild",
    "run_ledger_verification_pass",
    "verify_until_settled",
]

INDEX_FORMAT = "dossiermd.erasure-index.v1"
PAGE_MAX_ENTRIES = 500
PAGE_MAX_BYTES = 1024 * 1024
APPEND_ATTEMPTS = 3
LEASE_WAIT_MS = 1000
STATEMENT_TIMEOUT_MS = 250
# A restore-time lookup or the recovery driver runs at most this many fresh-budget passes.
SETTLE_PASSES = 256
# The one-shot legacy conversion lists the old prefix with its own (longer) deadline.
CONVERSION_LIST_SECONDS = 30.0
# The fence's fixed sentinel generation key (no family has the nil UUID).
LEDGER_VERIFICATION_SENTINEL = uuid.UUID(int=0)
_CHECKPOINT_ID = 1
_FIELDS = (
    "request_id",
    "scope",
    "target_family_id",
    "target_member_id",
    "target_user_id",
    "accepted_at",
)


@dataclasses.dataclass
class VerificationBudget:
    """One monotonic deadline and fixed allowances shared by every phase of a pass.
    Helpers charge it; nothing resets it. ``clock`` is injectable for tests."""

    seconds: float = 2.0
    pages: int = 32
    rows: int = 5000
    canonical_bytes: int = 8 * 1024 * 1024
    batch: int = 500
    clock: Callable[[], float] = time.monotonic
    pages_read: int = 0
    rows_read: int = 0
    bytes_read: int = 0

    def __post_init__(self) -> None:
        self._deadline = self.clock() + self.seconds

    def remaining(self) -> float:
        return self._deadline - self.clock()

    def timed_out(self) -> bool:
        return self.remaining() <= 0

    def call_timeout(self) -> float:
        """A store/lock wait never outlives the pass, nor one second."""
        remaining = self.remaining()
        if remaining <= 0:
            raise _BudgetSpent()
        return min(STORE_CALL_SECONDS, remaining)

    def page_allowed(self) -> bool:
        return (
            not self.timed_out()
            and self.pages_read < self.pages
            and self.bytes_read + PAGE_MAX_BYTES <= self.canonical_bytes
        )

    def charge_page(self, data: bytes | None) -> None:
        self.pages_read += 1
        self.bytes_read += len(data or b"")

    def rows_left(self) -> int:
        return max(0, self.rows - self.rows_read)


class _BudgetSpent(Exception):
    """Internal: the pass deadline passed between steps (incomplete progress)."""


@dataclasses.dataclass(frozen=True)
class IndexProgress:
    complete: bool
    phase: str
    pages_read: int
    sql_rows_read: int
    canonical_bytes_read: int
    head_sequence: int
    continuation_pending: bool


# --- canonical forms ------------------------------------------------------------------


def _dumps(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _uuid_text(value: Any, *, required: bool) -> str | None:
    if value is None and not required:
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise LedgerHistoryIncomplete() from None


def _instant(value: Any) -> str:
    if isinstance(value, datetime.datetime):
        moment = value
    else:
        try:
            moment = datetime.datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            raise LedgerHistoryIncomplete() from None
    if moment.tzinfo is None:  # SQLite returns naive UTC
        moment = moment.replace(tzinfo=datetime.UTC)
    return moment.astimezone(datetime.UTC).isoformat()


def canonical_entry(raw: Any) -> dict[str, Any]:
    """The complete, validated, normalised ledger entry (ids, scope, acceptance, stays)."""
    if not isinstance(raw, dict):
        raise LedgerHistoryIncomplete()
    keys = set(raw)
    if not set(_FIELDS) <= keys or not keys <= {*_FIELDS, "stays"}:
        raise LedgerHistoryIncomplete()
    if raw["scope"] not in ERASURE_SCOPES:
        raise LedgerHistoryIncomplete()
    entry: dict[str, Any] = {
        "request_id": _uuid_text(raw["request_id"], required=True),
        "scope": raw["scope"],
        "target_family_id": _uuid_text(raw["target_family_id"], required=False),
        "target_member_id": _uuid_text(raw["target_member_id"], required=False),
        "target_user_id": _uuid_text(raw["target_user_id"], required=False),
        "accepted_at": _instant(raw["accepted_at"]),
    }
    if "stays" in raw:
        if raw["scope"] != "person" or raw["stays"] not in STAYS_VALUES:
            raise LedgerHistoryIncomplete()
        entry["stays"] = raw["stays"]
    return entry


def entry_bytes(entry: dict[str, Any]) -> bytes:
    return _dumps(entry)


def _request_entry(req: Any) -> dict[str, Any]:
    """The canonical entry of an ``ErasureRequest`` row (mirrors ``ledger.ledger_entry``)."""
    raw: dict[str, Any] = {
        "request_id": req.id,
        "scope": req.scope,
        "target_family_id": req.target_family_id,
        "target_member_id": req.target_member_id,
        "target_user_id": req.target_user_id,
        "accepted_at": req.accepted_at,
    }
    options = req.options or {}
    if req.scope == "person" and "stays" in options:
        raw["stays"] = options["stays"]
    return canonical_entry(raw)


def _row_entry(row: ErasureLedgerEntry) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "request_id": str(row.request_id),
        "scope": row.scope,
        "target_family_id": None if row.target_family_id is None else str(row.target_family_id),
        "target_member_id": None if row.target_member_id is None else str(row.target_member_id),
        "target_user_id": None if row.target_user_id is None else str(row.target_user_id),
        "accepted_at": row.accepted_at,
    }
    if row.stays is not None:
        entry["stays"] = row.stays
    return entry


def _identity_bytes(ledger_id: uuid.UUID) -> bytes:
    return _dumps({"format": INDEX_FORMAT, "ledger_id": str(ledger_id)})


def _parse_identity(data: bytes) -> uuid.UUID:
    try:
        value = json.loads(data)
        ledger_id = uuid.UUID(value["ledger_id"])
    except (ValueError, TypeError, KeyError):
        raise LedgerHistoryIncomplete() from None
    if value.get("format") != INDEX_FORMAT or _identity_bytes(ledger_id) != data:
        raise LedgerHistoryIncomplete()
    return ledger_id


def _genesis_hash(ledger_id: uuid.UUID) -> str:
    return _sha(_identity_bytes(ledger_id))


def _head_bytes(ledger_id: uuid.UUID, sequence: int, digest: str) -> bytes:
    return _dumps({"ledger_id": str(ledger_id), "sequence": sequence, "hash": digest})


@dataclasses.dataclass(frozen=True)
class _Head:
    ledger_id: uuid.UUID
    sequence: int
    hash: str
    token: str


def _parse_head(head: VersionedHead) -> _Head:
    try:
        value = json.loads(head.data)
        parsed = _Head(
            uuid.UUID(value["ledger_id"]), int(value["sequence"]), value["hash"], head.token
        )
    except (ValueError, TypeError, KeyError):
        raise LedgerHistoryIncomplete() from None
    if (
        parsed.sequence < 0
        or _head_bytes(parsed.ledger_id, parsed.sequence, parsed.hash) != head.data
    ):
        raise LedgerHistoryIncomplete()
    return parsed


def page_bytes(
    ledger_id: uuid.UUID, sequence: int, prev_hash: str, entries: list[dict[str, Any]]
) -> bytes:
    return _dumps(
        {
            "format": INDEX_FORMAT,
            "ledger_id": str(ledger_id),
            "sequence": sequence,
            "prev_hash": prev_hash,
            "entries": entries,
        }
    )


def _parse_page(
    data: bytes, *, ledger_id: uuid.UUID, sequence: int, prev_hash: str
) -> list[dict[str, Any]]:
    if len(data) > PAGE_MAX_BYTES:
        raise LedgerHistoryIncomplete()
    try:
        value = json.loads(data)
        raw_entries = value["entries"]
    except (ValueError, TypeError, KeyError):
        raise LedgerHistoryIncomplete() from None
    if not isinstance(raw_entries, list) or not 1 <= len(raw_entries) <= PAGE_MAX_ENTRIES:
        raise LedgerHistoryIncomplete()
    entries = [canonical_entry(e) for e in raw_entries]
    if len({e["request_id"] for e in entries}) != len(entries):
        raise LedgerHistoryIncomplete()
    # The exact canonical bytes: wrong ledger, sequence, chain or any extra field fails.
    if page_bytes(ledger_id, sequence, prev_hash, entries) != data:
        raise LedgerHistoryIncomplete()
    return entries


def _chunk_pages(entries: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    pages: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 256  # envelope allowance
    for entry in entries:
        length = len(entry_bytes(entry)) + 1
        if current and (len(current) >= PAGE_MAX_ENTRIES or size + length > PAGE_MAX_BYTES):
            pages.append(current)
            current, size = [], 256
        current.append(entry)
        size += length
    if current:
        pages.append(current)
    return pages


# --- SQL helpers -----------------------------------------------------------------------


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


async def _is_pg(session: AsyncSession) -> bool:
    connection = await session.connection()
    return connection.dialect.name == "postgresql"


def _lease_wait_ms(budget: VerificationBudget) -> int:
    """The writer-lease wait: ``LEASE_WAIT_MS``, never past the budget's own deadline."""
    wait = min(LEASE_WAIT_MS, int(budget.remaining() * 1000))
    if wait < 1:
        raise _BudgetSpent()
    return wait


async def _acquire_lease(
    session: AsyncSession, *, statement_timeout: bool, budget: VerificationBudget
) -> None:
    """The transaction-scoped writer lease (PostgreSQL; a no-op on SQLite). The session's
    connection checkout and the lock wait are both capped by the budget's remaining time;
    a wait cut short by the budget is incomplete progress, a refusal within it unavailable."""
    remaining = budget.remaining()
    if remaining <= 0:
        raise _BudgetSpent()
    try:
        async with asyncio.timeout(remaining):
            postgres = await _is_pg(session)
    except TimeoutError:
        raise _BudgetSpent() if budget.timed_out() else LedgerIndexUnavailable() from None
    if not postgres:
        return
    wait = _lease_wait_ms(budget)
    try:
        previous = await session.scalar(text("SELECT current_setting('lock_timeout')"))
        await session.execute(
            text("SELECT set_config('lock_timeout', :value, true)"),
            {"value": f"{wait}ms"},
        )
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:namespace, :resource)"),
            {"namespace": ERASURE_INDEX_LOCK_KEY[0], "resource": ERASURE_INDEX_LOCK_KEY[1]},
        )
        await session.execute(
            text("SELECT set_config('lock_timeout', :value, true)"), {"value": str(previous)}
        )
        if statement_timeout:
            await session.execute(
                text("SELECT set_config('statement_timeout', :value, true)"),
                {"value": f"{STATEMENT_TIMEOUT_MS}ms"},
            )
    except SQLAlchemyError:
        if wait < LEASE_WAIT_MS:
            raise _BudgetSpent() from None
        raise LedgerIndexUnavailable() from None


async def _load_checkpoint(session: AsyncSession, *, lock: bool) -> ErasureLedgerCheckpoint | None:
    query = select(ErasureLedgerCheckpoint).where(ErasureLedgerCheckpoint.id == _CHECKPOINT_ID)
    if lock:
        query = query.with_for_update()
    query = query.execution_options(populate_existing=True)
    return (await session.execute(query)).scalar_one_or_none()


def _new_checkpoint(ledger_id: uuid.UUID, phase: str) -> ErasureLedgerCheckpoint:
    return ErasureLedgerCheckpoint(
        id=_CHECKPOINT_ID,
        ledger_id=ledger_id,
        synced_sequence=0,
        synced_hash=_genesis_hash(ledger_id),
        synced_count=0,
        synced_last_entries=0,
        anchor_sequence=0,
        anchor_hash=None,
        verify_sequence=0,
        verify_offset=0,
        verify_page_entries=0,
        verified_count=0,
        verified_revision=0,
        history_revision=0,
        phase=phase,
        updated_at=_now(),
    )


def _reset_cursor(cp: ErasureLedgerCheckpoint) -> None:
    cp.verify_sequence = cp.verify_offset = cp.verify_page_entries = 0
    cp.verified_count = 0


def _anchor(cp: ErasureLedgerCheckpoint) -> tuple[int, str | None]:
    """The highest page this installation ever synced (sequence, page hash)."""
    if cp.synced_sequence >= cp.anchor_sequence:
        return cp.synced_sequence, cp.synced_hash
    return cp.anchor_sequence, cp.anchor_hash


def _reset_sync(cp: ErasureLedgerCheckpoint) -> None:
    """Re-sync from page 1 KEEPING the anchor: the re-sync must reach the same page with
    the same hash, or the store was rolled back (``_sync_step`` refuses)."""
    cp.anchor_sequence, cp.anchor_hash = _anchor(cp)
    cp.synced_sequence = cp.synced_count = cp.synced_last_entries = 0
    cp.synced_hash = _genesis_hash(cp.ledger_id)
    _reset_cursor(cp)
    cp.phase = "sync"
    cp.updated_at = _now()


async def _read_head(store: LedgerIndexStore, budget: VerificationBudget) -> _Head:
    head = await store.read_head(timeout=budget.call_timeout())
    if head is None:
        raise LedgerHistoryIncomplete()
    return _parse_head(head)


# --- initialization (one-shot legacy conversion / rebuild) -----------------------------


async def ensure_initialized(
    session: AsyncSession,
    *,
    store: LedgerIndexStore,
    budget: VerificationBudget,
    initialize: bool = False,
) -> ErasureLedgerCheckpoint:
    """The checkpoint, creating it once. Caller holds the lease and commits.

    - checkpoint present: the external identity must exist and match (never re-initialise);
    - no checkpoint, identity present (database restored/rebuilt): rebuild the cache from
      pages 1..head in later sync steps;
    - neither: one-shot conversion of every legacy ``erasure-ledger/*.json`` object and every
      ``ErasureRequest`` row into pages (one pass, not resumable).
      Lazily only when the database holds no request the store should already hold (see
      ``_mirrored_history_exists``), or legacy objects exist (an upgraded installation); an
      empty store beside such requests is lost history, never a fresh start — only
      ``initialize`` (``erasure-ledger-index --initialize``) adopts it.
    """
    cp = await _load_checkpoint(session, lock=True)
    identity = await store.read_identity(timeout=budget.call_timeout())
    if cp is not None:
        if identity is None or _parse_identity(identity) != cp.ledger_id:
            raise LedgerHistoryIncomplete()
        return cp
    if identity is not None:
        ledger_id = _parse_identity(identity)
        if await store.read_head(timeout=budget.call_timeout()) is None:
            # Initialization stopped before its genesis head: only an empty chain resumes.
            if await store.read_page(1, timeout=budget.call_timeout()) is not None:
                raise LedgerHistoryIncomplete()
            return await _convert(session, store, ledger_id)
        cp = _new_checkpoint(ledger_id, "sync")
        session.add(cp)
        await session.flush()
        return cp
    # No identity: anything else under the index prefix is stray history, never "empty".
    if await store.read_head(timeout=budget.call_timeout()) is not None:
        raise LedgerHistoryIncomplete()
    if await store.read_page(1, timeout=budget.call_timeout()) is not None:
        raise LedgerHistoryIncomplete()
    if not initialize and await _mirrored_history_exists(session):
        legacy = await store.legacy_page(None, 1, timeout=budget.call_timeout())
        if not legacy.refs:
            raise LedgerHistoryIncomplete()  # operator: erasure-ledger-index --initialize
    ledger_id = uuid.uuid4()
    if not await store.create_identity(_identity_bytes(ledger_id), timeout=budget.call_timeout()):
        raise LedgerIndexUnavailable()  # a concurrent initializer won; retry next pass
    return await _convert(session, store, ledger_id)


async def _mirrored_history_exists(session: AsyncSession) -> bool:
    """Any request the store should already hold: one with no ledger-mirror effect still
    pending (its mirror ran, or the request never queued one). A request whose mirror is
    still queued proves nothing about the store, so an empty store beside it is a fresh
    installation, not lost history."""
    pending_mirror = (
        select(ErasureSideEffect.id)
        .where(
            ErasureSideEffect.request_id == ErasureRequest.id,
            ErasureSideEffect.kind == "ledger_mirror",
            ErasureSideEffect.completed_at.is_(None),
        )
        .exists()
    )
    mirrored = select(ErasureRequest.id).where(~pending_mirror).exists()
    return bool(await session.scalar(select(mirrored)))


async def _convert(
    session: AsyncSession, store: LedgerIndexStore, ledger_id: uuid.UUID
) -> ErasureLedgerCheckpoint:
    genesis = _genesis_hash(ledger_id)
    head = await store.read_head()
    if head is None:
        if not await store.compare_exchange_head(None, _head_bytes(ledger_id, 0, genesis)):
            raise LedgerIndexUnavailable()
        head = await store.read_head()
    if head is None:
        raise LedgerIndexUnavailable()
    parsed = _parse_head(head)
    if parsed.ledger_id != ledger_id or parsed.sequence != 0 or parsed.hash != genesis:
        raise LedgerHistoryIncomplete()
    entries: dict[str, dict[str, Any]] = {}

    def merge(entry: dict[str, Any]) -> None:
        known = entries.get(entry["request_id"])
        if known is not None and known != entry:
            raise LedgerHistoryIncomplete()  # the two copies disagree: operator repair
        entries[entry["request_id"]] = entry

    after: str | None = None
    while True:
        refs = await store.legacy_page(after, PAGE_MAX_ENTRIES, timeout=CONVERSION_LIST_SECONDS)
        for ref in refs.refs:
            try:
                raw = json.loads(await store.read_legacy(ref))
            except ValueError:
                raise LedgerHistoryIncomplete() from None
            merge(canonical_entry(raw))
        if refs.next_cursor is None:
            break
        after = refs.next_cursor
    last: uuid.UUID | None = None
    in_database: set[str] = set()
    while True:
        query = select(ErasureRequest).order_by(ErasureRequest.id).limit(PAGE_MAX_ENTRIES)
        if last is not None:
            query = query.where(ErasureRequest.id > last)
        batch = list(await session.scalars(query))
        if not batch:
            break
        for req in batch:
            merge(_request_entry(req))
            in_database.add(str(req.id))
        last = batch[-1].id
    ordered = sorted(entries.values(), key=lambda e: (e["accepted_at"], e["request_id"]))
    cp = _new_checkpoint(ledger_id, "compare")
    # Every entry that came from a request row was just compared with it (``merge``); only
    # legacy-only entries can be missing history, and those leave the walk to find them.
    verified_here = not (set(entries) - in_database)
    prev = genesis
    for sequence, chunk in enumerate(_chunk_pages(ordered), start=1):
        data = page_bytes(ledger_id, sequence, prev, chunk)
        if not await store.put_page_if_absent(sequence, data):
            if await store.read_page(sequence) != data:
                raise LedgerHistoryIncomplete()
        prev = _sha(data)
        _add_rows(session, sequence, prev, chunk)
        cp.synced_sequence, cp.synced_hash = sequence, prev
        cp.synced_count += len(chunk)
        cp.synced_last_entries = len(chunk)
    if cp.synced_sequence:
        new_head = _head_bytes(ledger_id, cp.synced_sequence, cp.synced_hash)
        if not await store.compare_exchange_head(parsed.token, new_head):
            raise LedgerIndexUnavailable()
    if verified_here:
        cp.verify_sequence = cp.synced_sequence
        cp.verify_offset = max(0, cp.synced_last_entries - 1)
        cp.verify_page_entries = cp.synced_last_entries
        cp.verified_count = cp.synced_count
        cp.phase = "complete"
    session.add(cp)
    await session.flush()
    return cp


def _add_rows(
    session: AsyncSession,
    sequence: int,
    page_hash: str,
    entries: list[dict[str, Any]],
    *,
    skip: frozenset[uuid.UUID] | set[uuid.UUID] = frozenset(),
) -> None:
    """Cache rows for one whole page; offsets and page size are always the page's own."""
    for offset, entry in enumerate(entries):
        if uuid.UUID(entry["request_id"]) in skip:
            continue
        session.add(
            ErasureLedgerEntry(
                request_id=uuid.UUID(entry["request_id"]),
                sequence=sequence,
                entry_offset=offset,
                page_entries=len(entries),
                page_hash=page_hash,
                scope=entry["scope"],
                target_family_id=_opt_uuid(entry["target_family_id"]),
                target_member_id=_opt_uuid(entry["target_member_id"]),
                target_user_id=_opt_uuid(entry["target_user_id"]),
                accepted_at=entry["accepted_at"],
                stays=entry.get("stays"),
                entry_digest=_sha(entry_bytes(entry)),
            )
        )


def _opt_uuid(value: str | None) -> uuid.UUID | None:
    return None if value is None else uuid.UUID(value)


# --- sync -------------------------------------------------------------------------------


async def _cache_page(
    session: AsyncSession,
    cp: ErasureLedgerCheckpoint,
    sequence: int,
    data: bytes,
    entries: list[dict[str, Any]],
    budget: VerificationBudget,
) -> None:
    """Make the cache hold exactly this authenticated page, then advance the sync state."""
    page_hash = _sha(data)
    ids = [uuid.UUID(e["request_id"]) for e in entries]
    existing = list(
        await session.scalars(
            select(ErasureLedgerEntry).where(
                (ErasureLedgerEntry.request_id.in_(ids)) | (ErasureLedgerEntry.sequence == sequence)
            )
        )
    )
    budget.rows_read += len(existing) + len(entries)
    wanted = {
        uuid.UUID(e["request_id"]): (offset, _sha(entry_bytes(e)))
        for offset, e in enumerate(entries)
    }
    keep: set[uuid.UUID] = set()
    stale: list[uuid.UUID] = []
    for row in existing:
        target = wanted.get(row.request_id)
        if (
            target is not None
            and row.sequence == sequence
            and row.entry_offset == target[0]
            and row.page_entries == len(entries)
            and row.page_hash == page_hash
            and row.entry_digest == target[1]
            and _sha(entry_bytes(_row_entry(row))) == target[1]
        ):
            keep.add(row.request_id)
        elif target is not None and row.sequence < sequence:
            raise LedgerHistoryIncomplete()  # one request recorded twice in the chain
        else:
            stale.append(row.request_id)
    if stale:
        await session.execute(
            delete(ErasureLedgerEntry).where(ErasureLedgerEntry.request_id.in_(stale))
        )
        await session.flush()
    _add_rows(session, sequence, page_hash, entries, skip=keep)
    cp.synced_sequence, cp.synced_hash = sequence, page_hash
    cp.synced_count += len(entries)
    cp.synced_last_entries = len(entries)
    cp.updated_at = _now()
    await session.flush()


async def _sync_step(
    session: AsyncSession,
    store: LedgerIndexStore,
    cp: ErasureLedgerCheckpoint,
    budget: VerificationBudget,
) -> _Head | None:
    """Follow the head for one sub-batch. Returns the head once caught up (no unpublished
    page past it), or None when this step's batch or the budget ran out."""
    head = await _read_head(store, budget)
    anchor_sequence, anchor_hash = _anchor(cp)
    if head.ledger_id != cp.ledger_id or head.sequence < anchor_sequence:
        raise LedgerHistoryIncomplete()  # foreign ledger or a head rolled back
    if head.sequence == cp.synced_sequence and head.hash != cp.synced_hash:
        raise LedgerHistoryIncomplete()
    step_rows = 0
    while step_rows < budget.batch:
        if not budget.page_allowed():
            return None
        if cp.synced_sequence < head.sequence:
            sequence = cp.synced_sequence + 1
            data = await store.read_page(sequence, timeout=budget.call_timeout())
            budget.charge_page(data)
            if data is None:
                raise LedgerHistoryIncomplete()  # a page below the head is missing
            entries = _parse_page(
                data, ledger_id=cp.ledger_id, sequence=sequence, prev_hash=cp.synced_hash
            )
            if sequence == head.sequence and _sha(data) != head.hash:
                raise LedgerHistoryIncomplete()
            if sequence == anchor_sequence and _sha(data) != anchor_hash:
                raise LedgerHistoryIncomplete()  # the history up to the anchor was rewritten
            await _cache_page(session, cp, sequence, data, entries, budget)
            step_rows += len(entries)
            continue
        # Caught up: a crashed writer may have created head+1 without moving the head.
        sequence = head.sequence + 1
        data = await store.read_page(sequence, timeout=budget.call_timeout())
        budget.charge_page(data)
        if data is None:
            return head
        entries = _parse_page(data, ledger_id=cp.ledger_id, sequence=sequence, prev_hash=head.hash)
        new_head = _head_bytes(cp.ledger_id, sequence, _sha(data))
        await store.compare_exchange_head(head.token, new_head, timeout=budget.call_timeout())
        head = await _read_head(store, budget)  # adopted by us or by its writer
        if head.ledger_id != cp.ledger_id:
            raise LedgerHistoryIncomplete()
        if head.sequence < sequence:
            raise LedgerIndexUnavailable()  # the head could not be moved: retry later
    return None


# --- compare ----------------------------------------------------------------------------


def _next_position(cp: ErasureLedgerCheckpoint) -> tuple[int, int]:
    if cp.verify_sequence == 0:
        return (1, 0)
    if cp.verify_offset + 1 < cp.verify_page_entries:
        return (cp.verify_sequence, cp.verify_offset + 1)
    return (cp.verify_sequence + 1, 0)


def _at_end(cp: ErasureLedgerCheckpoint) -> bool:
    if cp.synced_sequence == 0:
        return cp.verify_sequence == 0 and cp.verified_count == 0 and cp.synced_count == 0
    return (cp.verify_sequence, cp.verify_offset) == (
        cp.synced_sequence,
        cp.synced_last_entries - 1,
    ) and cp.verified_count == cp.synced_count


async def _compare_step(
    session: AsyncSession, cp: ErasureLedgerCheckpoint, budget: VerificationBudget
) -> str:
    """One sub-batch of the walk: ``complete`` | ``missing`` | ``more`` | ``budget`` |
    ``rebuild`` (a cache gap or corrupt row: the sync restarts at page 1)."""
    if cp.history_revision != cp.verified_revision:
        _reset_cursor(cp)
        cp.verified_revision = cp.history_revision
    window = min(budget.batch, budget.rows_left() // 2)
    if window <= 0 or budget.timed_out():
        return "budget"
    rows = list(
        await session.scalars(
            select(ErasureLedgerEntry)
            .where(
                tuple_(ErasureLedgerEntry.sequence, ErasureLedgerEntry.entry_offset)
                > tuple_(cp.verify_sequence, cp.verify_offset)
            )
            .order_by(ErasureLedgerEntry.sequence, ErasureLedgerEntry.entry_offset)
            .limit(window)
        )
    )
    budget.rows_read += len(rows)
    if not rows:
        if not _at_end(cp) or not await _cache_tail_matches(session, cp):
            _reset_sync(cp)
            return "rebuild"
        cp.phase = "complete"
        cp.updated_at = _now()
        return "complete"
    if rows[-1].sequence > cp.synced_sequence:
        # Rows past the authenticated head: the external history was rolled back below
        # what this cache holds. Never delete them (that would launder the rollback).
        raise LedgerHistoryIncomplete()
    requests = {
        req.id: req
        for req in await session.scalars(
            select(ErasureRequest).where(ErasureRequest.id.in_([r.request_id for r in rows]))
        )
    }
    budget.rows_read += len(requests)
    cp.phase = "compare"
    for row in rows:
        position = (row.sequence, row.entry_offset)
        if position != _next_position(cp) or (
            row.entry_offset > 0 and row.page_entries != cp.verify_page_entries
        ):
            _reset_sync(cp)
            return "rebuild"
        entry = _row_entry(row)
        data = entry_bytes(entry)
        if _sha(data) != row.entry_digest:
            _reset_sync(cp)
            return "rebuild"
        budget.bytes_read += len(data)
        req = requests.get(row.request_id)
        if req is None:
            cp.phase = "missing"
            cp.updated_at = _now()
            return "missing"
        if _request_entry(req) != entry:
            raise LedgerHistoryIncomplete()  # recorded choices never silently overwritten
        cp.verify_sequence, cp.verify_offset = position
        cp.verify_page_entries = row.page_entries
        cp.verified_count += 1
    cp.updated_at = _now()
    return "more"


# --- the pass -----------------------------------------------------------------------------


async def run_ledger_verification_pass(
    session_factory: Any = None,
    *,
    budget: VerificationBudget | None = None,
    store: LedgerIndexStore | None = None,
    initialize: bool = False,
) -> IndexProgress:
    """At most one budget of sync + compare work in short committed steps.
    ``initialize`` is the operator's explicit adoption (see :func:`ensure_initialized`)."""
    factory = session_factory if session_factory is not None else _db.SessionLocal
    budget = budget if budget is not None else VerificationBudget()
    store = store if store is not None else ledger_index_store()
    phase, head_sequence, complete = "sync", 0, False
    synced = False
    first = True
    try:
        while not budget.timed_out():
            async with factory() as session:
                await _acquire_lease(session, statement_timeout=True, budget=budget)
                if first:
                    cp = await ensure_initialized(
                        session, store=store, budget=budget, initialize=initialize
                    )
                    first = False
                else:
                    loaded = await _load_checkpoint(session, lock=True)
                    if loaded is None:
                        raise LedgerHistoryIncomplete()  # deleted mid-pass
                    cp = loaded
                if not synced or cp.phase == "sync":
                    head = await _sync_step(session, store, cp, budget)
                    head_sequence = cp.synced_sequence
                    if head is not None and cp.phase == "sync":
                        cp.phase = "compare"
                    phase = cp.phase if head is not None else "sync"
                    await session.commit()
                    if head is None:
                        if not budget.page_allowed():
                            break
                        continue
                    synced = True
                    continue
                outcome = await _compare_step(session, cp, budget)
                phase = cp.phase
                await session.commit()
                if outcome == "complete":
                    complete = True
                    break
                if outcome in ("missing", "budget"):
                    break
                if outcome == "rebuild":
                    synced = False
    except _BudgetSpent:
        pass
    except SQLAlchemyError:
        raise LedgerIndexUnavailable() from None
    return IndexProgress(
        complete=complete,
        phase="complete" if complete else phase,
        pages_read=budget.pages_read,
        sql_rows_read=budget.rows_read,
        canonical_bytes_read=budget.bytes_read,
        head_sequence=head_sequence,
        continuation_pending=not complete,
    )


async def verify_until_settled(
    *, max_passes: int = SETTLE_PASSES, session_factory: Any = None, initialize: bool = False
) -> IndexProgress:
    """Fresh-budget passes until the index is complete or a replay is needed (``missing``).
    Bounded by ``max_passes``; each pass is itself bounded."""
    progress = await run_ledger_verification_pass(session_factory, initialize=initialize)
    for _ in range(max_passes - 1):
        if progress.complete or progress.phase == "missing":
            break
        progress = await run_ledger_verification_pass(session_factory, initialize=initialize)
    return progress


# --- append -----------------------------------------------------------------------------


async def append_index_entry(
    session: AsyncSession, entry: dict[str, Any], *, store: LedgerIndexStore | None = None
) -> None:
    """Publish one accepted request in the index (idempotent), inside the caller's
    transaction: the writer lease, then a savepoint so a failure leaves no cache change.
    Never overwrites a page; a lost head CAS retries (at most three times) and then fails,
    so the durable outbox retries later."""
    entry = canonical_entry(entry)
    store = store if store is not None else ledger_index_store()
    budget = VerificationBudget()
    try:
        await _acquire_lease(session, statement_timeout=False, budget=budget)
        async with session.begin_nested():
            cp = await ensure_initialized(session, store=store, budget=budget)
            request_id = uuid.UUID(entry["request_id"])
            for _ in range(APPEND_ATTEMPTS):
                head: _Head | None = None
                while head is None:
                    if budget.timed_out() or not budget.page_allowed():
                        raise LedgerIndexUnavailable()  # too far behind; the outbox retries
                    head = await _sync_step(session, store, cp, budget)
                with session.no_autoflush:
                    cached = await session.get(ErasureLedgerEntry, request_id)
                if cached is not None:
                    if _row_entry(cached) != entry:
                        raise LedgerHistoryIncomplete()
                    return
                sequence = cp.synced_sequence + 1
                data = page_bytes(cp.ledger_id, sequence, cp.synced_hash, [entry])
                if not await store.put_page_if_absent(
                    sequence, data, timeout=budget.call_timeout()
                ):
                    continue  # another writer's page: the next sync adopts it
                new_head = _head_bytes(cp.ledger_id, sequence, _sha(data))
                if not await store.compare_exchange_head(
                    head.token, new_head, timeout=budget.call_timeout()
                ):
                    continue  # the head moved (maybe adopting our page): resync
                await _cache_page(session, cp, sequence, data, [entry], budget)
                return
            raise LedgerIndexUnavailable()
    except _BudgetSpent:
        raise LedgerIndexUnavailable() from None


# --- lookups for restore and replay -------------------------------------------------------


async def _cache_tail_matches(session: AsyncSession, cp: ErasureLedgerCheckpoint) -> bool:
    """The last cached (sequence, offset) is exactly the synced head's last entry: an
    emptied or truncated cache never looks complete, whatever its checkpoint says."""
    last = (
        await session.execute(
            select(ErasureLedgerEntry.sequence, ErasureLedgerEntry.entry_offset)
            .order_by(ErasureLedgerEntry.sequence.desc(), ErasureLedgerEntry.entry_offset.desc())
            .limit(1)
        )
    ).first()
    if cp.synced_sequence == 0:
        return last is None
    return last is not None and tuple(last) == (cp.synced_sequence, cp.synced_last_entries - 1)


async def _cache_count_matches(session: AsyncSession, cp: ErasureLedgerCheckpoint) -> bool:
    """Every synced entry is still cached: a MIDDLE row deleted with the revision triggers
    disabled keeps the tail and the revision, but not the count. Restore-time lookups only
    (one index-only COUNT); verification passes never run it."""
    cached = await session.scalar(select(func.count()).select_from(ErasureLedgerEntry))
    return int(cached or 0) == cp.synced_count


def _current(cp: ErasureLedgerCheckpoint | None, head: _Head) -> bool:
    return (
        cp is not None
        and cp.phase == "complete"
        and cp.verified_revision == cp.history_revision
        and cp.ledger_id == head.ledger_id
        and cp.synced_sequence == head.sequence
        and cp.synced_hash == head.hash
    )


async def _cached_family_erasure(
    session: AsyncSession, family_id: uuid.UUID
) -> dict[str, Any] | None:
    row = (
        await session.scalars(
            select(ErasureLedgerEntry)
            .where(
                ErasureLedgerEntry.scope == "family",
                ErasureLedgerEntry.target_family_id == family_id,
            )
            .limit(1)
        )
    ).first()
    return None if row is None else _row_entry(row)


async def find_family_erasure(session: AsyncSession, family_id: uuid.UUID) -> dict[str, Any] | None:
    """The recorded family erasure, from the indexed cache. READ-ONLY: it never writes,
    initialises or commits (it runs inside the caller's restore transaction).

    A hit is always trusted. An absence is trusted only when verification is complete and
    current against the external head, or — for an installation that never indexed — when
    nothing external exists (no identity, head, page or legacy object), so the database's
    own request rows ARE the whole history.
    Anything else raises :class:`LedgerIndexUnavailable`: run a verification pass first
    (startup, ``reapply-erasures`` or ``erasure-ledger-index --initialize``).
    """
    found = await _cached_family_erasure(session, family_id)
    if found is not None:
        return found
    store = ledger_index_store()
    cp = await _load_checkpoint(session, lock=False)
    raw_head = await store.read_head()
    if raw_head is not None:
        if (
            cp is not None
            and _current(cp, _parse_head(raw_head))
            and await _cache_tail_matches(session, cp)
            and await _cache_count_matches(session, cp)
        ):
            return None
        raise LedgerIndexUnavailable()
    if cp is not None:
        raise LedgerHistoryIncomplete()  # an initialised index lost its head
    if await store.read_identity() is not None or await store.read_page(1) is not None:
        raise LedgerIndexUnavailable()
    if (await store.legacy_page(None, 1)).refs:
        raise LedgerIndexUnavailable()
    # Never indexed and nothing external: the complete history is this database's own
    # request rows (exactly what the conversion would index), so they answer.
    with session.no_autoflush:
        req = (
            await session.scalars(
                select(ErasureRequest)
                .where(
                    ErasureRequest.scope == "family",
                    ErasureRequest.target_family_id == family_id,
                )
                .limit(1)
            )
        ).first()
    return None if req is None else _request_entry(req)


async def iter_missing_history(
    session: AsyncSession, *, budget: VerificationBudget, batch_size: int = 500
) -> AsyncIterator[tuple[dict[str, Any], ...]]:
    """Cached entries at/after the verification cursor whose ``ErasureRequest`` is absent,
    in index order, in bounded batches. Entries before the cursor are verified present at
    the current revision; a changed revision means a pass must run first."""
    cp = await _load_checkpoint(session, lock=False)
    if cp is None or cp.verified_revision != cp.history_revision:
        raise LedgerIndexUnavailable()
    cursor = (cp.verify_sequence, cp.verify_offset)
    while not budget.timed_out():
        window = min(batch_size, budget.batch, budget.rows_left() // 2)
        if window <= 0:
            return
        rows = list(
            await session.scalars(
                select(ErasureLedgerEntry)
                .where(
                    tuple_(ErasureLedgerEntry.sequence, ErasureLedgerEntry.entry_offset)
                    > tuple_(*cursor)
                )
                .order_by(ErasureLedgerEntry.sequence, ErasureLedgerEntry.entry_offset)
                .limit(window)
            )
        )
        if not rows:
            return
        present = set(
            await session.scalars(
                select(ErasureRequest.id).where(
                    ErasureRequest.id.in_([row.request_id for row in rows])
                )
            )
        )
        budget.rows_read += len(rows) + len(present)
        cursor = (rows[-1].sequence, rows[-1].entry_offset)
        missing = []
        for row in rows:
            entry = _row_entry(row)
            if _sha(entry_bytes(entry)) != row.entry_digest:
                raise LedgerHistoryIncomplete()
            budget.bytes_read += len(entry_bytes(entry))
            if row.request_id not in present:
                missing.append(entry)
        if missing:
            yield tuple(missing)


async def invalidate_verification(session: AsyncSession) -> None:
    """Raw-database recovery: a restored checkpoint can never certify itself. Resets the
    verify cursor and forces a revision restart (caller commits)."""
    cp = await _load_checkpoint(session, lock=True)
    if cp is None:
        return
    _reset_cursor(cp)
    cp.verified_revision = cp.history_revision - 1
    if cp.phase != "sync":
        cp.phase = "compare"
    cp.updated_at = _now()
    await session.flush()


async def reset_for_rebuild(
    session: AsyncSession, *, store: LedgerIndexStore | None = None
) -> None:
    """Operator ``--rebuild``: re-sync the whole cache from page 1 (caller commits).

    Never a laundering step: the external head must not be below the anchor, the page at
    the anchor must hash the same, and no cache row may sit above the head — else
    :class:`LedgerHistoryIncomplete`, with the cache and checkpoint untouched. The anchor
    survives the reset, so the re-sync is held to it too."""
    store = store if store is not None else ledger_index_store()
    budget = VerificationBudget()
    try:
        await _acquire_lease(session, statement_timeout=False, budget=budget)
        cp = await _load_checkpoint(session, lock=True)
        if cp is None:
            return
        head = await _read_head(store, budget)
        anchor_sequence, anchor_hash = _anchor(cp)
        if head.ledger_id != cp.ledger_id or head.sequence < anchor_sequence:
            raise LedgerHistoryIncomplete()
        if anchor_sequence:
            data = await store.read_page(anchor_sequence, timeout=budget.call_timeout())
            if data is None or _sha(data) != anchor_hash:
                raise LedgerHistoryIncomplete()
        above = await session.scalar(
            select(exists().where(ErasureLedgerEntry.sequence > head.sequence))
        )
        if above:
            raise LedgerHistoryIncomplete()
    except _BudgetSpent:
        raise LedgerIndexUnavailable() from None
    _reset_sync(cp)
    await session.flush()


async def index_status(session: AsyncSession) -> dict[str, Any]:
    """Ids, counts and fixed states only (``erasure-ledger-index --status``)."""
    cp = await _load_checkpoint(session, lock=False)
    store = ledger_index_store()
    head = await store.read_head()
    parsed = None if head is None else _parse_head(head)
    return {
        "initialized": cp is not None,
        "ledger_id": None if cp is None else str(cp.ledger_id),
        "external_head_sequence": None if parsed is None else parsed.sequence,
        "synced_sequence": None if cp is None else cp.synced_sequence,
        "synced_count": None if cp is None else cp.synced_count,
        "verified_count": None if cp is None else cp.verified_count,
        "phase": None if cp is None else cp.phase,
        "current": parsed is not None and _current(cp, parsed),
    }
