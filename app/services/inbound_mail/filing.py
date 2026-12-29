# app/services/inbound_mail/filing.py
"""File an Inbox item and the records it adds. Locked read, unlocked preparation,
locked/revalidated writes: collection + documents + events + records + tombstone stay atomic.
Parse jobs are dispatched BEFORE the caller commits — their durable rows ride the
write transaction (app/tasks.py ArqDispatcher). The caller commits the writes."""

from __future__ import annotations

import asyncio
import datetime
import uuid
from collections.abc import Collection
from dataclasses import replace
from typing import cast

from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.uploads import scan_uploads
from app.audit.log import record_audit
from app.config import get_settings
from app.deps import CurrentUser, require_family_member, require_locked_family_access
from app.models.audit import AuditAction
from app.models.document import Document, DocumentType, ScanStatus
from app.models.family_key import FamilyKey
from app.models.inbound_mail import InboundMessage, InboundStatus
from app.models.insurance import InsuranceClaim, MedicalExpense
from app.models.schedule import CalendarEvent, EventStatus, EventType
from app.models.supplement import Supplement
from app.models.user import User
from app.schemas import InsuranceClaimUpdate, MedicalExpenseUpdate, SupplementUpdate
from app.schemas.inbound_mail import (
    InboxFileAppointment,
    InboxFileClaim,
    InboxFileExpense,
    InboxFileMedication,
    InboxFilePart,
    InboxFileRequest,
    InboxFileResult,
    InboxPartOut,
    InboxProposalOut,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import SLOT_PRIVATE, FamilyCipher
from app.security.principal import Principal
from app.services.documents import (
    UploadedFile,
    is_zip_upload,
    prepare_upload_isolated,
    prepared_upload_files,
    store_documents,
)
from app.services.feature_flags import resolve_target_flags
from app.services.inbound_mail.actions import owned_item, purge_payload
from app.services.inbound_mail.mime_split import minimal_email, safe_filename
from app.services.inbound_mail.process import load_summary
from app.services.inbound_mail.split_sandbox import split_isolated
from app.services.inbound_mail.storage import decrypt_raw
from app.services.inbound_mail.type_policy import (
    attachment_drop_reason,
    is_message_container,
)
from app.services.inbound_mail.types import SplitPart
from app.services.insurance import (
    create_claim_from,
    create_expense_from,
    family_claim,
    family_policy,
    update_claim,
    update_expense,
)
from app.services.malware import get_email_in_scanner
from app.services.members import get_member
from app.services.private_egress import creation_private
from app.services.processing_names import processing_name
from app.services.quota import ensure_storage, get_family
from app.services.schedule import (  # _encrypt_into: the one event-encryption helper, reused
    EventContent,
    _encrypt_into,
    canonical_event_content,
    create_event,
    decrypt_event,
    effective_private,
    is_reminder_event,
    public_event_filters,
    resolve_event,
    update_reminder_timing,
)
from app.services.supplement import (
    CurrentPeriodConflict,
    RegimenClassInvalid,
    RegimenDatesReversed,
    RegimenDoseInvalid,
    RegimenDuplicateReviewRequired,
    ScheduleLabelTimeConflict,
    account_day,
    create_supplement,
    live_on,
    schedule_rejected,
    update_supplement,
)
from app.tasks import TaskDispatcher, dispatch_document_parse
from parser_runner.contract import UploadPart

REMINDER_DAYS_BEFORE = 7

# Server copy, verbatim on every client.
PRIVATE_RECORDS = "A private item can't add or change records."
INSURANCE_OFF = "Insurance isn't available."
MEDICATIONS_OFF = "Medications aren't available."
SOMEONE_ELSE = "That record is for someone else."
USE_FILE = "Link the file with file, not document_id."
ONLY_MEDICATIONS = "Only medications can be added here."
PRIVATE_MEDICATION = "A private medication can't be added or changed from the Inbox."
PRIVATE_APPOINTMENT = "A private appointment can't be changed from the Inbox."
TREATMENT_APPOINTMENT = "Change this treatment day in Treatment cycles, not from the Inbox."
REMINDER_APPOINTMENT = (
    "This is a repeating reminder. Change it in the calendar, not from the Inbox."
)
OTHER_VISIT = (
    "This email cancels a visit on another day of a repeating appointment. "
    "Skip it here and check the calendar."
)
TWO_CHANGES = "Two of these choices are for the same appointment. Skip one of the two."
ALREADY_MARKED = (
    "That appointment is already marked as attended, missed or cancelled. "
    "Open the email again to see what is still planned."
)
CANCELLING = frozenset({"cancel", "cancel_series"})
NOTHING_TO_CHANGE = "Nothing to change"
LISTED_TWICE = "That record is listed twice."
NOT_FILED = "That file isn't being filed."
CLAIM_GONE = "That claim no longer exists"
EXPENSE_GONE = "That expense no longer exists"
MEDICATION_GONE = "That medication no longer exists"
POLICY_GONE = "That policy no longer exists"


async def record_kinds(session: AsyncSession, user: User, family_id: uuid.UUID) -> list[str]:
    """What filing accepts besides documents for this caller in `family_id`, in
    advertised order. The same evaluator as the target-family policy (`resolve_target_flags`):
    operator rules AND the hosted billing plan of exactly this one family."""
    flags = await resolve_target_flags(session, user_id=user.id, family_id=family_id)
    kinds = ["appointment"]
    if flags.get("insurance"):
        kinds += ["claim", "expense"]
    if flags.get("medications"):
        kinds.append("medication")
    return kinds


def _check_records(
    req: InboxFileRequest,
    insurance: list[InboxFileClaim | InboxFileExpense],
    kinds: list[str],
    filable: set[str],
) -> None:
    """Phase-1 request checks, in order: cheap, before any
    row is read for writing. `insurance` is the request's claims, then its expenses."""
    if insurance and "claim" not in kinds:
        raise HTTPException(422, INSURANCE_OFF)
    if req.medications and "medication" not in kinds:
        raise HTTPException(422, MEDICATIONS_OFF)
    for entry in insurance:
        if entry.create is not None:
            moves = entry.create.member_id not in (None, req.member_id)
            links = entry.create.document_id is not None
        else:  # an update never moves a record, and only `file` links one
            sent = cast(InsuranceClaimUpdate | MedicalExpenseUpdate, entry.update).model_fields_set
            moves, links = "member_id" in sent, "document_id" in sent
        if moves:
            raise HTTPException(422, SOMEONE_ELSE)
        if links:
            raise HTTPException(422, USE_FILE)
    for med in req.medications:
        if med.create is not None and med.create.member_id != req.member_id:
            raise HTTPException(422, SOMEONE_ELSE)
        if med.create is not None and med.create.kind != "medication":
            raise HTTPException(422, ONLY_MEDICATIONS)
        # One Keep private per filing: the email beside a private medication
        # would be filed non-private, parsed and indexed. An update may not carry the key at all.
        if (med.create is not None and med.create.exclude_from_processing) or (
            med.update is not None and "exclude_from_processing" in med.update.model_fields_set
        ):
            raise HTTPException(422, PRIVATE_MEDICATION)
    idle = [e.update for e in insurance if e.file is None] + [m.update for m in req.medications]
    if any(update is not None and not update.model_fields_set for update in idle):
        raise HTTPException(422, NOTHING_TO_CHANGE)
    for ids in (
        [c.claim_id for c in req.claims if c.claim_id],
        [e.expense_id for e in req.expenses if e.expense_id],
        [m.supplement_id for m in req.medications if m.supplement_id],
    ):
        if len(ids) != len(set(ids)):
            raise HTTPException(422, LISTED_TWICE)
    if any(e.file is not None and e.file not in filable for e in insurance):
        raise HTTPException(422, NOT_FILED)


async def _lock_rows[Row: InsuranceClaim | MedicalExpense | Supplement](
    session: AsyncSession,
    model: type[Row],
    ids: list[uuid.UUID],
    missing: str,
    *scope: ColumnElement[bool],
) -> dict[uuid.UUID, Row]:
    """Lock update targets in id order; a missing/out-of-scope one → 409. FOR NO KEY
    UPDATE, the lock PostgreSQL's own UPDATE of a non-key column takes: an edit or a DELETE
    still waits, but an FK check (KEY SHARE) does not — a dose log of a medication being
    changed, a new expense naming a claim being updated. Held FOR UPDATE, such an INSERT waited
    here while holding KEY SHARE on the family row, which `ensure_storage` then locks FOR UPDATE:
    a deadlock."""
    if not ids:
        return {}
    rows = (
        await session.execute(
            select(model)
            .where(model.id.in_(ids), *scope)
            .order_by(model.id)
            .with_for_update(key_share=True)  # FOR NO KEY UPDATE (read=True would be KEY SHARE)
            .execution_options(populate_existing=True)
        )
    ).scalars()
    found = {row.id: row for row in rows}
    if set(found) != set(ids):
        raise HTTPException(status.HTTP_409_CONFLICT, missing)
    return found


def email_filename(day: datetime.date) -> str:
    return f"email-{day.isoformat()}.eml"


async def _prepare(
    by_id: dict[str, SplitPart],
    chosen: list[tuple[InboxPartOut, InboxFilePart | None]],
    *,
    family_id: uuid.UUID,
) -> list[tuple[UploadedFile, DocumentType, str]]:
    """Each file to store, with its type and the part_id it came from (its linked file)."""
    source_parts: list[UploadPart] = []
    doc_types, original_parts = [], []
    for summary_part, choice in chosen:
        part = by_id.get(summary_part.part_id)
        if part is None or part.data is None:
            raise HTTPException(409, "This email could not be re-read — try again")
        doc_types.append(
            choice.document_type if choice else (summary_part.suggested_type or DocumentType.letter)
        )
        original_parts.append(part)
        source_parts.append(
            UploadPart(
                part.data,
                "application/octet-stream" if part.kind == "ics" else part.content_type,
                part.filename,
                choice.password if choice else None,
            )
        )
    if not source_parts:
        return []
    sources = tuple(source_parts)
    result = await prepare_upload_isolated(sources, family_id=family_id, preserve_protected=True)
    uploads = prepared_upload_files(result, sources)
    out = []
    member_counts: dict[int, int] = {}
    for file, prepared in zip(uploads, result.files, strict=True):
        part = original_parts[prepared.part_index]
        transformed = prepared.filename is not None or file.data != part.data
        fallback = part.part_id
        if prepared.filename is not None:
            member_counts[prepared.part_index] = member_counts.get(prepared.part_index, 0) + 1
            fallback = f"{part.part_id}.{member_counts[prepared.part_index]}"
        file.filename = safe_filename(file.filename, fallback, file.content_type)
        if transformed and is_message_container(file.filename, file.content_type):
            raise HTTPException(422, "Blocked: it may contain files that run code")
        out.append((file, doc_types[prepared.part_index], part.part_id))
    return out


async def _scan(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID, files: list[UploadedFile]
) -> None:
    """Scan every stored byte before mutations; block auditing may commit here.

    Opaque processing names keep scanner diagnostics free of display filenames.
    """
    items = []
    for f in files:
        name = processing_name(f.filename, f.content_type)
        items.append((name, f.data))
    await scan_uploads(
        get_email_in_scanner(),
        items,
        session,
        family_id,
        user_id,
    )


async def _other_visits(
    session: AsyncSession,
    target: CalendarEvent,
    named: Collection[uuid.UUID],
    kept: Collection[datetime.date],
    today: datetime.date,
) -> list[CalendarEvent]:
    """The coming visits of ``target``'s series that were added one by one (a rebooked visit is).
    One that is private, that this filing names or adds itself, or that is on a day the email
    names by itself, is left alone."""
    if target.external_uid_hash is None:
        return []
    return list(
        await session.scalars(
            select(CalendarEvent).where(
                CalendarEvent.family_id == target.family_id,
                CalendarEvent.member_id == target.member_id,
                CalendarEvent.external_uid_hash == target.external_uid_hash,
                CalendarEvent.event_type == EventType.appointment,
                CalendarEvent.status == EventStatus.scheduled,
                CalendarEvent.scheduled_for >= today,
                CalendarEvent.treatment_cycle_id.is_(None),
                CalendarEvent.supplement_id.is_(None),
                CalendarEvent.id.not_in(list(named)),
                CalendarEvent.scheduled_for.not_in(list(kept)),
                *public_event_filters(),
            )
        )
    )


async def _apply_appointments(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    wanted: list[tuple[InboxProposalOut, InboxFileAppointment]],
    uid_hashes: dict[str, str],
    targets: dict[uuid.UUID, CalendarEvent],
    kept: Collection[datetime.date],
    link_doc_id: uuid.UUID | None,
    principal: Principal,
    today: datetime.date,
    cipher: FamilyCipher,
) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []
    for proposal, action in wanted:
        uid_hash = uid_hashes.get(proposal.proposal_id)
        when = action.date or proposal.date
        at = action.time if "time" in action.model_fields_set else proposal.time
        location = action.location if "location" in action.model_fields_set else proposal.location
        title = (action.title or "").strip() or proposal.title or "Appointment"
        if action.action == "add":
            event = await create_event(
                session,
                family_id=family_id,
                member_id=member_id,
                event_type=EventType.appointment,
                scheduled_for=when,
                scheduled_time=at,
                content=EventContent(
                    title=title,
                    notes=f"Clinician: {proposal.clinician}" if proposal.clinician else None,
                    location=location,
                ),
                recurrence_interval=None,
                recurrence_unit=None,
                reminder_days_before=REMINDER_DAYS_BEFORE,
                record_id=None,
                principal=principal,
                cipher=cipher,
            )
            event.timezone = proposal.tz
            event.document_id = link_doc_id
            event.external_uid_hash = uid_hash
            ids.append(event.id)
            continue
        # Every target is locked and validated before any documents are stored.
        target = targets[cast(uuid.UUID, action.event_id)]
        # Before resolve_event, so the next visit carries it too. A cancellation does not replace
        # the UID a series already has.
        if uid_hash and (action.action == "update" or target.external_uid_hash is None):
            target.external_uid_hash = uid_hash
        cancelled: list[CalendarEvent] = []
        if action.action in CANCELLING:
            # As in the calendar: a repeating appointment goes on, unless the series is cancelled.
            cancelled = [target]
            if action.action == "cancel_series":
                cancelled += await _other_visits(session, target, {*targets, *ids}, kept, today)
                if target.scheduled_for < today:
                    # It may have taken place: it stops repeating and stays for the person to mark.
                    target.recurrence_interval = target.recurrence_unit = None
                    target.recurrence_weekdays = None
                    target.recurrence_until = target.recurrence_count = None
                    cancelled.remove(target)
            for event in cancelled:
                await resolve_event(
                    session,
                    event,
                    principal,
                    status=EventStatus.cancelled,
                    today=today,
                    cipher=cipher,
                    ends_series=action.action == "cancel_series",
                )
        else:  # update
            await update_reminder_timing(
                session,
                target,
                scheduled_for=when,
                scheduled_time=at,
                timezone=proposal.tz or target.timezone,
                reminder_days_before=target.reminder_days_before,
            )
        if link_doc_id is not None:
            target.document_id = link_doc_id
        private = await effective_private(session, target)
        if action.action == "update":
            current = decrypt_event(cipher, target)
            _encrypt_into(
                cipher,
                target,
                await canonical_event_content(
                    session,
                    cipher,
                    target,
                    replace(current, title=title, location=location),
                ),
                private=private,
            )
        elif private and target.title_ciphertext[1] != SLOT_PRIVATE:
            # The email it now links to is private, so its text moves under the private key.
            _encrypt_into(cipher, target, decrypt_event(cipher, target), private=True)
        if target not in cancelled:  # resolve_event audits a cancellation itself
            await record_audit(
                session,
                actor_type=principal.actor_type,
                actor_id=principal.actor_id,
                action=AuditAction.event_update,
                family_id=family_id,
                resource=str(target.id),
            )
        ids.append(target.id)
    return ids


async def file_item(
    session: AsyncSession,
    dispatcher: TaskDispatcher,
    *,
    family_id: uuid.UUID,
    current: CurrentUser,
    item_id: uuid.UUID,
    req: InboxFileRequest,
) -> InboxFileResult:
    user_id = current.user_id
    principal = current.principal
    # Phase 1: family → item, matching processing. No cipher survives preparation.
    await require_locked_family_access(family_id, current, session)
    await require_family_member(family_id, current, session)
    msg = await owned_item(
        session, family_id=family_id, user_id=user_id, item_id=item_id, lock=True
    )
    if msg.status != InboundStatus.ready:
        raise HTTPException(status.HTTP_409_CONFLICT, "This email isn't ready to file")
    with session.no_autoflush:
        member = await get_member(session, family_id, req.member_id)

    key_stmt = (
        select(FamilyKey)
        .where(FamilyKey.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    key = await session.scalar(key_stmt)
    if key is None:
        raise HTTPException(409, "This email changed — try again")
    generation = (key.id, key.key_version)
    # Include encrypted payloads and every operational field: updated_at alone has
    # insufficient precision to fence edits within the same clock tick.
    state_stmt = select(*InboundMessage.__table__.c).where(InboundMessage.id == item_id)
    original_state = (await session.execute(state_stmt)).one()
    summary = await load_summary(session, msg, principal=principal, reason="file forwarded email")
    kept = [
        p
        for p in summary.parts
        if (p.kind == "attachment" or (msg.is_private and p.kind == "ics")) and not p.infected
    ]
    requested = {p.part_id: p for p in req.parts}
    unknown_parts = sorted(set(requested) - {p.part_id for p in kept})
    if unknown_parts:
        raise HTTPException(422, f"unknown attachment: {unknown_parts[0]}")
    chosen = [
        (p, requested.get(p.part_id))
        for p in kept
        if p.part_id not in requested or requested[p.part_id].include
    ]
    proposals = {p.proposal_id: p for p in summary.proposals}
    unknown_props = sorted({a.proposal_id for a in req.appointments} - set(proposals))
    if unknown_props:
        raise HTTPException(422, f"unknown appointment: {unknown_props[0]}")
    wanted = [(proposals[a.proposal_id], a) for a in req.appointments if a.action != "skip"]
    private = msg.is_private or await creation_private(
        session, family_id=family_id, explicit=req.private
    )
    event_changes = {(a.event_id, a.action) for _p, a in wanted if a.event_id is not None}
    # Applied to one row, a cancellation would hit the date it was just moved to, and the whole
    # series would go with a visit.
    if len({event_id for event_id, _action in event_changes}) != len(event_changes):
        raise HTTPException(422, TWO_CHANGES)
    if private and any(a.action in {"add", "update"} for _p, a in wanted):
        raise HTTPException(422, "A private item can't add or change appointments.")
    if private and req.has_records():
        raise HTTPException(422, PRIVATE_RECORDS)
    insurance: list[InboxFileClaim | InboxFileExpense] = [*req.claims, *req.expenses]
    if req.has_records():
        filable = ({"email"} if req.keep_email else set()) | {p.part_id for p, _c in chosen}
        _check_records(
            req, insurance, await record_kinds(session, current.user, family_id), filable
        )
    if not req.keep_email and not chosen and not wanted and not req.has_records():
        raise HTTPException(422, "Nothing to file")

    day = (summary.sent_at or msg.received_at).date()
    raw = await decrypt_raw(session, msg, reason="file forwarded email", principal=principal)
    await session.commit()  # Release transaction-scoped family/item locks and persist read audits.

    # Phase 2: no transaction or cipher during hostile parsing and scanner I/O.
    try:
        # One aggregate deadline includes split, preparation, rechecks and both scans.
        async with asyncio.timeout(120):
            split = await split_isolated(raw, include_data=True)
            by_id = {p.part_id: p for p in split.parts}
            # Scan outer ZIPs before unpacking: clamd can silently skip huge members.
            zip_uploads = [
                UploadedFile(p.filename, p.content_type, p.data)
                for summary_part, _choice in chosen
                if (p := by_id.get(summary_part.part_id)) is not None
                and p.data is not None
                and is_zip_upload(p.filename, p.content_type)
            ]
            if zip_uploads:
                await _scan(session, family_id, user_id, zip_uploads)
            prepared = await _prepare(by_id, chosen, family_id=family_id)
            files: list[tuple[UploadedFile, DocumentType, str]] = []
            if req.keep_email:
                body = minimal_email(split, [f.filename for f, _t, _s in prepared])
                files.append(
                    (
                        UploadedFile(email_filename(day), "message/rfc822", body),
                        DocumentType.email,
                        "email",
                    )
                )
            files.extend(prepared)
            # Every linked part must have produced a file — refused here, before anything
            # is stored (today _prepare yields one or more per part, or refuses the filing).
            sources = {source for _f, _t, source in files}
            for entry in insurance:
                if entry.file is not None and entry.file not in sources:
                    raise HTTPException(422, NOT_FILED)
            # Recheck prepared bytes/names before storage. Unchanged containers passed
            # split_isolated above; transformed containers are refused by _prepare.
            for upload, _doc_type, _source in files:
                if await asyncio.to_thread(
                    attachment_drop_reason,
                    upload.filename,
                    upload.declared_type or upload.content_type,
                    upload.data,
                ):
                    raise HTTPException(422, "Blocked: it may contain files that run code")
            await _scan(session, family_id, user_id, [f for f, _t, _s in files])
    except TimeoutError:
        raise HTTPException(503, "malware_scanner_unavailable") from None

    # Phase 3: refresh under the same lock before opening any write cipher. Rotation,
    # discard, expiry or concurrent filing must invalidate the prepared plaintext.
    await require_locked_family_access(family_id, current, session)
    await require_family_member(family_id, current, session)
    try:
        msg = await owned_item(
            session, family_id=family_id, user_id=user_id, item_id=item_id, lock=True
        )
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(409, "This email changed — try again") from None
        raise
    key = await session.scalar(key_stmt)
    if (
        msg.status != InboundStatus.ready
        or (await session.execute(state_stmt)).one() != original_state
        or key is None
        or (key.id, key.key_version) != generation
    ):
        raise HTTPException(409, "This email changed — try again")
    if not private and await creation_private(session, family_id=family_id, explicit=req.private):
        raise HTTPException(409, "Your family's privacy setting changed — try again")
    refreshed_member = await get_member(session, family_id, req.member_id, allow_missing=True)
    if refreshed_member is None:
        raise HTTPException(409, "family member not found")
    member = refreshed_member

    # Resolve every update/cancel before external writes. SQL rollback cannot undo
    # blob-store writes; a stale or cross-person target must write nothing.
    target_ids = {
        action.event_id for _proposal, action in wanted if action.action in {"update", *CANCELLING}
    }
    targets = {}
    if target_ids:
        rows = (
            await session.execute(
                select(CalendarEvent)
                .where(
                    CalendarEvent.id.in_([i for i in target_ids if i is not None]),
                    CalendarEvent.family_id == family_id,
                    CalendarEvent.member_id == member.id,
                )
                .order_by(CalendarEvent.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars()
        targets = {event.id: event for event in rows}
        if None in target_ids or set(targets) != target_ids:
            raise HTTPException(status.HTTP_409_CONFLICT, "That event no longer exists")
        # A non-private filing would decrypt a private event and link a non-private file to it.
        if not private:
            public_ids = set(
                await session.scalars(
                    select(CalendarEvent.id).where(
                        CalendarEvent.id.in_(list(targets)), *public_event_filters()
                    )
                )
            )
            if public_ids != set(targets):
                raise HTTPException(422, PRIVATE_APPOINTMENT)
        # A treatment day moves with its course and a self-logging reminder is one row for its
        # whole series: neither can be moved or cancelled as if it were a single appointment.
        for event in targets.values():
            if event.treatment_cycle_id is not None:
                raise HTTPException(status.HTTP_409_CONFLICT, TREATMENT_APPOINTMENT)
            if event.supplement_id is not None or (
                is_reminder_event(event) and event.recurrence_interval is not None
            ):
                raise HTTPException(status.HTTP_409_CONFLICT, REMINDER_APPOINTMENT)
        # Every visit of a series is its own row: only the visit the email names is cancelled,
        # unless the email cancels them all.
        for proposal, action in wanted:
            if action.action not in CANCELLING or action.event_id is None:
                continue
            if targets[action.event_id].status != EventStatus.scheduled:
                raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_MARKED)
            if proposal.kind != "cancel_series":
                event = targets[action.event_id]
                if event.recurrence_interval is not None and event.scheduled_for not in (
                    proposal.date,
                    summary.proposal_visits_on.get(proposal.proposal_id),
                ):
                    raise HTTPException(status.HTTP_409_CONFLICT, OTHER_VISIT)
    # Record targets: one table at a time — claims, expenses, medications — each the
    # filing person's (or, for a claim/expense, family-wide) in the path family.
    claim_targets = await _lock_rows(
        session,
        InsuranceClaim,
        [c.claim_id for c in req.claims if c.claim_id],
        CLAIM_GONE,
        InsuranceClaim.family_id == family_id,
        or_(InsuranceClaim.member_id == member.id, InsuranceClaim.member_id.is_(None)),
    )
    expense_targets = await _lock_rows(
        session,
        MedicalExpense,
        [e.expense_id for e in req.expenses if e.expense_id],
        EXPENSE_GONE,
        MedicalExpense.family_id == family_id,
        or_(MedicalExpense.member_id == member.id, MedicalExpense.member_id.is_(None)),
    )
    medication_targets = await _lock_rows(
        session,
        Supplement,
        [m.supplement_id for m in req.medications if m.supplement_id],
        MEDICATION_GONE,
        Supplement.family_id == family_id,
        Supplement.member_id == member.id,
        Supplement.kind == "medication",
    )
    if any(supp.exclude_from_processing for supp in medication_targets.values()):
        raise HTTPException(422, PRIVATE_MEDICATION)  # one Keep private per filing
    # Which 409 wins: targets are checked first, so when a target and a reference are both gone
    # the answer names the target. The policy and claim DELETE routes take the family crypto
    # lock this phase holds, so the order of the row locks cannot deadlock with them.
    # References are held FOR KEY SHARE until the commit, so a concurrent DELETE cannot turn
    # the claim/expense INSERT/UPDATE below into an FK violation after blobs are written.
    # An update re-sending its target's current reference takes no lock: PostgreSQL skips the
    # FK check of an unchanged key (update_claim/update_expense write the row in ONE UPDATE),
    # and a KEY SHARE taken after the target's lock could deadlock with that policy/claim's
    # DELETE, whose ON DELETE SET NULL waits on the target. A reference a committed DELETE has
    # already nulled differs, so it is still looked up.
    for entry in insurance:
        # An entry without a create is an update with its target id (_create_xor_update).
        payload = entry.create or cast(InsuranceClaimUpdate | MedicalExpenseUpdate, entry.update)
        target: InsuranceClaim | MedicalExpense | None = None  # an update's locked row
        if isinstance(entry, InboxFileClaim) and entry.claim_id is not None:
            target = claim_targets[entry.claim_id]
        elif isinstance(entry, InboxFileExpense) and entry.expense_id is not None:
            target = expense_targets[entry.expense_id]
        if (
            payload.policy_id is not None
            and payload.policy_id != getattr(target, "policy_id", None)
            and await family_policy(session, family_id, payload.policy_id, locked=True) is None
        ):
            raise HTTPException(status.HTTP_409_CONFLICT, POLICY_GONE)
        claim_ref = getattr(payload, "claim_id", None)  # expenses only
        if (
            claim_ref is not None
            and claim_ref != getattr(target, "claim_id", None)
            and await family_claim(session, family_id, claim_ref, locked=True) is None
        ):
            raise HTTPException(status.HTTP_409_CONFLICT, CLAIM_GONE)

    # Every write below shares ONE key unwrap, taken before the first of them: a KMS call can
    # fail transiently, and one failing after a blob is stored would orphan it.
    async with open_family_cipher(
        session, family_id, principal, reason="file forwarded email"
    ) as cipher:
        # Medications first: their services can still refuse (schedule ValidationError,
        # CurrentPeriodConflict) and nothing external has been written yet.
        supplement_ids: list[uuid.UUID] = []
        med_now = datetime.datetime.now(datetime.UTC)
        today = account_day(current.user.timezone, med_now)

        # Reviews come before any change to an entry the person already takes: new entries, then
        # stopped ones (which may restart), then those. So a review names the entries as the person
        # has them, and ``beside`` holds only what this filing itself added or restarted.
        def review_order(numbered: tuple[int, InboxFileMedication]) -> int:
            med = numbered[1]
            if med.create is not None:
                return 0
            target = medication_targets[cast(uuid.UUID, med.supplement_id)]
            return 2 if live_on(target, med_now, today) else 1

        for position, med in sorted(enumerate(req.medications), key=review_order):
            try:
                if med.create is not None:
                    supp = await create_supplement(
                        session,
                        family_id=family_id,
                        req=med.create,
                        principal=principal,
                        today=today,
                        now=med_now,
                        account_tz=current.user.timezone,
                        disclosure="direct",
                        cipher=cipher,
                        beside=supplement_ids,
                    )
                else:
                    supp = medication_targets[cast(uuid.UUID, med.supplement_id)]
                    await update_supplement(
                        session,
                        supp=supp,
                        fields=cast(SupplementUpdate, med.update).model_dump(exclude_unset=True),
                        principal=principal,
                        today=today,
                        now=med_now,
                        account_tz=current.user.timezone,
                        disclosure="direct",
                        cipher=cipher,
                        beside=supplement_ids,
                    )
            except RegimenDuplicateReviewRequired as exc:
                raise HTTPException(
                    status.HTTP_409_CONFLICT, {**exc.detail, "medication": position}
                ) from None
            except CurrentPeriodConflict as exc:
                raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
            except RegimenClassInvalid:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY, {"code": "regimen_class_invalid"}
                ) from None
            except RegimenDoseInvalid as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
            except RegimenDatesReversed as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
            except ScheduleLabelTimeConflict as exc:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from None
            except ValidationError as exc:
                raise schedule_rejected(exc) from None
            supplement_ids.append(supp.id)

        documents: list[Document] = []
        by_source: dict[str, Document] = {}  # "email" / a part_id → its FIRST stored document
        if files:
            await ensure_storage(
                session,
                await get_family(session, family_id),
                sum(len(f.data) for f, _t, _s in files),
            )
            # The email and each attachment are filed as SEPARATE documents, each with its own
            # type — never grouped into a collection (a collection reads as one scan study).
            # Every file passed the synchronous fail-closed scan above, so it has a
            # verdict when a scanner is configured; without one, nothing scanned it.
            scan_status = ScanStatus.clean if get_settings().clamav_host else ScanStatus.not_scanned
            for upload, doc_type, source in files:  # one call per file: ONE type per call
                stored = await store_documents(
                    session,
                    family_id=family_id,
                    member_id=member.id,
                    files=[upload],
                    document_type=doc_type,
                    # The email's own day. When an attachment was sent says nothing about when it
                    # was written: its date is read from its text, or stays unknown.
                    document_date=day if source == "email" else None,
                    exclude_from_processing=private,
                    principal=principal,
                    scan_status=scan_status,
                    cipher=cipher,
                )
                documents.extend(stored)
                by_source.setdefault(source, stored[0])  # one file in, one document out
        link_doc_id = documents[0].id if documents else None  # the email itself when kept

        # Claims/expenses after the documents they link to; their services cannot refuse now.
        # Every `file` is a stored source: phase 1 checked it is being filed, phase 2 that it
        # produced a file.
        claim_ids: list[uuid.UUID] = []
        for entry in req.claims:
            doc_id = by_source[entry.file].id if entry.file is not None else None
            if entry.create is not None:
                claim = await create_claim_from(
                    session,
                    family_id=family_id,
                    req=entry.create,
                    member_id=member.id,
                    document_id=doc_id,
                    principal=principal,
                    cipher=cipher,
                )
            else:
                claim = claim_targets[cast(uuid.UUID, entry.claim_id)]
                changes = cast(InsuranceClaimUpdate, entry.update).model_dump(exclude_unset=True)
                if doc_id is not None:  # a null `file` leaves the current link alone
                    changes["document_id"] = doc_id
                await update_claim(session, claim, changes, principal=principal, cipher=cipher)
            claim_ids.append(claim.id)
        expense_ids: list[uuid.UUID] = []
        for entry in req.expenses:
            doc_id = by_source[entry.file].id if entry.file is not None else None
            if entry.create is not None:
                expense = await create_expense_from(
                    session,
                    family_id=family_id,
                    req=entry.create,
                    member_id=member.id,
                    document_id=doc_id,
                    principal=principal,
                    cipher=cipher,
                )
            else:
                expense = expense_targets[cast(uuid.UUID, entry.expense_id)]
                changes = cast(MedicalExpenseUpdate, entry.update).model_dump(exclude_unset=True)
                if doc_id is not None:
                    changes["document_id"] = doc_id
                await update_expense(session, expense, changes, principal=principal, cipher=cipher)
            expense_ids.append(expense.id)

        event_ids = await _apply_appointments(
            session,
            family_id=family_id,
            member_id=member.id,
            wanted=wanted,
            uid_hashes=summary.proposal_uid_hashes,
            targets=targets,
            # The email's other visits have their own choice, also when it was "skip".
            kept={
                day
                for p in summary.proposals
                if p.kind != "cancel_series"
                for day in (p.date, summary.proposal_visits_on.get(p.proposal_id))
                if day is not None
            },
            link_doc_id=link_doc_id,
            principal=principal,
            today=today,
            cipher=cipher,
        )
        for appt in req.new_appointments:  # Exactly like an `add` proposal, typed in by hand
            event = await create_event(
                session,
                family_id=family_id,
                member_id=member.id,
                event_type=EventType.appointment,
                scheduled_for=appt.date,
                scheduled_time=appt.time,
                timezone=current.user.timezone if appt.time else None,
                content=EventContent(
                    title=appt.title.strip() or "Appointment", notes=None, location=appt.location
                ),
                recurrence_interval=None,
                recurrence_unit=None,
                reminder_days_before=REMINDER_DAYS_BEFORE,
                record_id=None,
                principal=principal,
                cipher=cipher,
            )
            event.document_id = link_doc_id
            event_ids.append(event.id)
    if not private:
        for document in documents:
            await dispatch_document_parse(dispatcher, session, document)  # BEFORE commit
    await purge_payload(session, msg, InboundStatus.filed)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.inbound_filed,
        family_id=family_id,
        resource=str(msg.id),
        reason=(
            f"documents={len(documents)} events={len(event_ids)} claims={len(claim_ids)} "
            f"expenses={len(expense_ids)} medications={len(supplement_ids)}"
        ),
    )
    return InboxFileResult(
        collection_id=None,  # nothing groups a filing any more; kept for older clients
        document_ids=[d.id for d in documents],
        event_ids=event_ids,
        claim_ids=claim_ids,
        expense_ids=expense_ids,
        supplement_ids=supplement_ids,
    )
