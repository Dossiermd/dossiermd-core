"""Daily journal endpoints — a private diary entry per person per day.

Journal entries are Tier-1 and DELIBERATELY excluded from every report/share egress
(the drug-use-notes privacy stance): there is no report section, no share path, and
they stay out of the RAG index. The "write your journal" reminder is a recurring
``journal`` calendar event on the decoupled self-log model.
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    require_family_access,
    require_family_member,
    require_locked_family_member,
)
from app.models.audit import ActorType, AuditAction
from app.models.family import JournalVisibility
from app.models.journal import JournalEntry
from app.models.record import MedicalRecord
from app.models.schedule import EventType
from app.realtime import publish_change
from app.schemas import (
    IdempotentReplayOut,
    JournalEntryOut,
    JournalEntryUpsert,
    JournalVisibilityOut,
    JournalVisibilityUpdate,
    JournalWordsOut,
    JournalWordsUpdate,
)
from app.security.envelope import validate_journal_ciphertext
from app.security.locks import acquire_family_crypto_lock
from app.security.tno_metadata import is_tno_v3_family
from app.services.cost_admission import admit_journal_words
from app.services.idempotency import queue_endpoint, reserve_idempotent
from app.services.journal import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    JournalEntryConflictError,
    JournalEntryUnreadableError,
    JournalWords,
    entry_to_delete,
    list_journal_entries,
    require_journal_access,
    satisfied_journal_days,
    swap_journal_words,
    upsert_journal_entry,
)
from app.services.measurement import require_keys_to_replace
from app.services.schedule import has_self_log_reminder_notifications

router = APIRouter(prefix="/families/{family_id}", tags=["journal"])

MAX_LINKED_RECORDS = 20


def _out(entry: JournalEntry, payload: dict) -> JournalEntryOut:
    raw_author = payload.get("author_user_id")
    author_uid: uuid.UUID | None = None
    if isinstance(raw_author, str) and raw_author:
        try:
            author_uid = uuid.UUID(raw_author)
        except ValueError:
            author_uid = None
    return JournalEntryOut(
        id=entry.id,
        member_id=entry.member_id,
        entry_date=entry.entry_date,
        text=payload.get("text") or "",
        encrypted_text=payload.get("encrypted_text"),
        author_user_id=author_uid,
        mood=payload.get("mood"),
        tags=payload.get("tags") or [],
        record_ids=payload.get("record_ids") or [],
        updated_at=entry.updated_at,
        unreadable=payload.get("unreadable"),
    )


def journal_conflict(kept: str = "Nothing was replaced.") -> HTTPException:
    # No journal content in the answer: phones keep a refusal's body on the device, and the
    # client re-reads the entry it may open.
    return HTTPException(
        status.HTTP_409_CONFLICT,
        detail={
            "code": "journal_entry_conflict",
            "message": f"This entry changed since you opened it. {kept}",
        },
    )


def journal_unreadable() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        detail={
            "code": "journal_entry_unreadable",
            "message": "The saved entry for this day can't be opened. Nothing was replaced.",
        },
    )


@router.get("/journal-entries", response_model=list[JournalEntryOut])
async def get_entries(
    family_id: uuid.UUID,
    member_id: uuid.UUID = Query(...),
    start: datetime.date | None = Query(default=None),
    end: datetime.date | None = Query(default=None),
    before: datetime.date | None = Query(
        default=None, description="Keyset cursor — return entries strictly older than this day."
    ),
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[JournalEntryOut]:
    """Decrypted entries, newest-first, always bounded (default: last 90 days).

    Page through longer history with `before` + `limit` rather than widening `start`: a span
    past `MAX_WINDOW_DAYS` is 422'd, because an unbounded window decrypts every entry the
    person has ever written in one request.
    """
    await require_journal_access(session, family_id, member_id, current.user.id, write=False)
    pairs = await list_journal_entries(
        session,
        family_id,
        member_id,
        current.principal,
        start=start,
        end=end,
        before=before,
        limit=limit,
    )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.journal_read,
        family_id=family_id,
        resource=str(member_id),
    )
    await session.commit()
    return [_out(e, p) for e, p in pairs]


@router.put(
    "/journal-entries",
    response_description="Original create result or previously committed acknowledgement",
    response_model=JournalEntryOut | IdempotentReplayOut,
)
async def put_entry(
    family_id: uuid.UUID,
    req: JournalEntryUpsert,
    request: Request,
    current: CurrentUser = Depends(require_locked_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> JournalEntryOut | JSONResponse:
    """Upsert the entry for (person, day) — saving again replaces that day's content, and only
    over the version named by ``expected_updated_at`` (else 409 ``journal_entry_conflict``)."""
    # The receipt is read before the revision, so the replay of a write that already committed is
    # acknowledged rather than refused against the revision it made itself.
    # A PUT answers 200, so the replay must too.
    reservation = await reserve_idempotent(
        session,
        request,
        current.user.id,
        queue_endpoint("journal_entry", family_id),
        subject={JournalEntry.member_id: req.member_id},
        status_code=status.HTTP_200_OK,
    )
    if isinstance(reservation, JSONResponse):
        return reservation
    # Sharing a journal grants READ only — a co-member never writes in someone else's
    # diary, even when it is shared with the family.
    member = await require_journal_access(
        session, family_id, req.member_id, current.user.id, write=True
    )
    # Only keep condition/record links that are this member's OWN records (no IDOR, no
    # cross-member leakage). Order is preserved by the client's list.
    valid_record_ids: list[str] = []
    if req.record_ids:
        wanted = list(dict.fromkeys(req.record_ids))[:MAX_LINKED_RECORDS]
        found = set(
            (
                await session.execute(
                    select(MedicalRecord.id).where(
                        MedicalRecord.id.in_(wanted),
                        MedicalRecord.family_id == family_id,
                        MedicalRecord.member_id == req.member_id,
                    )
                )
            ).scalars()
        )
        valid_record_ids = [str(r) for r in wanted if r in found]
    is_claimed = (member.journal_author_user_id or member.user_id) is not None
    text = req.text.strip()
    enc_text = (req.encrypted_text or "").strip() or None
    if text and is_claimed and await is_tno_v3_family(session, family_id):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "journal entries must be client-encrypted (0x04) in client-key mode",
        )
    if enc_text is not None:
        if not is_claimed:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "unclaimed journals must remain shared with family caregivers until claimed",
            )
        try:
            validate_journal_ciphertext(enc_text)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        text = ""  # Never persist plaintext prose alongside 0x04 client-only ciphertext.
    tags = [t.strip()[:40] for t in (req.tags or []) if t.strip()][:10]
    # A wholly-empty entry is meaningless — require text, a mood, a tag, or a condition.
    if not text and enc_text is None and req.mood is None and not tags and not valid_record_ids:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "entry is empty")
    payload: dict[str, object] = {
        "text": text,
        "mood": req.mood,
        "tags": tags,
        "record_ids": valid_record_ids,
    }
    if enc_text is not None:
        payload["encrypted_text"] = enc_text
        payload["author_user_id"] = str(current.user.id)
    notifications_changed = await has_self_log_reminder_notifications(
        session, family_id, req.member_id, EventType.journal, {req.entry_date}
    ) and not await satisfied_journal_days(session, {(req.member_id, req.entry_date)})
    try:
        entry = await upsert_journal_entry(
            session,
            family_id=family_id,
            member_id=req.member_id,
            entry_date=req.entry_date,
            payload=payload,
            principal=current.principal,
            expected_updated_at=req.expected_updated_at,
            replace_unreadable=req.replace_unreadable,
        )
    except JournalEntryConflictError:
        raise journal_conflict() from None
    except JournalEntryUnreadableError:
        raise journal_unreadable() from None
    if reservation is not None:
        reservation.resource_id = entry.id
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.journal_update,
        family_id=family_id,
        resource=str(req.member_id),
        reason=str(req.entry_date),
    )
    await session.commit()
    await publish_change(redis, family_id, "journal")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")
    return _out(entry, payload)


@router.delete("/journal-entries/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entry(
    family_id: uuid.UUID,
    entry_id: uuid.UUID,
    expected_updated_at: datetime.datetime = Query(
        description="The `updated_at` of the entry the person saw when they chose to delete it."
    ),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Delete the entry, and only the version named by ``expected_updated_at`` (else 409
    ``journal_entry_conflict``)."""
    entry = await session.get(JournalEntry, entry_id)
    if entry is None or entry.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "entry not found")
    await require_journal_access(session, family_id, entry.member_id, current.user.id, write=True)
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``). After the
    # journal access check, so a caller without it does not learn the family's lock state.
    await require_keys_to_replace(session, family_id)
    try:
        entry = await entry_to_delete(session, family_id, entry_id, expected_updated_at)
    except JournalEntryConflictError:
        raise journal_conflict("Nothing was deleted.") from None
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "entry not found")
    notifications_changed = await has_self_log_reminder_notifications(
        session, family_id, entry.member_id, EventType.journal, {entry.entry_date}
    )
    await session.delete(entry)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.journal_delete,
        family_id=family_id,
        resource=str(entry.member_id),
        reason=str(entry.entry_date),
    )
    await session.commit()
    await publish_change(redis, family_id, "journal")
    if notifications_changed:
        await publish_change(redis, family_id, "notifications")


