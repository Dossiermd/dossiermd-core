"""Daily journal: decrypted listing, per-day upsert, and reminder doneness.

The "write your journal" reminder rides the decoupled self-log model
(``SELF_LOG_REMINDER_TYPES``): logging never advances the event; the reminder's
per-day doneness is computed from entries (``satisfied_journal_days``, mirroring
``satisfied_sleep_days``) and the recurring row rolls itself forward.
"""

from __future__ import annotations

import datetime
import json
import uuid
from typing import Literal, NamedTuple

from cryptography.exceptions import InvalidTag
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models.family import FamilyMember, JournalVisibility
from app.models.journal import JournalEntry
from app.security.boundary import open_family_cipher
from app.security.envelope import (
    ENVELOPE_V2_1,
    ENVELOPE_V3,
    FamilyCipher,
    LockedPrivateEpochError,
    PrivateSlotUnavailableError,
)
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.day_revision import same_revision, stamp_revision
from app.services.members import get_member

DEFAULT_WINDOW_DAYS = 90
# Journal listing is ALWAYS bounded. The page size matches the records convention of a
# generous-but-finite default; the max span mirrors Settings.rollup_max_days' 422 behaviour so
# a client that wants more history pages with `before` rather than asking for a decade at once.
DEFAULT_PAGE_SIZE = 200
MAX_PAGE_SIZE = 2000
MAX_WINDOW_DAYS = 3660

# The 409 for linking a login to a person whose journal a DIFFERENT login wrote. Never names
# that login (no email, no id) — the refusal must not tell anyone whose diary it is.
PERSON_RESERVED = (
    "person_reserved: this person kept a private journal under their previous login, "
    "so only that login can be linked to them again"
)
# Worker principals that read EVERY journal: the operator CLI (the data-owner's own escape
# hatch) and "moveout" — the transport that carries a journal to its author; a graduation
# transport must be built under "moveout" too. "graduation" (the graduation caller
# identity, app/api/auth.py) is deliberately NOT listed, so a transport built under it
# carries no journal: don't widen this set, build the transport under "moveout". Any other
# worker — the async export, a future job — gets none: fail closed.
_UNFILTERED_TRANSPORTS = frozenset({"cli", "moveout"})


def journal_access_allowed(
    member: FamilyMember, reader_id: uuid.UUID, *, caregiver: bool, write: bool
) -> bool:
    """The journal rules as one pure predicate.

    ``caregiver`` = the reader holds member role or above in the family; it only matters for
    a person no login has ever claimed.
    """
    author = member.journal_author_user_id or member.user_id  # legacy/unstamped: link = author
    if author is None:
        return caregiver  # rules 3/4 — never claimed: the caregiver's record
    if member.user_id != author:
        return False  # rule 6 SEALED: author detached/deleted, or a different login linked
    if reader_id == author:
        return True  # rule 2
    return not write and member.journal_visibility == JournalVisibility.family  # rule 5


async def require_journal_access(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    write: bool,
) -> FamilyMember:
    """The ONE chokepoint for journal access.

    A journal is private to its author by default. The rules, in the order
    ``journal_access_allowed`` evaluates them (the numbers are the spec's):

      3/4. no login ever linked (never claimed) -> member role+: allow (the caregiver
           keeping the record); viewer: 403
      6.   SEALED — the author's login is no longer this person's login (detached,
           account deleted, or a different login linked) -> 403 for everyone, the author
           included. Checked BEFORE rules 2 and 5: neither the author's id nor a family
           share reopens a sealed journal.
      2.   the caller is the journal's author (and still this person's login)
           -> allow (read and write, any visibility)
      5.   visibility=family -> allow READ only
      7.   otherwise -> 403

    (Rule 1 — "is a member of this family at all" — is the router's
    ``require_family_access``/``require_family_member`` dependency, applied before this.)
    Changing who sees the journal counts as a WRITE.

    Every journal read path — listing, upsert, delete, visibility, export, and anything
    added later — must resolve access here (or through ``journal_access_allowed``) rather
    than re-checking ``user_id``/``journal_visibility`` inline. That duplication is exactly
    how the portable-archive path drifted out of step.
    """
    # Deferred import: app.deps imports schemas which import models — importing it at
    # module scope would close an import cycle through app.api.journal.
    from app.deps import user_can_write

    member = await get_member(session, family_id, member_id)

    # The role only matters for a never-claimed person, so skip the query otherwise.
    caregiver = False
    if (member.journal_author_user_id or member.user_id) is None:
        caregiver = await user_can_write(session, user_id, family_id)
    if journal_access_allowed(member, user_id, caregiver=caregiver, write=write):
        return member
    raise HTTPException(status.HTTP_403_FORBIDDEN, "this journal is private")


