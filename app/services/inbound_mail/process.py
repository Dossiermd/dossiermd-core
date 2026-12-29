# app/services/inbound_mail/process.py
"""The inbound-mail worker job — AI-queue kind ``inbound_mail``.

Order matters and is the security contract:
  1. structural split (headers + part names/sizes only, sandboxed)  — every item
  2. sender trust (our own DKIM check), skipped once the user accepted the item
     → not trusted: HELD with a minimal summary; nothing is read, nothing reaches AI
  3. ``#private`` in the subject → Tier-2: part list only, no extraction/suggestion/AI
  4. full split → ClamAV → password check → text → lab hint → person → .ics + AI proposals
  5. encrypted summary, status READY, one user-scoped bell row (no text), realtime events

The family cipher is opened only for crypto steps; parsing runs outside it. A failure raises
and the AI queue retries (MAX_ATTEMPTS), then ``mark_failed`` flips the item to FAILED."""

from __future__ import annotations

import datetime
import json
import uuid
from dataclasses import astuple, replace
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_job import AiJob
from app.models.document import DocumentType
from app.models.family import FamilyMember
from app.models.inbound_mail import InboundMessage, InboundStatus, SenderTrust
from app.models.schedule import Notification
from app.models.user import User
from app.realtime import publish_change
from app.schemas.inbound_mail import InboundSummary, InboxPartOut, InboxProposalOut
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.documents import extract_text_isolated, probe_protection_isolated
from app.services.inbound_mail.appointments import extract_free_text, match_events
from app.services.inbound_mail.constants import (
    AI_TEXT_MAX,
    INBOUND_PRINCIPAL,
    KIND_INBOUND_MAIL,
    MAX_MIME_PARTS,
    MAX_PROPOSALS,
    PRIVATE_TAG,
)
from app.services.inbound_mail.gate import inbound_eligibility
from app.services.inbound_mail.health import note_drops
from app.services.inbound_mail.person_match import suggest_person
from app.services.inbound_mail.senders import confirmed_addresses
from app.services.inbound_mail.split_sandbox import parse_ics_isolated, split_isolated
from app.services.inbound_mail.storage import decrypt_raw
from app.services.inbound_mail.trust import classify
from app.services.inbound_mail.types import MemberRef, Proposal, SplitPart, SplitResult
from app.services.malware import MalwareFound, ScanInconclusive, get_email_in_scanner
from app.services.parser_algorithms import extract_candidates_isolated
from app.services.processing_names import processing_name as opaque_processing_name
from parser_runner.contract import ParserCode, ParserFailure

if TYPE_CHECKING:
    from app.services.ai_queue import AiJobClaim

NOTIFY_READY = "inbox"
NOTIFY_HELD = "inbox_held"
_RUNNABLE = (InboundStatus.received, InboundStatus.processing)


def _today() -> datetime.date:
    return datetime.datetime.now(tz=datetime.UTC).date()


# --- the encrypted summary ----------------------------------------------------------------


def encrypt_summary(cipher: FamilyCipher, msg: InboundMessage, summary: InboundSummary) -> bytes:
    cipher.assert_usable(for_write=True)
    if cipher.family_id != str(msg.family_id):
        raise PermissionError("cipher belongs to another family")
    return cipher.encrypt_str(
        summary.model_dump_json(), context=msg.aad_context("summary_ciphertext")
    )


def decrypt_summary(cipher: FamilyCipher, msg: InboundMessage, blob: bytes) -> InboundSummary:
    data = json.loads(cipher.decrypt_str(blob, context=msg.aad_context("summary_ciphertext")))
    # A summary stored before the part cap may list more parts; keep the first ones
    # rather than fail the whole Inbox.
    if isinstance(data, dict) and isinstance(data.get("parts"), list):
        data["parts"] = data["parts"][: MAX_MIME_PARTS + 1]
    return InboundSummary.model_validate(data)


async def load_summary(
    session: AsyncSession,
    msg: InboundMessage,
    *,
    principal: Principal = INBOUND_PRINCIPAL,
    reason: str = "read forwarded email summary",
) -> InboundSummary:
    """Decrypt an item's summary. ``summary_ciphertext`` is deferred, so it is read with an
    explicit column select (a lazy load would raise under async)."""
    stored = select(InboundMessage.summary_ciphertext).where(InboundMessage.id == msg.id)
    if not await session.scalar(stored):
        return InboundSummary()
    async with open_family_cipher(
        session, msg.family_id, principal, reason=reason, for_write=False
    ) as cipher:
        # Read again under the family lock, which opening the keys took: they may have changed.
        blob = await session.scalar(stored)
        return decrypt_summary(cipher, msg, blob) if blob else InboundSummary()


