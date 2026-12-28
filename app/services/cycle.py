"""Menstrual cycle logs — encrypted-at-rest, decrypted through the audited boundary.

Mirrors the sleep service: a Tier-0 ``logged_on`` column for ordering, the day's details
(flow, symptoms, mood, notes) encrypted together as JSON under the family DEK. At most one
entry per (member, day), so ``log_cycle_day`` upserts.
"""

from __future__ import annotations

import datetime
import enum
import json
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.cycle import CycleLog
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.day_revision import same_revision, stamp_revision
from app.services.unreadable_day import UnreadableReason, unreadable_reason

# Bounds for the list read. Two years covers every chart range the clients offer (the widest is
# "All" on the BBT chart) while keeping a decades-long history from being decrypted on each page
# load; `since` overrides it when a caller genuinely needs more.
DEFAULT_WINDOW_DAYS = 730
DEFAULT_LIST_LIMIT = 2000


def _today() -> datetime.date:
    return datetime.datetime.now(tz=datetime.UTC).date()


# The Tier-1 fields carried inside payload_ciphertext.
PAYLOAD_FIELDS = (
    "flow",
    "symptoms",
    "mood",
    "notes",
    "bbt",
    "lh_test",
    "cervical_mucus",
    "sexual_activity",
)


def _serialise(payload: dict) -> str:
    return json.dumps({k: payload.get(k) for k in PAYLOAD_FIELDS})


class CycleDayConflictError(Exception):
    """The day changed since the caller read it: its revision is not the one the write named.
    The route answers 409 ``cycle_day_conflict`` and writes nothing."""


class CycleDayPrivateError(PrivateSlotUnavailableError):
    """The day holds a private entry these keys can't open, so nothing may be saved over it.
    The routes answer 409 ``cycle_day_private``: another try can't help, unlike a 428."""


class CycleDayUnreadableError(Exception):
    """The stored day is damaged, and the write did not say it means to replace it. The routes
    answer 409 ``cycle_day_unreadable`` and write nothing."""


class _Unchecked(enum.Enum):
    UNCHECKED = enum.auto()


# A merge that names no revision (the intimacy quick-log, a PATCH without one) is not checked:
# it rewrites only the fields it sends, so it cannot wipe what another device saved.
UNCHECKED = _Unchecked.UNCHECKED
Revision = datetime.datetime | None | _Unchecked