async def readable_journal_member_ids(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
) -> list[uuid.UUID]:
    """The members whose journals ``principal`` may read — the bulk form of the rules above.

    Used by the portable-archive exporter so a co-member's export cannot carry someone
    else's private diary. Filtering is derived from
    the principal rather than passed in by each call site, so it is correct by DEFAULT:
    forgetting to opt in cannot reopen the leak.

    A **worker** principal is unfiltered only when it is an allow-listed transport
    (``_UNFILTERED_TRANSPORTS``: the operator CLI and ``worker("moveout")``, under which a
    move-out or graduation transport must be built to carry the journal to its author).
    ``worker("graduation")`` is deliberately NOT listed (see the constant). Every other
    worker gets NO journals — an unknown background job must never read every adult's
    diary. (Backup/restore never read journals through here: the encrypted backup keeps
    every row as ciphertext.)
    """
    from app.models.audit import ActorType

    if principal.actor_type is not ActorType.user:
        if principal.actor_id not in _UNFILTERED_TRANSPORTS:
            return []
        return list(
            (
                await session.execute(
                    select(FamilyMember.id).where(FamilyMember.family_id == family_id)
                )
            ).scalars()
        )

    try:
        reader = uuid.UUID(principal.actor_id)
    except (ValueError, AttributeError, TypeError):  # pragma: no cover - defensive
        return []

    members = list(
        (
            await session.execute(select(FamilyMember).where(FamilyMember.family_id == family_id))
        ).scalars()
    )
    # A caregiver's reach over a never-claimed person needs the role check, which the
    # caller's membership supplies — computed once for the whole family.
    from app.deps import user_can_write

    can_write = await user_can_write(session, reader, family_id)
    return [
        m.id for m in members if journal_access_allowed(m, reader, caregiver=can_write, write=False)
    ]


async def has_journal(session: AsyncSession, member_id: uuid.UUID) -> bool:
    """Whether at least one journal entry exists for this person (Tier-0 existence only)."""
    found = (
        await session.execute(
            select(JournalEntry.id).where(JournalEntry.member_id == member_id).limit(1)
        )
    ).first()
    return found is not None


async def journal_claim_blocked(
    session: AsyncSession, member: FamilyMember, user_id: uuid.UUID | None
) -> bool:
    """Would linking ``user_id`` (None = a brand-new account) to ``member`` hand a journal
    another login wrote to someone else? Only when there is something to hand over."""
    author = member.journal_author_user_id
    return author is not None and author != user_id and await has_journal(session, member.id)


async def claim_journal_for(
    session: AsyncSession, member: FamilyMember, user_id: uuid.UUID
) -> None:
    """The journal half of linking a login to a person — call on EVERY claim path, BEFORE
    ``member.user_id = user_id``.

    A journal written under a different login stays that login's: 409 ``PERSON_RESERVED``.
    When that login wrote nothing, authorship moves to the claimant. Claiming always starts
    the journal private — sharing your own diary must be YOUR decision, never
    inherited from a caregiver or a previous login.
    """
    if await journal_claim_blocked(session, member, user_id):
        raise HTTPException(status.HTTP_409_CONFLICT, PERSON_RESERVED)
    if member.journal_author_user_id is not None:
        # The previous login wrote nothing (or IS this login): authorship moves here.
        member.journal_author_user_id = user_id
    member.journal_visibility = JournalVisibility.private