@router.patch("/members/{member_id}/journal-visibility", response_model=JournalVisibilityOut)
async def set_journal_visibility(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: JournalVisibilityUpdate,
    current: CurrentUser = Depends(require_locked_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> JournalVisibilityOut:
    """Open this person's journal to the family, or close it again. **Author only.**

    Deliberately its own endpoint rather than a field on the general member PATCH — that
    one is callable by admins, and the whole point of journal privacy is that a unit owner/admin
    CANNOT open another adult's diary. A caregiver may set it while the person is still
    unclaimed; claiming resets it to private (``journal.claim_journal_for``).
    """
    # Changing who sees a journal is a WRITE: rule 2 (the author) or rule 3 (caregiver of a
    # never-claimed person) — never rule 5 (being allowed to read a shared journal must not
    # let you re-share it), and never on a sealed journal. The one chokepoint decides.
    member = await require_journal_access(
        session, family_id, member_id, current.user.id, write=True
    )

    member.journal_visibility = req.journal_visibility
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.journal_update,
        family_id=family_id,
        resource=str(member_id),
        reason=f"visibility:{req.journal_visibility.value}",
    )
    await session.commit()
    await publish_change(redis, family_id, "members")
    await publish_change(redis, family_id, "journal")
    return JournalVisibilityOut(member_id=member_id, journal_visibility=member.journal_visibility)


@router.post("/members/{member_id}/journal-words", response_model=JournalWordsOut)
async def save_journal_words(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    req: JournalWordsUpdate,
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> JournalWordsOut:
    """Save the words of the caller's own entries again after the journal was shared with the
    family, or made private again. **Author only.**

    The only way plain words of a sealed journal reach the server: every ordinary save stays
    sealed. The words must fit who may read the journal now, else 409
    ``journal_visibility_changed`` and nothing is stored."""
    await admit_journal_words(redis, family_id)
    # Before the visibility is read, so a switch to private can't slip in before the words land.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    member = await require_journal_access(
        session, family_id, member_id, current.user.id, write=True
    )
    if member.user_id != current.user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the author can do this")
    shared = member.journal_visibility == JournalVisibility.family
    if any((item.text is not None) != shared for item in req.entries):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={
                "code": "journal_visibility_changed",
                "message": "Who can see this journal changed. Nothing was saved.",
            },
        )
    for item in req.entries:
        if item.encrypted_text is not None:
            try:
                validate_journal_ciphertext(item.encrypted_text)
            except ValueError as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    skipped = await swap_journal_words(
        session,
        family_id=family_id,
        member_id=member_id,
        author_id=current.user.id,
        words=[
            JournalWords(i.id, i.expected_updated_at, i.text, i.encrypted_text) for i in req.entries
        ],
        principal=current.principal,
    )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user.id),
        action=AuditAction.journal_update,
        family_id=family_id,
        resource=str(member_id),
        reason=f"words:{member.journal_visibility.value}",
    )
    await session.commit()
    await publish_change(redis, family_id, "journal")
    return JournalWordsOut(skipped_ids=skipped)