async def _find_day(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    logged_on: datetime.date,
) -> CycleLog | None:
    return (
        await session.execute(
            select(CycleLog)
            .where(
                CycleLog.family_id == family_id,
                CycleLog.member_id == member_id,
                CycleLog.logged_on == logged_on,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def _get_or_create_day(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    logged_on: datetime.date,
    principal: Principal,
    expected_updated_at: Revision = UNCHECKED,
    exclude_from_processing: bool | None = None,
    *,
    replace_unreadable: bool = False,
) -> CycleLog:
    """The day's row, created when absent. Call under the family crypto lock, so the revision
    check and the write that follows it see the same row. Without an explicit
    ``exclude_from_processing`` a new day follows the family's "Private by default" and a saved
    one keeps its own privacy. A damaged day is returned only with ``replace_unreadable``."""
    from app.services.private_egress import creation_private

    entry = await _find_day(session, family_id, member_id, logged_on)
    reason: UnreadableReason | None = None
    if entry is not None and entry.payload_ciphertext:
        async with open_family_cipher(
            session, family_id, principal, reason="record cycle"
        ) as cipher:
            try:
                decrypt_cycle(cipher, entry, expected=replace_unreadable)
            except Exception as exc:
                reason = _unreadable(cipher, entry, exc)
                if reason is None:
                    raise
        if reason == "locked":
            # Before the revision check: a device that can't open the day was never shown it, and
            # "changed on another device" would be wrong for as long as it lacks the key. Raised
            # out here, as the block turns it into a 428.
            raise CycleDayPrivateError("this private day can't be opened")
    if not isinstance(expected_updated_at, _Unchecked) and not same_revision(
        entry.updated_at if entry else None, expected_updated_at
    ):
        raise CycleDayConflictError
    if reason == "damaged" and not replace_unreadable:
        raise CycleDayUnreadableError
    if reason is None and replace_unreadable:
        # It opens after all: the person agreed to replace something they could not see.
        raise CycleDayConflictError
    if entry is None:
        entry = CycleLog(
            family_id=family_id,
            member_id=member_id,
            logged_on=logged_on,
            exclude_from_processing=await creation_private(
                session, family_id=family_id, explicit=exclude_from_processing, member_id=member_id
            ),
            payload_ciphertext=b"",
        )
        session.add(entry)
        await session.flush()
    elif exclude_from_processing is not None:
        entry.exclude_from_processing = exclude_from_processing
    return entry


async def log_cycle_day(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    logged_on: datetime.date,
    payload: dict,
    principal: Principal,
    expected_updated_at: datetime.datetime | None,
    exclude_from_processing: bool | None = None,
    replace_unreadable: bool = False,
) -> CycleLog:
    """Create or REPLACE the whole entry for one person on one day. Any field absent from
    ``payload`` is written as null — use ``merge_cycle_day`` for a partial update.

    A whole-day replace is only safe over the version the caller saw, so ``expected_updated_at``
    must be the stored day's revision (None: no day was saved). Anything else raises
    ``CycleDayConflictError`` before a write: an old offline capture or a stale tab can no longer
    erase a newer day. A damaged day is replaced only with ``replace_unreadable``."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    entry = await _get_or_create_day(
        session,
        family_id,
        member_id,
        logged_on,
        principal,
        expected_updated_at,
        exclude_from_processing,
        replace_unreadable=replace_unreadable,
    )
    async with open_family_cipher(session, family_id, principal, reason="record cycle") as cipher:
        entry.payload_ciphertext = cipher.encrypt_str(
            _serialise(payload),
            context=entry.aad_context("payload_ciphertext"),
            private=bool(entry.exclude_from_processing),
        )
    stamp_revision(entry)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.cycle_create,
        family_id=family_id,
        resource=str(entry.id),
    )
    return entry


def decrypt_cycle(cipher: FamilyCipher, entry: CycleLog, *, expected: bool = False) -> dict:
    if not entry.payload_ciphertext:
        return {}
    return json.loads(
        cipher.decrypt_str(
            entry.payload_ciphertext,
            context=entry.aad_context("payload_ciphertext"),
            expected=expected,
        )
    )


def _unreadable(cipher: FamilyCipher, entry: CycleLog, exc: Exception) -> UnreadableReason | None:
    return unreadable_reason(
        cipher, entry.payload_ciphertext, exc, private=entry.exclude_from_processing
    )


def bleeding_days(
    flow_by_day: dict[datetime.date, str | None], unreadable: set[datetime.date]
) -> set[datetime.date]:
    """The days with a flow, and one or two damaged days between two of them: what such a day said
    is unknown, and read as "no bleeding" it would split one period in two. A longer gap may be the
    time between two periods.
    Twin of ``bleedingDays`` in web/src/lib/cycle.ts, Android and iOS."""
    bleeding = {day for day, flow in flow_by_day.items() if flow}
    one = datetime.timedelta(days=1)
    for day in sorted(unreadable):
        gap = [day] if day + one not in unreadable else [day, day + one]
        if day - one in bleeding and gap[-1] + one in bleeding:
            bleeding.update(gap)
    return bleeding


def period_starts(
    flow_by_day: dict[datetime.date, str | None], unreadable: set[datetime.date]
) -> list[datetime.date]:
    """Spotting alone is not a period. Ovulation spotting, implantation spotting and breakthrough
    bleeding each forge a false cycle start, which shortens the average and can flip regularity to
    "irregular". A start must reach ``light``, or its next day that opens must.
    Twin of ``detectPeriodStarts`` in web/src/lib/cycle.ts, Android and iOS."""
    bleeding = bleeding_days(flow_by_day, unreadable)
    strong = {day for day, flow in flow_by_day.items() if flow and flow != "spotting"}
    one = datetime.timedelta(days=1)

    def next_open(day: datetime.date) -> datetime.date:
        day += one
        while day in unreadable and day in bleeding:
            day += one
        return day

    return sorted(
        day
        for day in bleeding
        if day - one not in bleeding and (day in strong or next_open(day) in strong)
    )


async def merge_cycle_day(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    logged_on: datetime.date,
    patch: dict,
    principal: Principal,
    reason: str = "record cycle",
    exclude_from_processing: bool | None = None,
    expected_updated_at: Revision = UNCHECKED,
) -> tuple[CycleLog, dict]:
    """Apply a PARTIAL update to a day: decrypt, merge only the keys in ``patch``, re-encrypt.
    Everything not named survives. This is the ONE merge path — the intimacy quick-log and the
    PATCH endpoint both route through it, so there is a single place that can wipe a day.
    ``expected_updated_at``, when given, is checked like ``log_cycle_day``'s."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    entry = await _get_or_create_day(
        session,
        family_id,
        member_id,
        logged_on,
        principal,
        expected_updated_at,
        exclude_from_processing,
    )
    async with open_family_cipher(session, family_id, principal, reason=reason) as cipher:
        payload = decrypt_cycle(cipher, entry)
        payload.update(patch)
        entry.payload_ciphertext = cipher.encrypt_str(
            _serialise(payload),
            context=entry.aad_context("payload_ciphertext"),
            private=bool(entry.exclude_from_processing),
        )
    stamp_revision(entry)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.cycle_create,
        family_id=family_id,
        resource=str(entry.id),
    )
    return entry, {k: payload.get(k) for k in PAYLOAD_FIELDS}


async def set_sexual_activity(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    logged_on: datetime.date,
    activity: str | None,
    principal: Principal,
) -> tuple[CycleLog, dict]:
    """Log ONLY the sexual-activity field for a day, MERGING into any existing cycle entry so a
    day's period/fertility data is never wiped. Powers the standalone intimacy quick-log, which
    is deliberately NOT gated by the menstrual-cycle flag (intercourse is relevant to anyone)."""
    return await merge_cycle_day(
        session,
        family_id=family_id,
        member_id=member_id,
        logged_on=logged_on,
        patch={"sexual_activity": activity},
        principal=principal,
        reason="record intimacy",
    )


async def list_cycle_logs(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    principal: Principal,
    since: datetime.date | None = None,
    until: datetime.date | None = None,
    limit: int = DEFAULT_LIST_LIMIT,
) -> list[tuple[CycleLog, dict]]:
    """Newest-first, bounded. Every row returned is decrypted server-side, so an unbounded read
    re-decrypts a whole history on every page load; the default window covers any chart range
    the clients offer and `since` reaches further back explicitly. `until` is the last day
    read: with the same `since`, the one day a client opens from before its list."""
    stmt = select(CycleLog).where(CycleLog.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(CycleLog.member_id == member_id)
    cutoff = since if since is not None else _today() - datetime.timedelta(days=DEFAULT_WINDOW_DAYS)
    stmt = stmt.where(CycleLog.logged_on >= cutoff)
    if until is not None:
        stmt = stmt.where(CycleLog.logged_on <= until)
    stmt = stmt.order_by(CycleLog.logged_on.desc()).limit(limit)
    rows = list((await session.execute(stmt)).scalars())
    if not rows:
        return []
    out: list[tuple[CycleLog, dict]] = []
    async with open_family_cipher(
        session, family_id, principal, reason="read cycle", for_write=False
    ) as cipher:
        for entry in rows:
            try:
                out.append((entry, decrypt_cycle(cipher, entry)))
            except PrivateSlotUnavailableError:
                if cipher.has_private_key:
                    raise  # a private day while its key is locked is left out
            except Exception as exc:
                # Listed without its content, so nobody takes it for a day with nothing logged.
                reason = _unreadable(cipher, entry, exc)
                if reason is None:
                    raise
                if entry.exclude_from_processing and not cipher.has_private_key:
                    continue  # left out too: damage in its header hides which key it is under
                out.append((entry, {"unreadable": reason}))
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.cycle_read,
        family_id=family_id,
    )
    return out


async def satisfied_cycle_days(
    session: AsyncSession, pairs: set[tuple[uuid.UUID, datetime.date]]
) -> set[tuple[uuid.UUID, datetime.date]]:
    """Of the given ``(member_id, date)`` pairs, the subset where a cycle log already exists
    for that member on that day — i.e. the "log your cycle" reminder is "done" for the day
    (decoupled model; mirrors ``satisfied_sleep_days``)."""
    if not pairs:
        return set()
    members = {m for m, _ in pairs}
    days = {d for _, d in pairs}
    rows = (
        await session.execute(
            select(CycleLog.member_id, CycleLog.logged_on)
            .where(CycleLog.member_id.in_(members), CycleLog.logged_on.in_(days))
            .distinct()
        )
    ).all()
    have = {(mid, day) for mid, day in rows}
    return {p for p in pairs if p in have}