async def load_matched_summary(
    session: AsyncSession,
    msg: InboundMessage,
    *,
    principal: Principal,
    reason: str,
    today: datetime.date,
) -> InboundSummary:
    """The summary as its owner opens it, each proposal linked to the appointment it is about.
    Matching compares the words of appointments, which the worker has no key to read. Filing
    changes only the appointment the owner's request names."""
    summary = await load_summary(session, msg, principal=principal, reason=reason)
    member_id = summary.suggestion_member_id or await owner_member_id(
        session, msg.family_id, msg.owner_user_id
    )
    if not summary.proposals or member_id is None:
        return summary
    async with open_family_cipher(
        session, msg.family_id, principal, reason="match forwarded appointments", for_write=False
    ) as cipher:
        matched = await match_events(
            session,
            cipher,
            family_id=msg.family_id,
            member_id=member_id,
            proposals=[
                Proposal(
                    **p.model_dump(),
                    uid_hash=summary.proposal_uid_hashes.get(p.proposal_id),
                    visit_on=summary.proposal_visits_on.get(p.proposal_id),
                )
                for p in summary.proposals
            ],
            today=today,
        )
    summary.proposals = [_proposal_out(p) for p in matched]
    return summary


# --- helpers -------------------------------------------------------------------------------


async def owner_member_id(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID
) -> uuid.UUID | None:
    """The login's own person in this family (never trust the stored is_self alone)."""
    return (
        await session.execute(
            select(FamilyMember.id)
            .where(FamilyMember.family_id == family_id, FamilyMember.user_id == user_id)
            .order_by(FamilyMember.is_self.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _members(session: AsyncSession, family_id: uuid.UUID) -> list[MemberRef]:
    rows = (
        await session.execute(select(FamilyMember).where(FamilyMember.family_id == family_id))
    ).scalars()
    return [
        MemberRef(id=m.id, display_name=m.display_name, birth_date=m.birth_date, user_id=m.user_id)
        for m in rows
    ]


def _part_out(part: SplitPart, **extra: Any) -> InboxPartOut:
    return InboxPartOut(
        part_id=part.part_id,
        filename=part.filename,
        content_type=part.content_type,
        size=part.size,
        kind=part.kind,
        drop_reason=part.drop_reason,
        **extra,
    )


def _proposal_out(p: Proposal) -> InboxProposalOut:
    return InboxProposalOut(
        proposal_id=p.proposal_id,
        kind=p.kind,
        date=p.date,
        time=p.time,
        end_time=p.end_time,
        tz=p.tz,
        title=p.title,
        clinician=p.clinician,
        location=p.location,
        confidence=p.confidence,
        source=p.source,
        match_event_id=p.match_event_id,
    )


def _prefer_ics_proposals(proposals: list[Proposal]) -> list[Proposal]:
    """Keep ICS provenance when text describes the same wall-clock appointment, and one
    proposal for an invite that is in the email twice (inline and as a file)."""
    ics_slots = {(p.date, p.time) for p in proposals if p.source == "ics"}
    seen: set[tuple[object, ...]] = set()
    out: list[Proposal] = []
    for p in proposals:
        if p.source == "text" and (p.date, p.time) in ics_slots:
            continue
        same = astuple(replace(p, proposal_id=""))
        if p.uid_hash and same in seen:
            continue
        seen.add(same)
        out.append(p)
    return out


def _structural_summary(split: SplitResult) -> InboundSummary:
    """Held / private items: who, what, when and the part list — never the body."""
    return InboundSummary(
        from_address=split.from_address,
        original_from=split.original_from,
        subject=split.subject[:998] or None,
        sent_at=split.original_sent_at or split.sent_at,
        body_text="",
        parts=[_part_out(p) for p in split.parts],
    )


async def _password_needed(part: SplitPart, data: bytes, *, family_id: uuid.UUID) -> bool:
    result = await probe_protection_isolated(
        data, family_id=family_id, content_type=part.content_type, name_hint=part.filename
    )
    return result.needs_password


async def _claimed_item(
    session: AsyncSession, family_id: uuid.UUID, message_id: uuid.UUID, claim: AiJobClaim | None
) -> InboundMessage | None:
    """Short guarded phases use family → job → item lock order, like explanations.

    The sweep holds only the job row; no family lock is ever taken from its failure path.
    Refresh the ORM state: expire_on_commit=False otherwise retains a purged item's status.
    """
    if claim is None:
        return None
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    job = await session.scalar(
        select(AiJob)
        .where(AiJob.id == claim.job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        job is None
        or job.family_id != family_id
        or job.kind != KIND_INBOUND_MAIL
        or job.status != "running"
        or job.attempts != claim.attempt
        or (job.payload or {}).get("message_id") != str(message_id)
    ):
        return None
    msg = await session.scalar(
        select(InboundMessage)
        .where(InboundMessage.id == message_id, InboundMessage.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if msg is None or msg.status not in _RUNNABLE:
        return None
    return msg


async def _policy_allows(session: AsyncSession, msg: InboundMessage) -> bool:
    return (
        await inbound_eligibility(
            session,
            user_id=msg.owner_user_id,
            family_id=msg.family_id,
            address_id=msg.address_id,
            via=msg.via,
        )
    ).allowed


async def _pause_for_policy(
    session: AsyncSession,
    family_id: uuid.UUID,
    message_id: uuid.UUID,
    claim: AiJobClaim | None,
    redis: Any | None,
) -> str:
    # Roll back phase work, including key-read audits; never overwrite a concurrent purge.
    await session.rollback()
    current = await _claimed_item(session, family_id, message_id, claim)
    if current is None:
        await session.rollback()
        return "superseded"
    current.status = InboundStatus.policy_paused
    # No worker reads a paused item: its transient staging copy goes now.
    current.worker_staging_envelope = None
    await session.commit()
    await publish_change(redis, family_id, "inbox")
    return "policy_paused"


async def _policy_checkpoint(
    session: AsyncSession,
    family_id: uuid.UUID,
    message_id: uuid.UUID,
    claim: AiJobClaim | None,
    redis: Any | None,
) -> str | None:
    current = await _claimed_item(session, family_id, message_id, claim)
    if current is None:
        await session.rollback()
        return "superseded"
    if not await _policy_allows(session, current):
        return await _pause_for_policy(session, family_id, message_id, claim, redis)
    await session.commit()  # Parsing, scanner and AI calls run without transaction locks.
    return None


def _processing_name(part: SplitPart) -> str:
    return opaque_processing_name(part.filename, part.content_type)


async def _finish(
    session: AsyncSession,
    msg: InboundMessage,
    summary: InboundSummary,
    status: InboundStatus,
    redis: Any | None,
    claim: AiJobClaim | None,
    *,
    sender_trust: SenderTrust | None,
    is_private: bool,
) -> str:
    family_id, message_id = msg.family_id, msg.id
    # Never mutate the long-lived ORM object before refreshing/locking it. An autoflush
    # here would write stale processing data before the terminal-state/claim fence.
    current = await _claimed_item(session, family_id, message_id, claim)
    if current is None:
        await session.rollback()
        return "superseded"
    if not await _policy_allows(session, current):
        return await _pause_for_policy(session, family_id, message_id, claim, redis)
    owner_member = await owner_member_id(session, family_id, current.owner_user_id)
    from app.security.boundary import open_public_family_cipher

    # Processing an outsider's mail is still the outsider's write: it counts against the
    # outsider pending-batch allowance, never the family's own.
    async with open_public_family_cipher(
        session, family_id, private=is_private, outsider=True
    ) as pub_cipher:
        current.summary_ciphertext = pub_cipher.encrypt_str(
            summary.model_dump_json(), context=current.aad_context("summary_ciphertext")
        )
    # Immediately burn the transient Pub_Worker_Epoch staging envelope once processed!
    current.worker_staging_envelope = None
    current.attachment_count = sum(
        1 for p in summary.parts if p.kind == "attachment" and not p.infected
    )
    current.sender_trust = sender_trust
    current.is_private = is_private
    current.suggested_member_id = summary.suggestion_member_id
    current.lab_hint_count = sum(p.lab_hint for p in summary.parts)
    current.proposal_count = len(summary.proposals)
    current.status = status
    # Replace the earlier held bell after accept, even if the owner's own person is gone.
    await session.execute(
        delete(Notification).where(
            Notification.family_id == family_id,
            Notification.kind.in_((NOTIFY_READY, NOTIFY_HELD)),
            Notification.source_record_id == message_id,
        )
    )
    if owner_member is not None:
        session.add(
            Notification(
                family_id=family_id,
                kind=NOTIFY_HELD if status == InboundStatus.held else NOTIFY_READY,
                user_id=current.owner_user_id,
                source_record_id=message_id,
                member_id=owner_member,
                due_on=_today(),
            )
        )
    # The same transaction-scoped lock used by receive and a key change survives until commit.
    await session.commit()
    await publish_change(redis, family_id, "inbox")
    await publish_change(redis, family_id, "notifications")
    return status.value


# --- the job -------------------------------------------------------------------------------


async def process_inbound_message(
    session: AsyncSession,
    message_id: uuid.UUID,
    redis: Any | None = None,
    *,
    claim: AiJobClaim | None = None,
) -> str:
    msg = await session.get(InboundMessage, message_id)
    if msg is None:
        return "missing"
    if msg.status not in _RUNNABLE:
        return msg.status.value
    family_id = msg.family_id
    msg = await _claimed_item(session, family_id, message_id, claim)
    if msg is None:
        await session.rollback()
        return "superseded"
    if not await _policy_allows(session, msg):
        return await _pause_for_policy(session, family_id, message_id, claim, redis)
    msg.status = InboundStatus.processing
    await session.commit()  # The Inbox shows Reading… while the worker runs.

    # Read raw under the same lock as rotation, refreshing pointers after any rotation.
    msg = await _claimed_item(session, family_id, message_id, claim)
    if msg is None:
        await session.rollback()
        return "superseded"
    if not await _policy_allows(session, msg):
        return await _pause_for_policy(session, family_id, message_id, claim, redis)
    raw = await decrypt_raw(session, msg, reason="process forwarded email")
    confirmed = (
        await confirmed_addresses(session, msg.owner_user_id) if msg.accepted_at is None else set()
    )
    owner_member = await owner_member_id(session, family_id, msg.owner_user_id)
    owner = await session.get(User, msg.owner_user_id)
    tz = owner.timezone if owner is not None and owner.timezone else None
    members = await _members(session, family_id)
    await session.commit()  # No transaction or cipher survives parsing, DNS, scanning or AI.

    stopped = await _policy_checkpoint(session, family_id, message_id, claim, redis)
    if stopped is not None:
        return stopped
    head = await split_isolated(raw, include_data=False)
    stopped = await _policy_checkpoint(session, family_id, message_id, claim, redis)
    if stopped is not None:
        return stopped
    is_private = head.subject_undecodable or PRIVATE_TAG in (head.subject or "").lower()
    sender_trust = msg.sender_trust
    if msg.accepted_at is None:
        verdict = await classify(raw, confirmed)
        sender_trust = verdict.trust
        if verdict.trust != SenderTrust.trusted:
            return await _finish(
                session,
                msg,
                _structural_summary(head),
                InboundStatus.held,
                redis,
                claim,
                sender_trust=sender_trust,
                is_private=is_private,
            )
    if is_private:
        summary = _structural_summary(head)
        summary.suggestion_member_id = owner_member
        return await _finish(
            session,
            msg,
            summary,
            InboundStatus.ready,
            redis,
            claim,
            sender_trust=sender_trust,
            is_private=True,
        )

    stopped = await _policy_checkpoint(session, family_id, message_id, claim, redis)
    if stopped is not None:
        return stopped
    full = await split_isolated(raw, include_data=True)
    stopped = await _policy_checkpoint(session, family_id, message_id, claim, redis)
    if stopped is not None:
        return stopped
    scanner = get_email_in_scanner()
    parts: list[InboxPartOut] = []
    texts: list[str] = []
    proposals: list[Proposal] = []
    for part in full.parts:
        # Dropped parts cost no database work; kept ones are at most MAX_ATTACHMENTS.
        if part.kind == "dropped" or part.data is None:
            parts.append(_part_out(part))
            continue
        stopped = await _policy_checkpoint(session, family_id, message_id, claim, redis)
        if stopped is not None:
            return stopped
        processing_name = _processing_name(part)
        try:
            await scanner.scan(part.data, processing_name)  # ScannerUnavailable → retry the job
        except ScanInconclusive:
            parts.append(
                _part_out(replace(part, kind="dropped", drop_reason="unscanned", data=None))
            )
            continue
        except MalwareFound:
            parts.append(
                InboxPartOut(
                    part_id=part.part_id,
                    filename=part.filename,
                    content_type=part.content_type,
                    size=part.size,
                    kind="dropped",
                    drop_reason="infected",
                    infected=True,
                )
            )
            continue
        stopped = await _policy_checkpoint(session, family_id, message_id, claim, redis)
        if stopped is not None:
            return stopped
        if part.kind == "ics":
            proposals.extend(
                await parse_ics_isolated(
                    part.data, tz, part_id=part.part_id, forwarded_at=full.sent_at
                )
            )
            parts.append(_part_out(part))
            continue
        locked = await _password_needed(part, part.data, family_id=family_id)
        text = (
            ""
            if locked
            else await extract_text_isolated(
                part.content_type, processing_name, part.data, family_id=family_id
            )
        )
        hint = 0
        if text:
            try:
                found = await extract_candidates_isolated(text, family_id=family_id, wait=True)
                hint = len(found.labs)
            except ParserFailure as exc:
                # Only a hint: text past the reader's limits never costs the person the email.
                # A reader killed for memory gives the same code, so earlier attempts retry.
                from app.services.ai_queue import MAX_ATTEMPTS

                last = claim is None or claim.attempt >= MAX_ATTEMPTS
                if exc.code != ParserCode.input_limit_exceeded or not last:
                    raise
        if text:
            texts.append(text[:AI_TEXT_MAX])
        parts.append(
            _part_out(
                part,
                password_needed=locked,
                lab_hint=hint,
                suggested_type=DocumentType.lab_report if hint else DocumentType.letter,
            )
        )

    stopped = await _policy_checkpoint(session, family_id, message_id, claim, redis)
    if stopped is not None:
        return stopped
    suggestion = suggest_person([full.body_text[:AI_TEXT_MAX], *texts], members, msg.owner_user_id)
    reference = (full.original_sent_at or full.sent_at or msg.received_at).date()
    ai_text = "\n\n".join([full.body_text, *texts])[:AI_TEXT_MAX]
    proposals.extend(await extract_free_text(ai_text, reference, tz))
    stopped = await _policy_checkpoint(session, family_id, message_id, claim, redis)
    if stopped is not None:
        return stopped
    proposals = _prefer_ics_proposals(proposals)[:MAX_PROPOSALS]
    summary = InboundSummary(
        from_address=full.from_address,
        original_from=full.original_from,
        subject=full.subject[:998] or None,
        sent_at=full.original_sent_at or full.sent_at,
        body_text=full.body_text,
        parts=parts,
        suggestion_member_id=suggestion.member_id,
        suggestion_reason=suggestion.reason,
        proposals=[_proposal_out(p) for p in proposals],
        proposal_uid_hashes={p.proposal_id: p.uid_hash for p in proposals if p.uid_hash},
        proposal_visits_on={p.proposal_id: p.visit_on for p in proposals if p.visit_on},
    )
    result = await _finish(
        session,
        msg,
        summary,
        InboundStatus.ready,
        redis,
        claim,
        sender_trust=sender_trust,
        is_private=False,
    )
    if result == InboundStatus.ready.value:
        await note_drops(redis, (p.drop_reason for p in parts))
    return result


async def mark_failed(
    session: AsyncSession, *, family_id: uuid.UUID, message_id: uuid.UUID
) -> bool:
    """Terminal job failure → the item shows "We couldn't read this email". Only an item
    still waiting on the job moves; the raw email stays until expiry so Try again works."""
    changed = await session.execute(
        update(InboundMessage)
        .where(
            InboundMessage.id == message_id,
            InboundMessage.family_id == family_id,
            InboundMessage.status.in_(_RUNNABLE),
        )
        # "Try again" is a signed-in action that stages a copy of its own; this one is done.
        .values(status=InboundStatus.failed, worker_staging_envelope=None)
    )
    return bool(cast(CursorResult[Any], changed).rowcount)