async def release_unused_journal(session: AsyncSession, member: FamilyMember) -> None:
    """Call right AFTER a login is detached from ``member`` — membership removal
    (``api/units.remove_membership``) and move-out (``services/moveout.move_out_member``).

    Sealing a journal with NO entries protects nothing, and would stop caregivers ever
    keeping one for the now-managed person — so an empty journal's author is cleared and it
    becomes the caregivers' record again. A journal with entries stays sealed; a person
    still linked to a login is left alone.
    """
    if (
        member.user_id is None
        and member.journal_author_user_id is not None
        and not await has_journal(session, member.id)
    ):
        member.journal_author_user_id = None


def decrypt_journal(cipher: FamilyCipher, entry: JournalEntry) -> dict:
    if not entry.payload_ciphertext:
        return {}
    return json.loads(
        cipher.decrypt_str(
            entry.payload_ciphertext, context=entry.aad_context("payload_ciphertext")
        )
    )


def unreadable_reason(
    cipher: FamilyCipher, entry: JournalEntry, exc: Exception
) -> Literal["damaged", "locked"] | None:
    """Why ``decrypt_journal`` could not open a stored entry, None when ``exc`` is about something
    else and must propagate (a request that still has to unlock the family is an HTTP 428).

    ``damaged`` only when no key opens it: it failed under the family's CURRENT key, or it opened
    and is not an entry. An entry under another key epoch or an ungranted private key, or one the
    cipher refused without trying a key, is ``locked``: a key for it may still exist, so it is
    never offered for replacement."""
    if isinstance(exc, LockedPrivateEpochError | PrivateSlotUnavailableError):
        return "locked"
    if isinstance(exc, InvalidTag):
        blob = entry.payload_ciphertext
        if blob[0] == ENVELOPE_V2_1:
            tried = int.from_bytes(blob[2:4], "big") == cipher.key_epoch
        else:
            # A strict cipher tries its key only on versioned blobs; a batch key may not be loaded.
            tried = blob[0] != ENVELOPE_V3 and (blob[0] in (1, 2) or not cipher.strict_versioned)
        return "damaged" if tried else "locked"
    return "damaged" if isinstance(exc, ValueError) else None


async def list_journal_entries(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    principal: Principal,
    *,
    start: datetime.date | None = None,
    end: datetime.date | None = None,
    before: datetime.date | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
) -> list[tuple[JournalEntry, dict]]:
    """Decrypted entries, newest-first, ALWAYS bounded.

    With neither bound given the window defaults to the last ``DEFAULT_WINDOW_DAYS`` days.
    ``before`` is a keyset cursor — strictly older than that date — so a client walks history
    in pages instead of asking for all of it; ``limit`` caps the page.

    A span wider than ``MAX_WINDOW_DAYS`` is refused (422). That matters because the 90-day
    default only applied when BOTH bounds were absent, so an explicit ``start`` far in the
    past disabled the only bound and selected + AES-GCM-decrypted every row the person had
    ever written, on the event loop.
    """
    if start is None and end is None:
        start = datetime.date.today() - datetime.timedelta(days=DEFAULT_WINDOW_DAYS)
    span_end = end or datetime.date.today()
    if start is not None and (span_end - start).days > MAX_WINDOW_DAYS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"window too wide — at most {MAX_WINDOW_DAYS} days; page with `before` instead",
        )
    stmt = select(JournalEntry).where(JournalEntry.family_id == family_id)
    if member_id is not None:
        stmt = stmt.where(JournalEntry.member_id == member_id)
    if start is not None:
        stmt = stmt.where(JournalEntry.entry_date >= start)
    if end is not None:
        stmt = stmt.where(JournalEntry.entry_date <= end)
    if before is not None:
        stmt = stmt.where(JournalEntry.entry_date < before)
    rows = list(
        (
            await session.execute(
                stmt.order_by(JournalEntry.entry_date.desc()).limit(max(1, limit))
            )
        ).scalars()
    )
    if not rows:
        return []
    out: list[tuple[JournalEntry, dict]] = []
    async with open_family_cipher(
        session, family_id, principal, reason="read journal", for_write=False
    ) as cipher:
        for entry in rows:
            try:
                out.append((entry, decrypt_journal(cipher, entry)))
            except Exception as exc:
                # The day is listed without its content, so nobody takes it for an empty one.
                reason = unreadable_reason(cipher, entry, exc)
                if reason is None:
                    raise
                out.append((entry, {"unreadable": reason}))
    return out


