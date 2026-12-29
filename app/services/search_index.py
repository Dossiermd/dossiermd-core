"""Transient, in-process, per-family search index over the decrypted Tier-1 corpus.

This preserves today's at-rest posture: the corpus is
decrypted through the audited crypto boundary exactly as the old per-keystroke scan did, but
held in RAM behind a short TTL so repeat searches are instant AND the whole corpus is covered
(fixing the old 800-row-per-type truncation that made older content unfindable).

Guardrails (hosted / KMS-separated posture):
- **In-process memory only — never Redis.** Decrypted plaintext never leaves the worker (the
  cache dies with the process; the cache is per-worker, so a first search per worker warms it).
- **Short searchable fields** only: document texts are never kept. `search_document_text` reads
  them per query, one batch at a time, within a byte and a time budget. The whole corpus is bounded
  by a plaintext-byte budget + row cap + LRU across families — beyond the caps a family is
  `truncated`.
- Build goes through `open_family_cipher` (audited `key_unwrap`). Cache hits do no decryption.

Freshness: a mutation drops the family's cached index via :func:`invalidate`, in this process at
once and in the others through the change event on Redis (`app/realtime.py`, which carries only the
family id and what changed). While Redis is down, the TTL bounds how stale another process can be.
A generation counter closes the race where a mutation lands while a build is in flight.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections import OrderedDict, defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from itertools import batched
from typing import Any
from weakref import WeakValueDictionary

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import Result, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.config import get_settings
from app.db import side_session
from app.models.care_provider import CareProvider
from app.models.document import Document
from app.models.exercise import WorkoutExercise, WorkoutSession
from app.models.family import FamilyMember
from app.models.lab import LabPanel
from app.models.nutrition import FoodEntry
from app.models.record import MedicalRecord
from app.models.schedule import CalendarEvent
from app.models.supplement import Supplement
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.field_aad import field_aad
from app.security.grant_context import resolve_vault_bundle_for_family
from app.security.locks import acquire_family_crypto_read_lock
from app.security.principal import Principal
from app.services.lab import decrypt_panel
from app.services.measurement import read_series_names, series_name_sources
from app.services.nutrition import decrypt_food
from app.services.private_egress import (
    SourceRef,
    eligible_processing_sources,
    live_processing_members,
    processing_sources_eligible,
    source_predicate,
)
from app.services.schedule import decrypt_event
from app.services.supplement import decrypt_payload


@dataclass(slots=True)
class SearchEntry:
    """One indexed Tier-1 item. ``haystack`` is the lowercased text to match against; the rest
    map 1:1 onto ``SearchHit`` fields."""

    kind: str
    id: str
    member_id: str | None
    title: str
    subtitle: str
    haystack: str
    regimen_kind: str | None = None


# --- matching / ranking -------------------------------------------------------------------


def _within_edit1(a: str, b: str) -> bool:
    """True if ``a`` equals ``b`` or differs by one insert/delete/substitution (typo tolerance)."""
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        return sum(1 for x, y in zip(a, b, strict=False) if x != y) <= 1
    if la > lb:  # ensure a is the shorter
        a, b, la, lb = b, a, lb, la
    i = j = 0
    edited = False
    while i < la and j < lb:
        if a[i] != b[j]:
            if edited:
                return False
            edited = True
            j += 1
        else:
            i += 1
            j += 1
    return True


def _score(needle: str, title: str, haystack: str) -> int | None:
    """Rank a substring match: lower is better. None = no substring match."""
    if title == needle:
        return 0
    if title.startswith(needle):
        return 1
    if f" {needle}" in f" {title}":  # word-start inside the title
        return 2
    if needle in title:
        return 3
    if needle in haystack:  # in a secondary field (brand / specialty)
        return 4
    return None


def _cache_aead_key(dk_standard: bytes, family_id_str: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"dm-search-cache-v1|" + family_id_str.encode("ascii"),
    ).derive(dk_standard)


class FamilySearchIndex:
    """A snapshot of a family's decrypted searchable corpus + the matcher over it.

    On ``tno_v3`` vaults, the cached representation inside ``_cache`` stores ONLY an
    AES-256-GCM sealed ``_sealed_blob`` (``entries == []``) so zero plaintext resides in
    ``api`` RAM between requests.
    """

    __slots__ = ("entries", "built", "truncated", "_sealed_blob", "_family_id")

    def __init__(
        self,
        entries: list[SearchEntry],
        built: float,
        truncated: bool,
        *,
        sealed_blob: bytes | None = None,
        family_id: str = "",
    ):
        self.entries = entries
        self.built = built
        self.truncated = truncated
        self._sealed_blob = sealed_blob
        self._family_id = family_id

    def sealed_copy(self, dk_standard: bytes, family_id: str) -> FamilySearchIndex:
        raw = json.dumps([asdict(e) for e in self.entries], separators=(",", ":")).encode("utf-8")
        nonce = os.urandom(12)
        aad = f"search-cache:{family_id}".encode("ascii")
        ct = nonce + AESGCM(_cache_aead_key(dk_standard, family_id)).encrypt(nonce, raw, aad)
        return FamilySearchIndex(
            [], self.built, self.truncated, sealed_blob=ct, family_id=family_id
        )

    def unseal(self, family_id: uuid.UUID) -> FamilySearchIndex:
        if self._sealed_blob is None:
            return self
        bundle = resolve_vault_bundle_for_family(family_id)
        fid = str(family_id)
        aad = f"search-cache:{fid}".encode("ascii")
        raw = AESGCM(_cache_aead_key(bytes(bundle.dk_standard), fid)).decrypt(
            self._sealed_blob[:12], self._sealed_blob[12:], aad
        )
        items = [SearchEntry(**d) for d in json.loads(raw.decode("utf-8"))]
        return FamilySearchIndex(items, self.built, self.truncated, family_id=fid)

    def search(self, needle: str, limit: int) -> list[SearchEntry]:
        needle = needle.strip().lower()
        if not needle:
            return []
        scored: list[tuple[int, SearchEntry]] = []
        for e in self.entries:
            s = _score(needle, e.title.lower(), e.haystack)
            if s is not None:
                scored.append((s, e))
        # Fuzzy (typo-tolerant) fallback when substring is sparse — bounded to title tokens.
        if len(scored) < limit and len(needle) >= 4:
            matched = {id(e) for _, e in scored}
            for e in self.entries:
                if id(e) in matched:
                    continue
                if any(_within_edit1(needle, tok) for tok in e.title.lower().split()):
                    scored.append((5, e))
                    if len(scored) >= limit * 3:
                        break
        scored.sort(key=lambda t: t[0])  # stable → recency order preserved within a score
        # Files count towards a limit of their own, so many appointments with one title can't
        # push out the file of that name.
        best: list[SearchEntry] = []
        room = {True: limit, False: limit}
        for _, e in scored:
            is_file = e.kind == "document"
            if room[is_file]:
                room[is_file] -= 1
                best.append(e)
        return best


# --- the in-process cache -----------------------------------------------------------------

_cache: OrderedDict[str, FamilySearchIndex] = OrderedDict()
_gen: dict[str, int] = {}
_build_locks: dict[str, asyncio.Lock] = {}
# Global cap on concurrent cold builds so many families building at once can't stack their
# (transient, decrypted) peak memory and OOM the worker. Lazily sized from settings.
_build_sem: asyncio.Semaphore | None = None
# The same cap on document text scans, which also hold a database connection. Its own slots: a slow
# scan never holds up an index build.
_scan_sem: asyncio.Semaphore | None = None


class _Turn:
    """The newest search of one sign-in. An older one still reading texts stops: they typed on, and
    a search per pause must not take every slot."""


_scan_turns: WeakValueDictionary[tuple[uuid.UUID, uuid.UUID | None], _Turn] = WeakValueDictionary()


@asynccontextmanager
async def _scan_slot(seconds: float) -> AsyncIterator[bool]:
    """Whether a text scan may start: False when no slot came free in ``seconds``."""
    global _scan_sem
    if _scan_sem is None:
        _scan_sem = asyncio.Semaphore(get_settings().search_cache_max_concurrent_builds)
    slots, admitted = _scan_sem, True
    try:
        async with asyncio.timeout(seconds):
            await slots.acquire()
    except TimeoutError:
        admitted = False
    try:
        yield admitted
    finally:
        if admitted:
            slots.release()


def _semaphore() -> asyncio.Semaphore:
    global _build_sem
    if _build_sem is None:
        _build_sem = asyncio.Semaphore(get_settings().search_cache_max_concurrent_builds)
    return _build_sem


def invalidate(family_id: uuid.UUID | str) -> None:
    """Drop this worker's cached index for a family (a mutation happened). Sync + atomic — no
    ``await`` — so it can be called from anywhere.

    Only tracks a *generation* while there is something to protect: an **in-flight build** (its
    lock is held) must be voided so it can't cache a pre-mutation snapshot. A family with no
    cached index and no build in flight has no stale state, so we don't create a ``_gen`` entry
    for it — this keeps ``_gen`` bounded even for families that mutate but are never searched."""
    key = str(family_id)
    _cache.pop(key, None)
    lock = _build_locks.get(key)
    if lock is not None and lock.locked():
        _gen[key] = _gen.get(key, 0) + 1  # void the in-flight build
    else:
        _gen.pop(key, None)


def invalidate_all() -> None:
    """Drop every cached index: this process may have missed changes made by others."""
    for key in {*_cache, *_build_locks}:
        invalidate(key)


def clear_all() -> None:
    """Test hook — reset all cache state."""
    global _build_sem, _scan_sem
    _cache.clear()
    _gen.clear()
    _build_locks.clear()
    _build_sem = _scan_sem = None


def _evict(max_families: int) -> None:
    while len(_cache) > max_families:
        key, _ = _cache.popitem(last=False)  # LRU: oldest first
        # Don't leak _gen / _build_locks for families no longer cached (unless a build is
        # in flight for one — leave its lock/gen so the in-flight build stays coherent).
        lock = _build_locks.get(key)
        if lock is None or not lock.locked():
            _build_locks.pop(key, None)
            _gen.pop(key, None)


async def get_family_index(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    authorize: Callable[[AsyncSession], Awaitable[None]] | None = None,
) -> FamilySearchIndex:
    """Return a warm index, building it single-flight after lock/connection-free admission.

    HTTP callers release their metadata transaction first and supply an authorizer that
    reruns under the admitted build's shared family lock, before ciphertext is selected.
    """
    settings = get_settings()
    ttl = settings.search_cache_ttl_seconds
    key = str(family_id)

    def cached() -> FamilySearchIndex | None:
        idx = _cache.get(key)
        if idx is None or time.monotonic() - idx.built > ttl:
            return None
        try:
            opened = idx.unseal(family_id)
        except InvalidTag:  # sealed before the family changed its keys: build it again
            return None
        _cache.move_to_end(key)
        return opened

    if (warm := cached()) is not None:
        return warm

    lock = _build_locks.setdefault(key, asyncio.Lock())
    async with lock:
        if (warm := cached()) is not None:  # double-check: another coroutine may have built it
            return warm
        gen = _gen.get(key, 0)
        async with _semaphore():  # global concurrency cap on cold builds
            # Admission waits carry no family lock; the build owns a short read transaction.
            async with side_session(session) as build_session:
                await acquire_family_crypto_read_lock(build_session, family_id)
                if authorize is not None:
                    await authorize(build_session)
                built, cache_rep = await _build(build_session, family_id, principal)
                await build_session.commit()
        # Only cache if no mutation invalidated us mid-build (stale-write race).
        if _gen.get(key, 0) == gen:
            _cache[key] = cache_rep
            _cache.move_to_end(key)
            _evict(settings.search_cache_max_families)
        return built


SEARCH_SOURCES: dict[str, type[Any]] = {
    "record": MedicalRecord,
    "supplement": Supplement,
    "document": Document,
    "event": CalendarEvent,
    "food": FoodEntry,
    "workout": WorkoutSession,
    "lab_panel": LabPanel,
}


async def current_search_entries(
    session: AsyncSession, family_id: uuid.UUID, entries: list[SearchEntry], *, lock: bool = False
) -> list[SearchEntry]:
    """A cache hit carries no authority; resolve current roots before ranking or release."""
    if lock:
        await acquire_family_crypto_read_lock(session, family_id)
    grouped: dict[str, list[SearchEntry]] = defaultdict(list)
    for entry in entries:
        grouped[entry.kind].append(entry)
    current_roots: dict[tuple[str, uuid.UUID], tuple[uuid.UUID, uuid.UUID | None]] = {}
    for kind, group in grouped.items():
        model = SEARCH_SOURCES.get(kind)
        if model is None and kind != "care_provider":
            continue
        provider_members = await live_search_members(session, family_id) if model is None else set()
        for batch in batched(group, 400):
            ids = {uuid.UUID(entry.id) for entry in batch}
            if model is None:
                rows = await session.execute(
                    select(CareProvider.id, CareProvider.member_id).where(
                        CareProvider.id.in_(ids),
                        CareProvider.family_id == family_id,
                        or_(
                            CareProvider.member_id.is_(None),
                            CareProvider.member_id.in_(provider_members),
                        ),
                    )
                )
            else:
                rows = await session.execute(
                    select(model.id, model.member_id).where(
                        model.id.in_(ids),
                        source_predicate(model.__tablename__, family_id=family_id),
                    )
                )
            for sid, mid in rows:
                current_roots[kind, sid] = (sid, mid)
            if kind == "workout":
                # Exercise entries inherit the owning session's privacy and subject.
                missing = {sid for sid in ids if (kind, sid) not in current_roots}
                if missing:
                    roots = await session.execute(
                        select(WorkoutExercise.id, WorkoutSession.id, WorkoutSession.member_id)
                        .join(WorkoutSession, WorkoutExercise.session_id == WorkoutSession.id)
                        .where(
                            WorkoutExercise.id.in_(missing),
                            source_predicate("workout_sessions", family_id=family_id),
                        )
                    )
                    for eid, sid, mid in roots:
                        current_roots[kind, eid] = (sid, mid)
    allowed = []
    sources: set[SourceRef] = set()
    members: set[uuid.UUID] = set()
    for entry in entries:
        sid = uuid.UUID(entry.id)
        mid = uuid.UUID(entry.member_id) if entry.member_id else None
        root = current_roots.get((entry.kind, sid))
        if root is None or root[1] != mid:
            continue
        model = SEARCH_SOURCES.get(entry.kind)
        if model is not None:
            sources.add(SourceRef(model.__tablename__, root[0], mid))
        if mid is not None:
            members.add(mid)
        allowed.append(entry)
    if not lock:
        return allowed
    permitted = await eligible_processing_sources(
        session, family_id=family_id, sources=tuple(sources), member_ids=frozenset(members)
    )
    # Source-free provider names still depend on the live family/subject.
    providers_allowed = await processing_sources_eligible(
        session, family_id=family_id, sources=(), member_ids=frozenset(members)
    )
    return [
        entry
        for entry in allowed
        if (
            SourceRef(
                SEARCH_SOURCES[entry.kind].__tablename__,
                current_roots[entry.kind, uuid.UUID(entry.id)][0],
                uuid.UUID(entry.member_id) if entry.member_id else None,
            )
            in permitted
            if entry.kind in SEARCH_SOURCES
            else providers_allowed
        )
    ]


async def live_search_members(session: AsyncSession, family_id: uuid.UUID) -> set[uuid.UUID]:
    """Current live subjects, without locks across ranking or cache-build admission."""
    return await live_processing_members(session, family_id)


async def _build(
    session: AsyncSession, family_id: uuid.UUID, principal: Principal
) -> tuple[FamilySearchIndex, FamilySearchIndex]:
    await acquire_family_crypto_read_lock(session, family_id)
    allowed_members = await live_search_members(session, family_id)
    if not await processing_sources_eligible(
        session, family_id=family_id, sources=(), member_ids=frozenset()
    ):
        empty = FamilySearchIndex([], time.monotonic(), False)
        return empty, empty

    async def read_source(
        statement: Select[*tuple[Any, ...]], model: type[Any]
    ) -> Result[*tuple[Any, ...]]:
        # Keep the caller's existing ordering/window/cap on the metadata read too.
        # Lock admitted roots before selecting their ciphertext; a raw UPDATE conflicts.
        metadata = (
            await session.execute(statement.with_only_columns(model.id, model.member_id))
        ).all()
        allowed = await eligible_processing_sources(
            session,
            family_id=family_id,
            sources=tuple(SourceRef(model.__tablename__, sid, mid) for sid, mid in metadata),
            member_ids=frozenset(mid for _, mid in metadata if mid is not None),
        )
        ids = [ref.source_id for ref in allowed]
        result: Result[*tuple[Any, ...]] = await session.execute(statement.where(model.id.in_(ids)))
        return result

    settings = get_settings()
    # Per-TYPE fetch limit so one huge type can't starve the others out of the shared budget.
    per_type = settings.search_cache_per_type_limit

    members = (
        await session.execute(
            select(
                FamilyMember.id,
                FamilyMember.display_name,
                FamilyMember.display_name_ciphertext,
            ).where(FamilyMember.family_id == family_id, FamilyMember.id.in_(allowed_members))
        )
    ).all()
    names = {mid: (nm, nm_ct) for mid, nm, nm_ct in members}

    async def fetch(stmt: Select[*tuple[Any, ...]], model: type[Any] | None = None) -> list[Any]:
        result: Result[*tuple[Any, ...]]
        if model is not None:
            result = await read_source(stmt.limit(per_type), model)
        else:
            result = await session.execute(stmt.limit(per_type))
        return [row[0] for row in result]

    records = await fetch(
        select(MedicalRecord)
        .where(
            source_predicate("medical_records", family_id=family_id),
        )
        # Only the columns the index needs — avoids detoasting the (unbounded, unused)
        # body/concept/details ciphertext for every record (the dominant build-RAM amplifier).
        .options(
            load_only(
                MedicalRecord.id,
                MedicalRecord.member_id,
                MedicalRecord.record_type,
                MedicalRecord.title_ciphertext,
            )
        )
        .where(
            MedicalRecord.family_id == family_id,
            MedicalRecord.exclude_from_processing.is_(False),
        )
        .order_by(MedicalRecord.created_at.desc()),
        MedicalRecord,
    )
    supps = await fetch(
        select(Supplement)
        .where(
            source_predicate("supplements", family_id=family_id),
        )
        .where(Supplement.family_id == family_id, Supplement.exclude_from_processing.is_(False))
        .order_by(Supplement.created_at.desc()),
        Supplement,
    )
    providers = await fetch(
        select(CareProvider)
        .where(
            CareProvider.family_id == family_id,
            or_(CareProvider.member_id.is_(None), CareProvider.member_id.in_(allowed_members)),
        )
        .order_by(CareProvider.created_at.desc())
    )
    foods = await fetch(
        select(FoodEntry)
        .where(
            source_predicate("food_entries", family_id=family_id),
        )
        .where(FoodEntry.family_id == family_id)
        .order_by(FoodEntry.logged_on.desc()),
        FoodEntry,
    )
    sessions_ = await fetch(
        select(WorkoutSession)
        .where(
            source_predicate("workout_sessions", family_id=family_id),
        )
        .where(
            WorkoutSession.family_id == family_id,
        )
        .order_by(WorkoutSession.performed_on.desc()),
        WorkoutSession,
    )
    ex_rows = (
        await read_source(
            select(WorkoutExercise, WorkoutSession.member_id)
            .join(WorkoutSession, WorkoutExercise.session_id == WorkoutSession.id)
            .where(
                WorkoutSession.family_id == family_id,
                source_predicate("workout_sessions", family_id=family_id),
            )
            .order_by(WorkoutExercise.created_at.desc())
            .limit(per_type),
            WorkoutSession,
        )
    ).all()
    events = await fetch(
        select(CalendarEvent)
        .where(
            source_predicate("calendar_events", family_id=family_id),
        )
        .where(
            CalendarEvent.family_id == family_id,
            or_(
                CalendarEvent.supplement_id.is_(None),
                select(Supplement.id)
                .where(
                    Supplement.id == CalendarEvent.supplement_id,
                    Supplement.family_id == family_id,
                    Supplement.exclude_from_processing.is_(False),
                )
                .exists(),
            ),
        )
        .order_by(CalendarEvent.scheduled_for.desc()),
        CalendarEvent,
    )
    lab_panels = await fetch(
        select(LabPanel)
        .where(source_predicate("lab_panels", family_id=family_id))
        .order_by(LabPanel.collected_on.desc()),
        LabPanel,
    )
    # One scan can hold thousands of files, so files of their own come first.
    doc_order = (Document.collection_id.is_not(None), Document.created_at.desc())
    docs = (
        await read_source(
            select(
                Document.id,
                Document.member_id,
                Document.filename,
                Document.display_name,
                Document.filename_ciphertext,
                Document.collection_id,
            )
            .where(
                Document.family_id == family_id,
                source_predicate("documents", family_id=family_id),
            )
            .order_by(*doc_order)
            .limit(per_type),
            Document,
        )
    ).all()
    series = await series_name_sources(session, family_id, allowed_members)

    fetch_truncated = (
        any(
            len(rows) >= per_type
            for rows in (records, supps, providers, foods, sessions_, events, lab_panels)
        )
        # Files of a scan left out are no loss worth a warning: the scan is found by its own name.
        or (len(docs) >= per_type and docs[-1].collection_id is None)
        or len(ex_rows) >= per_type
    )

    if not any(
        (
            records,
            supps,
            providers,
            foods,
            sessions_,
            ex_rows,
            events,
            lab_panels,
            docs,
            *series,
        )
    ):
        empty = FamilySearchIndex([], time.monotonic(), fetch_truncated)
        return empty, empty

    # The boundary open writes the `key_unwrap` audit row (the decryption event). The per-search
    # PHI-access audit is written by the endpoint (so cache hits are attributed too).
    async with open_family_cipher(
        session, family_id, principal, reason="search index build", for_write=False
    ) as cipher:
        entries, budget_truncated = await asyncio.to_thread(
            _entries,
            cipher,
            names,
            records,
            supps,
            providers,
            foods,
            sessions_,
            ex_rows,
            events,
            lab_panels,
            docs,
            series,
            settings,
        )
        live_idx = FamilySearchIndex(
            entries=entries, built=time.monotonic(), truncated=fetch_truncated or budget_truncated
        )
        cache_idx = (
            live_idx.sealed_copy(bytes(cipher._dek), str(family_id))
            if cipher.strict_versioned
            else live_idx
        )
    return live_idx, cache_idx


class _Corpus:
    """Accumulator that enforces the row + plaintext-byte caps while entries are added."""

    __slots__ = ("entries", "used", "max_rows", "budget", "field_cap", "truncated")

    def __init__(self, max_rows: int, budget: int, field_cap: int):
        self.entries: list[SearchEntry] = []
        self.used = 0
        self.max_rows = max_rows
        self.budget = budget
        self.field_cap = field_cap
        self.truncated = False

    @property
    def full(self) -> bool:
        if len(self.entries) >= self.max_rows or self.used >= self.budget:
            self.truncated = True
            return True
        return False

    def add(
        self,
        kind: str,
        rid,
        member_id,
        title: str,
        subtitle: str,
        haystack: str,
        *,
        regimen_kind: str | None = None,
    ) -> None:
        # Cap each field so one attacker-sized title/name/body can't overshoot the budget or
        # bloat the response (the match window is the first field_cap chars).
        title = title[: self.field_cap]
        haystack = haystack[: self.field_cap]
        self.entries.append(
            SearchEntry(
                kind=kind,
                id=str(rid),
                member_id=str(member_id) if member_id else None,
                title=title,
                subtitle=subtitle,
                haystack=haystack,
                regimen_kind=regimen_kind,
            )
        )
        self.used += len(haystack)


def _entries(
    cipher: FamilyCipher,
    raw_names: dict,
    records,
    supps,
    providers,
    foods,
    sessions_,
    ex_rows,
    events,
    lab_panels,
    docs,
    series,
    settings,
) -> tuple[list[SearchEntry], bool]:
    """Decrypt every fetched row into a :class:`SearchEntry`. Pure CPU (AES-GCM releases the
    GIL) → runs in one worker thread via ``asyncio.to_thread``. Mirrors the old ``_scan_tier1``
    decrypt paths, but builds the corpus once instead of matching a single needle."""
    names: dict[object, str] = {}
    for mid, val in raw_names.items():
        if isinstance(val, tuple):
            nm, nm_ct = val
            if nm_ct:
                try:
                    nm = cipher.decrypt_str(
                        nm_ct, context=field_aad("member", mid, "display_name_ciphertext")
                    )
                except Exception:  # noqa: BLE001
                    nm = ""
            names[mid] = nm
        else:
            names[mid] = str(val)

    corpus = _Corpus(
        settings.search_cache_max_rows,
        settings.search_cache_max_haystack_bytes,
        settings.search_field_cap,
    )

    def sub(label: str, mid) -> str:
        nm = names.get(mid, "")
        return f"{label} · {nm}" if nm else label

    for r in records:
        if corpus.full:
            break
        try:
            title = cipher.decrypt_str(
                r.title_ciphertext, context=r.aad_context("title_ciphertext")
            )
        except Exception:  # noqa: BLE001, S112 — skip an undecryptable row
            continue
        corpus.add(
            "record",
            r.id,
            r.member_id,
            title,
            sub(r.record_type.value.replace("_", " ").title(), r.member_id),
            title.lower(),
        )
    for s in supps:
        if corpus.full:
            break
        try:
            payload = decrypt_payload(cipher, s)
        except Exception:  # noqa: BLE001, S112
            continue
        name = str(payload.get("name") or "")
        brand = str(payload.get("brand") or "")
        label = "Medication" if s.kind == "medication" else "Supplement"
        corpus.add(
            "supplement",
            s.id,
            s.member_id,
            name or label,
            sub(label, s.member_id),
            f"{name} {brand}".lower(),
            # Creation and archive import permit custom kinds; the search contract does not.
            regimen_kind=s.kind if s.kind in ("medication", "supplement") else None,
        )
    for cp in providers:
        if corpus.full:
            break
        try:
            payload = json.loads(
                cipher.decrypt_str(
                    cp.payload_ciphertext, context=cp.aad_context("payload_ciphertext")
                )
            )
        except Exception:  # noqa: BLE001, S112
            continue
        name = str(payload.get("name") or "")
        specialty = str(payload.get("specialty") or "")
        corpus.add(
            "care_provider",
            cp.id,
            cp.member_id,
            name or "Care provider",
            sub(specialty or "Care team", cp.member_id),
            f"{name} {specialty}".lower(),
        )
    for fe in foods:
        if corpus.full:
            break
        try:
            name = str(decrypt_food(cipher, fe).get("name") or "")
        except Exception:  # noqa: BLE001, S112
            continue
        if name:
            corpus.add(
                "food",
                fe.id,
                fe.member_id,
                name,
                sub(f"Food · {fe.logged_on}", fe.member_id),
                name.lower(),
            )
    for ws in sessions_:
        if corpus.full:
            break
        try:
            meta = (
                json.loads(
                    cipher.decrypt_str(
                        ws.payload_ciphertext, context=ws.aad_context("payload_ciphertext")
                    )
                )
                if ws.payload_ciphertext
                else {}
            )
        except Exception:  # noqa: BLE001, S112
            continue
        title = str(meta.get("title") or "")
        if title:
            corpus.add(
                "workout",
                ws.id,
                ws.member_id,
                title,
                sub(f"Workout · {ws.performed_on}", ws.member_id),
                title.lower(),
            )
    seen_ex: set[tuple[str, object]] = set()
    for we, ex_member in ex_rows:
        if corpus.full:
            break
        try:
            meta = (
                json.loads(
                    cipher.decrypt_str(
                        we.payload_ciphertext, context=we.aad_context("payload_ciphertext")
                    )
                )
                if we.payload_ciphertext
                else {}
            )
        except Exception:  # noqa: BLE001, S112
            continue
        name = str(meta.get("name") or "")
        key = (name.lower(), ex_member)
        if name and key not in seen_ex:
            seen_ex.add(key)
            corpus.add("workout", we.id, ex_member, name, sub("Exercise", ex_member), name.lower())
    for ev in events:
        if corpus.full:
            break
        try:
            title = decrypt_event(cipher, ev).title
        except Exception:  # noqa: BLE001, S112
            continue
        if title:
            corpus.add(
                "event",
                ev.id,
                ev.member_id,
                title,
                sub(ev.event_type.value.replace("_", " ").title(), ev.member_id),
                title.lower(),
            )
    for lp in lab_panels:
        if corpus.full:
            break
        try:
            pcontent = decrypt_panel(cipher, lp)
        except Exception:  # noqa: BLE001, S112
            continue
        title = pcontent.panel_name or lp.panel_type.replace("_", " ").title()
        if title:
            corpus.add(
                "lab_panel",
                lp.id,
                lp.member_id,
                title,
                sub(f"Lab panel · {lp.collected_on}", lp.member_id),
                f"{title} {pcontent.lab_name or ''} {lp.panel_type}".lower(),
            )
    # A series has no row of its own: its entry carries the stored index of its name, and the
    # search route finds a live reading of it.
    for (series_member, token), name in read_series_names(cipher, *series).items():
        if corpus.full:
            break
        corpus.add(
            "measurement",
            token,
            series_member,
            name,
            sub("Custom metric", series_member),
            name.lower(),
        )
    for doc_id, doc_member, filename, display_name, fname_ct, _ in docs:
        if corpus.full:
            break
        try:
            filename, display_name = _document_names(
                cipher, doc_id, filename, display_name, fname_ct
            )
        except Exception:  # noqa: BLE001, S112
            continue
        title = display_name or filename
        corpus.add(
            "document",
            doc_id,
            doc_member,
            title,
            sub("Document", doc_member),
            f"{display_name or ''} {filename}".lower(),
        )
    return corpus.entries, corpus.truncated


def _document_names(
    cipher: FamilyCipher,
    doc_id: uuid.UUID,
    filename: str,
    display_name: str | None,
    ciphertext: bytes | None,
) -> tuple[str, str | None]:
    if ciphertext:
        meta = json.loads(
            cipher.decrypt_str(
                ciphertext, context=field_aad("document", doc_id, "filename_ciphertext")
            )
        )
        return str(meta.get("filename") or filename), meta.get("display_name") or display_name
    return filename, display_name


# --- document text --------------------------------------------------------------------------

# One batch of ciphertext in memory at a time; a single larger text is a batch of its own.
_DOC_BATCH_BYTES = 4 * 1024 * 1024
_DOC_BATCH_ROWS = 1000  # each batch is a row in the key-use log


async def search_document_text(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    needle: str,
    *,
    found: set[uuid.UUID],
    limit: int,
    authorize: Callable[[AsyncSession], Awaitable[None]],
    session_id: uuid.UUID | None,
) -> tuple[list[tuple[uuid.UUID, uuid.UUID | None, str]], bool]:
    """``(id, member_id, title)`` of the documents whose full text holds ``needle``, newest first,
    and whether every text was read. Nothing is kept: each batch is decrypted, matched and
    dropped. ``found`` are documents that already match by name.

    The caller holds no connection. Each batch is a short transaction of its own, which takes the
    family's shared lock and authorizes again, so a long scan never holds up the family's saves.
    The caller re-checks what it releases."""
    settings = get_settings()
    budget = settings.search_doc_scan_bytes
    if budget <= 0:
        return [], True
    live = (
        Document.family_id == family_id,
        source_predicate("documents", family_id=family_id),
        Document.text_ciphertext.is_not(None),
    )
    # As in the index: the files of a scan collection come after the family's other documents.
    newest = (Document.collection_id.is_not(None), Document.created_at.desc(), Document.id)
    matches: list[tuple[uuid.UUID, uuid.UUID | None, str]] = []
    all_read = True
    searcher = (family_id, session_id)
    turn = _scan_turns[searcher] = _Turn()
    async with side_session(session) as side:
        await acquire_family_crypto_read_lock(side, family_id)
        await authorize(side)
        waiting = [
            row
            for row in await side.execute(
                select(Document.id, Document.member_id, func.length(Document.text_ciphertext))
                .where(*live)
                .order_by(*newest)
            )
            if row[0] not in found
        ]
        await side.commit()
        if not waiting:
            return [], True
        async with _scan_slot(settings.search_doc_scan_seconds) as admitted:
            if not admitted:  # too many long searches at once: answer with what the index holds
                return [], False
            # From here on: a search that waited for a slot gets its full time.
            deadline = time.monotonic() + settings.search_doc_scan_seconds
            start = 0
            while start < len(waiting):
                if (
                    len(matches) >= limit
                    or time.monotonic() >= deadline
                    or _scan_turns.get(searcher) is not turn
                ):
                    return matches[:limit], False
                end, size, room = start, 0, min(_DOC_BATCH_BYTES, budget)
                while end < len(waiting) and end - start < _DOC_BATCH_ROWS:
                    if end > start and size + waiting[end][2] > room:
                        break
                    size += waiting[end][2]
                    end += 1
                batch, start = waiting[start:end], end
                if size > budget:  # a single text over what is left: a smaller one may still fit
                    all_read = False
                    continue
                budget -= size
                await acquire_family_crypto_read_lock(side, family_id)
                await authorize(side)
                async with open_family_cipher(
                    side, family_id, principal, reason="search document text", for_write=False
                ) as cipher:
                    allowed = await eligible_processing_sources(
                        side,
                        family_id=family_id,
                        sources=tuple(
                            SourceRef("documents", doc_id, mid) for doc_id, mid, _ in batch
                        ),
                        member_ids=frozenset(mid for _, mid, _ in batch if mid is not None),
                    )
                    rows = (
                        await side.execute(
                            select(
                                Document.id,
                                Document.member_id,
                                Document.filename,
                                Document.display_name,
                                Document.filename_ciphertext,
                                Document.text_ciphertext,
                            )
                            .where(Document.id.in_([ref.source_id for ref in allowed]), *live)
                            .order_by(*newest)
                        )
                    ).all()
                    matches += await asyncio.to_thread(_match_texts, cipher, rows, needle)
                await side.commit()
    return matches[:limit], all_read and len(matches) <= limit


def _match_texts(
    cipher: FamilyCipher, rows: Sequence[Any], needle: str
) -> list[tuple[uuid.UUID, uuid.UUID | None, str]]:
    matches = []
    for doc_id, member_id, filename, display_name, names_ct, text_ct in rows:
        try:
            text = cipher.decrypt_str(
                text_ct, context=field_aad("document", doc_id, "text_ciphertext")
            )
            if needle not in text.lower():
                continue
            filename, display_name = _document_names(
                cipher, doc_id, filename, display_name, names_ct
            )
        except Exception:  # noqa: BLE001, S112 — skip an undecryptable row
            continue
        matches.append((doc_id, member_id, display_name or filename))
    return matches