class JournalEntryConflictError(Exception):
    """The day changed since the caller read it: its revision is not the one the write named.
    The route answers 409 ``journal_entry_conflict`` and writes nothing."""


class JournalEntryUnreadableError(Exception):
    """The stored entry can't be opened, and the write did not say it means to replace it (or it is
    only locked). The route answers 409 ``journal_entry_unreadable`` and writes nothing."""


async def journal_day_revision(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID, entry_date: datetime.date
) -> datetime.datetime | None:
    """The saved day's revision, None when no entry is saved. Call under the family crypto lock."""
    entry = await _select_entry(session, family_id, member_id, entry_date)
    return entry.updated_at if entry else None


async def entry_to_delete(
    session: AsyncSession,
    family_id: uuid.UUID,
    entry_id: uuid.UUID,
    expected_updated_at: datetime.datetime,
) -> JournalEntry | None:
    """The entry, read again under the family crypto lock so a save can't slip in between, None
    when it is gone. Raises ``JournalEntryConflictError`` when it is not the version named."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    entry = await session.get(JournalEntry, entry_id, populate_existing=True)
    if entry is not None and not same_revision(entry.updated_at, expected_updated_at):
        raise JournalEntryConflictError
    return entry


async def _select_entry(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    entry_date: datetime.date,
) -> JournalEntry | None:
    """The (person, day) lookup — its own function so the conflict-recovery path in
    ``upsert_journal_entry`` can be exercised by a test (the real race is not reproducible
    against the single-connection SQLite harness)."""
    return (
        await session.execute(
            select(JournalEntry)
            .where(
                JournalEntry.family_id == family_id,
                JournalEntry.member_id == member_id,
                JournalEntry.entry_date == entry_date,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def upsert_journal_entry(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    entry_date: datetime.date,
    payload: dict,
    principal: Principal,
    expected_updated_at: datetime.datetime | None,
    replace_unreadable: bool = False,
) -> JournalEntry:
    """One entry per person per day — saving again replaces that day's content.

    A replace is only safe over the version the caller saw, so ``expected_updated_at`` must be the
    stored entry's revision (None: no entry was saved). Anything else raises
    ``JournalEntryConflictError`` before a write. A stored entry that can't be opened is replaced
    only with ``replace_unreadable``, and never while it is merely locked."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    entry = await _select_entry(session, family_id, member_id, entry_date)
    if not same_revision(entry.updated_at if entry else None, expected_updated_at):
        raise JournalEntryConflictError
    replaces = entry is not None
    if entry is None:
        # The lookup above and this INSERT are not atomic, so two devices saving the same day
        # can both see "no row" and both insert — against a hard UNIQUE(member_id, entry_date)
        # that is an IntegrityError, i.e. a 500 on an ordinary save. Do the INSERT inside a
        # SAVEPOINT so a conflict can be rolled back without poisoning the outer transaction
        # (which already carries this request's audit rows). The caller saw no entry and now
        # there is one, so this is a conflict like any other.
        #
        # The savepoint MUST be opened before `session.add`: begin_nested() autoflushes, so
        # adding first would fire the INSERT outside the try and raise past this handler.
        nested = await session.begin_nested()
        entry = JournalEntry(
            family_id=family_id,
            member_id=member_id,
            entry_date=entry_date,
            payload_ciphertext=b"",
        )
        session.add(entry)
        try:
            await session.flush()  # assign the id the AAD binds to
        except IntegrityError:
            await nested.rollback()
            raise JournalEntryConflictError from None
        await nested.commit()
    async with open_family_cipher(session, family_id, principal, reason="write journal") as cipher:
        if replaces:
            try:
                decrypt_journal(cipher, entry)
                reason = None
            except Exception as exc:
                reason = unreadable_reason(cipher, entry, exc)
                if reason is None:
                    raise
            if reason is not None and not (replace_unreadable and reason == "damaged"):
                raise JournalEntryUnreadableError
            if reason is None and replace_unreadable:
                # It opens after all: the person agreed to replace something they could not see.
                raise JournalEntryConflictError
        entry.payload_ciphertext = cipher.encrypt_str(
            json.dumps(payload),
            context=entry.aad_context("payload_ciphertext"),
            private=cipher.strict_versioned,
        )
    stamp_revision(entry)
    return entry


class JournalWords(NamedTuple):
    """One saved entry's words in their other form: plain while the journal is shared with the
    family, sealed by the author's device while it is private."""

    entry_id: uuid.UUID
    expected_updated_at: datetime.datetime
    text: str | None
    encrypted_text: str | None


async def swap_journal_words(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    author_id: uuid.UUID,
    words: list[JournalWords],
    principal: Principal,
) -> list[uuid.UUID]:
    """Store the same words in the other form and return the entries left as they were: changed
    since, unreadable, or already in that form. Call under the family crypto lock, after the
    access and visibility checks.

    Mood, tags, links and the revision stay: the entry says what it said before, so an open
    editor or a queued phone edit must not be refused over it."""
    rows = {
        row.id: row
        for row in (
            await session.execute(
                select(JournalEntry)
                .where(
                    JournalEntry.family_id == family_id,
                    JournalEntry.member_id == member_id,
                    JournalEntry.id.in_([w.entry_id for w in words]),
                )
                .execution_options(populate_existing=True)
            )
        ).scalars()
    }
    kept: list[uuid.UUID] = []
    async with open_family_cipher(session, family_id, principal, reason="write journal") as cipher:
        for item in words:
            entry = rows.get(item.entry_id)
            if entry is None or not same_revision(entry.updated_at, item.expected_updated_at):
                kept.append(item.entry_id)
                continue
            try:
                payload = decrypt_journal(cipher, entry)
            except Exception as exc:
                if unreadable_reason(cipher, entry, exc) is None:
                    raise
                kept.append(item.entry_id)
                continue
            if bool(payload.get("encrypted_text")) == (item.encrypted_text is not None):
                kept.append(item.entry_id)
                continue
            payload.pop("encrypted_text", None)
            payload.pop("author_user_id", None)
            payload["text"] = item.text or ""
            if item.encrypted_text is not None:
                payload["encrypted_text"] = item.encrypted_text
                payload["author_user_id"] = str(author_id)
            entry.payload_ciphertext = cipher.encrypt_str(
                json.dumps(payload),
                context=entry.aad_context("payload_ciphertext"),
                private=cipher.strict_versioned,
            )
            # Written as it was, or the column's own now() would move the revision.
            flag_modified(entry, "updated_at")
    return kept


async def satisfied_journal_days(
    session: AsyncSession, pairs: set[tuple[uuid.UUID, datetime.date]]
) -> set[tuple[uuid.UUID, datetime.date]]:
    """Of the given ``(member_id, date)`` pairs, the subset where a journal entry
    already exists for that member on that date — the "write your journal" reminder
    is done for the day (decoupled model; mirrors ``satisfied_sleep_days``)."""
    if not pairs:
        return set()
    members = {m for m, _ in pairs}
    days = {d for _, d in pairs}
    rows = (
        await session.execute(
            select(JournalEntry.member_id, JournalEntry.entry_date)
            .where(JournalEntry.member_id.in_(members), JournalEntry.entry_date.in_(days))
            .distinct()
        )
    ).all()
    have = {(mid, day) for mid, day in rows}
    return {p for p in pairs if p in have}
