"""The one medical-record writer: create, PATCH, import, and the date/coding rules.

Extracted from the create endpoint so worker-side callers (e.g. the demo seeder) build
records through the same audited path. MUST keep using ``MedicalRecord.aad_context()``:
introducing a new AAD string would make every existing record's ciphertext
undecryptable. Publishing/propagation stays with the callers (services never publish).
"""

from __future__ import annotations

import asyncio
import datetime
import enum
import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, NoReturn, cast

from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.embedding import RecordChunk
from app.models.record import DATE_PRECISIONS, InheritancePattern, MedicalRecord, RecordType
from app.schemas import RecordCreate, RecordOut, RecordUpdate, TaxonomySystem
from app.security.boundary import family_cipher_scope, open_family_cipher
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_read_lock
from app.security.principal import Principal
from app.services.condition_catalog import normalise_catalog_concept
from app.services.condition_identity import (
    condition_exists_error,
    condition_key,
    find_active_duplicate,
    is_active_condition,
)
from app.services.event_privacy import preserve_linked_event_privacy
from app.services.members import get_member
from app.services.private_egress import creation_private, source_predicate
from app.services.record_onset import (
    RESERVED_KEYS as ONSET_KEYS,
)
from app.services.record_onset import (
    normalise_imported_record_onset,
    normalise_record_onset,
    onset_fields,
)

Precision = Literal["day", "year", "unknown"]
DATE_KEYS = frozenset(
    {"date_precision", "occurred_on", "occurred_year", "occurred_on_approximate", "ended_on"}
)
CODING_KEYS = ("code_system", "code", "code_display")


@dataclass(frozen=True)
class RecordDateState:
    """A record's date, exactly one of: ``day`` (occurred_on), ``year`` (occurred_year only)
    or ``unknown`` (neither, never approximate). ``ended_on`` is an independent day."""

    precision: Precision
    occurred_on: datetime.date | None
    occurred_year: int | None
    approximate: bool
    ended_on: datetime.date | None


def record_date_fields(state: RecordDateState) -> dict[str, object]:
    return {
        "date_precision": state.precision,
        "occurred_on": state.occurred_on,
        "occurred_year": state.occurred_year,
        "occurred_on_approximate": state.approximate,
        "ended_on": state.ended_on,
    }


def _invalid_record_date() -> NoReturn:
    raise HTTPException(
        422,
        {"code": "invalid_record_date", "message": "Choose a valid record date and precision."},
    )


def refuse_record_date() -> NoReturn:
    """The structured 422 for an invalid date shape (e.g. an explicit null precision)."""
    _invalid_record_date()


def normalise_record_date(
    current: RecordDateState | None,
    changes: Mapping[str, object],
    *,
    check_chronology: bool = True,
) -> RecordDateState:
    """Merge a write's date keys onto the stored state, then validate the whole result.

    Omitted keys keep their stored value. Without an explicit ``date_precision`` a day or
    unknown record follows its actual ``occurred_on`` (a cleared date clears approximation);
    a ``year`` record touched that way is refused with 409 ``record_precision_upgrade_required``
    rather than silently losing its year. An end before the start is refused only when this
    write sets or touches a date (``check_chronology``): a historical row that already holds
    one stays editable and restorable. Errors never echo the submitted values."""
    touched = DATE_KEYS.intersection(changes)
    if (
        current is not None
        and current.precision == "year"
        and touched
        and "date_precision" not in changes
    ):
        raise HTTPException(
            409,
            {
                "code": "record_precision_upgrade_required",
                "message": "Update the app to change this record's date.",
            },
        )
    merged = record_date_fields(current or RecordDateState("unknown", None, None, False, None))
    merged.update({key: changes[key] for key in touched})
    if "date_precision" not in changes and (current is None or touched):
        merged["date_precision"] = "day" if merged["occurred_on"] is not None else "unknown"
        if merged["occurred_on"] is None:
            merged["occurred_on_approximate"] = False
    precision = merged["date_precision"]
    day, year, approximate, end = (
        merged["occurred_on"],
        merged["occurred_year"],
        merged["occurred_on_approximate"],
        merged["ended_on"],
    )
    if precision not in DATE_PRECISIONS or type(approximate) is not bool:
        _invalid_record_date()
    if day is not None and type(day) is not datetime.date:
        _invalid_record_date()
    if end is not None and type(end) is not datetime.date:
        _invalid_record_date()
    if precision == "day" and (day is None or year is not None):
        _invalid_record_date()
    if precision == "year" and (day is not None or type(year) is not int or not 1 <= year <= 9999):
        _invalid_record_date()
    if precision == "unknown" and (day is not None or year is not None or approximate):
        _invalid_record_date()
    typed_day = day
    typed_year = cast(int | None, year)
    typed_end = end
    if (
        check_chronology
        and (current is None or touched)
        and typed_end is not None
        and (
            (typed_day is not None and typed_end < typed_day)
            or (typed_year is not None and typed_end.year < typed_year)
        )
    ):
        _invalid_record_date()
    return RecordDateState(
        cast(Precision, precision), typed_day, typed_year, approximate, typed_end
    )


def record_date_state(record: MedicalRecord) -> RecordDateState:
    """The stored date, for every read; never raises. The CHECKs guarantee the shape, and a
    stored end before its start is history, not an error. A row without a valid precision (an
    unflushed or legacy-shaped object) follows its actual day."""
    if record.date_precision is not None:
        try:
            return normalise_record_date(
                None,
                {
                    "date_precision": record.date_precision,
                    "occurred_on": record.occurred_on,
                    "occurred_year": record.occurred_year,
                    "occurred_on_approximate": bool(record.occurred_on_approximate),
                    "ended_on": record.ended_on,
                },
                check_chronology=False,
            )
        except HTTPException:
            pass
    return RecordDateState(
        "day" if record.occurred_on else "unknown",
        record.occurred_on,
        None,
        bool(record.occurred_on and record.occurred_on_approximate),
        record.ended_on,
    )


def normalise_restored_record_dates(data: Mapping[str, object]) -> dict[str, object]:
    """Operational date fields of an encrypted-backup row, before insertion. A legacy row
    without ``date_precision`` follows its actual day (a year without a precision is
    refused); IDs and ciphertext are untouched. Raises the same 422 on a bad shape."""
    restored = dict(data)
    if restored.get("date_precision") is None:
        if restored.get("occurred_year") is not None:
            _invalid_record_date()
        restored.pop("date_precision", None)
        restored.pop("occurred_year", None)
    changes = {key: restored[key] for key in DATE_KEYS if key in restored}
    changes.setdefault("occurred_on_approximate", False)
    if changes.get("occurred_on") is None and "date_precision" not in changes:
        changes["occurred_on_approximate"] = False
    # A restore keeps history as it was saved: shape is validated, chronology is not.
    return restored | record_date_fields(
        normalise_record_date(None, changes, check_chronology=False)
    )


def normalise_record_code_system(value: object) -> str | None:
    """The one record code-system normaliser. Exact membership in the existing
    taxonomy; unknown, non-string, over-long, empty and ``none`` all mean uncoded (``None``).
    No coercion or fuzzy matching. It tolerates legacy/restored metadata — never use it to
    accept an unknown value on a NEW request (those are refused by ``TaxonomySystem``)."""
    if not isinstance(value, str) or len(value) > 20:
        return None
    try:
        system = TaxonomySystem(value)
    except ValueError:
        return None
    return None if system is TaxonomySystem.none else system.value


async def get_record_resource(
    session: AsyncSession, family_id: uuid.UUID, record_id: uuid.UUID
) -> MedicalRecord:
    """The addressed record, still encrypted: path family AND an active member of it.

    Every record read and record↔document association resolves its source through this, so a
    foreign family's record, a pending-erasure person or a corrupt member/family pairing all
    answer the same 404 before any listing or decryption."""
    record = await session.scalar(
        select(MedicalRecord)
        .where(MedicalRecord.id == record_id, MedicalRecord.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "record not found")
    await get_member(session, family_id, record.member_id, detail="record not found")
    return record


async def create_record(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    record_type: RecordType,
    title: str,
    principal: Principal,
    body: str | None = None,
    occurred_on: datetime.date | None = None,
    occurred_on_approximate: bool = False,
    ended_on: datetime.date | None = None,
    date_precision: str | None = None,
    occurred_year: int | None = None,
    exclude_from_processing: bool | None = None,
    is_hereditary: bool = False,
    inheritance_pattern: InheritancePattern | None = None,
    code_system: str | None = None,
    code: str | None = None,
    code_display: str | None = None,
    uncoded_display: str | None = None,
    details: dict[str, str] | None = None,
    onset_changes: Mapping[str, object] | None = None,
    imported_onset_payload: Mapping[str, object] | None = None,
    refuse_duplicate_condition: bool = False,
    cipher: FamilyCipher | None = None,
    check_chronology: bool = True,
) -> MedicalRecord:
    """Create + encrypt a record (title/body/coded concept/details). The caller commits and
    publishes/propagates.

    Dates go through ``normalise_record_date`` (``date_precision`` omitted derives day/unknown
    from ``occurred_on``). Coding is all three of system/code/display absent, or a nonblank
    system AND code (display falls back to the title); anything else is a 422
    ``invalid_record_coding`` before any row exists. A batch import may pass its own open
    ``cipher`` for this family and transaction (``family_cipher_scope``).

    ``refuse_duplicate_condition`` (the user-facing create): an ACTIVE condition that the same
    person already has under the same identity is a 409 ``condition_exists`` carrying the
    existing record's id (``app.services.condition_identity``). Checked under the family lock.

    ``uncoded_display`` (internal; legacy intake answers and archive rows whose system
    was unknown or whose code was empty) keeps a display that differs from the title, encrypted
    with no code. Request DTOs never carry it.

    Onset: ``onset_changes`` holds only the typed onset fields the caller actually
    supplied; they and any reserved pair in ``details`` go through the strict
    ``normalise_record_onset``. ``imported_onset_payload`` is internal and archive-only (no
    request DTO carries it): the original JSON/portable row, whose details come from
    ``normalise_imported_record_onset`` instead."""
    if imported_onset_payload is not None:
        details = normalise_imported_record_onset(imported_onset_payload)
    else:
        details = normalise_record_onset(None, {**(onset_changes or {}), "details": details})
    date_changes: dict[str, object] = {
        "occurred_on": occurred_on,
        "occurred_year": occurred_year,
        "occurred_on_approximate": occurred_on_approximate,
        "ended_on": ended_on,
    }
    if date_precision is not None:
        date_changes["date_precision"] = date_precision
    dates = normalise_record_date(None, date_changes, check_chronology=check_chronology)
    concept: dict[str, object] | None = None
    if code_system is not None or code is not None or code_display is not None:
        if not code_system or code_system not in CODE_SYSTEMS or not code or not code.strip():
            _invalid_record_coding()
        code, code_display = normalise_catalog_concept(
            record_type=record_type,
            title=title,
            code_system=code_system,
            code=code,
            code_display=code_display or title,
        )
        # Store only what the import DTO can read back: the display falls back to an
        # uncapped title, so bound it; a code past the limit is refused, never stored.
        if len(code) > CODE_MAX_LENGTH:
            _invalid_record_coding()
        code_display = code_display[:DISPLAY_MAX_LENGTH]
        concept = {"code": code, "display": code_display}
    else:
        code_system = None
        if uncoded_display and uncoded_display.strip() and uncoded_display != title:
            concept = {"code": None, "display": uncoded_display[:DISPLAY_MAX_LENGTH]}
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    exclude_from_processing = await creation_private(
        session, family_id=family_id, member_id=member_id, explicit=exclude_from_processing
    )
    record = MedicalRecord(
        family_id=family_id,
        member_id=member_id,
        record_type=record_type,
        exclude_from_processing=exclude_from_processing,
        is_hereditary=is_hereditary,
        inheritance_pattern=inheritance_pattern,
        code_system=code_system,
        title_ciphertext=b"",  # set below within the boundary
        **record_date_fields(dates),
    )
    session.add(record)
    await session.flush()  # the inserted id is the one the AAD binds (record:<id>)
    async with family_cipher_scope(
        session, family_id, principal, reason="create record", cipher=cipher
    ) as active:
        if (
            refuse_duplicate_condition
            and record_type == RecordType.condition
            and is_active_condition(dates.ended_on)
        ):
            existing = await find_active_duplicate(
                session,
                active,
                family_id=family_id,
                member_id=member_id,
                key=condition_key(title, code_system, code),
                exclude_id=record.id,
            )
            if existing is not None:
                raise condition_exists_error(existing)
        write_record_content(
            active,
            record,
            changes={"title": title, "body": body, "concept": concept, "details": details},
        )

    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.record_create,
        family_id=family_id,
        resource=str(record.id),
    )
    from app.services.condition_catalog_repair import mark_catalog_repair_pending

    await mark_catalog_repair_pending(session, family_id)
    return record


@dataclass(frozen=True)
class RecordWrite:
    """A committed-by-the-caller PATCH: the row, its decrypted response, whether anything
    effective changed, and every family whose egress the write retired (to publish to)."""

    record: MedicalRecord
    out: RecordOut
    changed: bool
    affected_families: frozenset[uuid.UUID]


async def update_record(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    record_id: uuid.UUID,
    changes: RecordUpdate,
    principal: Principal,
) -> RecordWrite:
    """The one PATCH core: validate the merged date and coding state, then apply it.

    Every refusal (404, 409, 422) is raised before any column or ciphertext changes, so a
    refused write leaves no partial field, audit row or version bump. Omitted fields keep their
    stored value; an explicit all-null coding triad clears the code; a material rename of a
    coded record needs that deliberate replace/clear (``record_coding_choice_required``).
    The caller commits, then invalidates search and publishes."""
    from app.services.private_egress import SourceRef as EgressSource
    from app.services.private_egress import lock_source_egress_families, retire_source_egress

    await lock_source_egress_families(
        session, family_id=family_id, sources=(EgressSource("medical_records", record_id, None),)
    )
    record = await session.scalar(
        select(MedicalRecord)
        .where(MedicalRecord.id == record_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if record is None or record.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "record not found")
    # Reloaded under the lock: a person mid-erasure (or a corrupt pairing) is not editable.
    await get_member(session, family_id, record.member_id, detail="record not found")

    data = changes.model_dump(exclude_unset=True)
    dates = normalise_record_date(record_date_state(record), data)
    was_hereditary = record.is_hereditary
    previous_type, previous_ended = record.record_type, record.ended_on
    scalar_changes: dict[str, object] = record_date_fields(dates) | {
        key: data[key]
        for key in (
            "record_type",
            "exclude_from_processing",
            "is_hereditary",
            "inheritance_pattern",
        )
        if key in data
    }
    new_type = cast(RecordType, scalar_changes.get("record_type", record.record_type))

    async with open_family_cipher(session, family_id, principal, reason="update record") as cipher:
        previous_title = cipher.decrypt_str(
            record.title_ciphertext, context=record.aad_context("title_ciphertext")
        )
        content, system = prepare_record_content(cipher, record, data | {"record_type": new_type})
        scalar_changes["code_system"] = system
        title = cast(str, content.get("title", previous_title))
        if "concept" in content:
            concept = cast(dict[str, Any] | None, content["concept"])
            code = cast(str | None, (concept or {}).get("code"))
        else:
            code, _ = decrypt_concept(cipher, record)
        # Renaming into, reopening into, retyping into (or recoding into) a condition the
        # person already has active is the same duplicate the create refuses. A save that
        # changes none of those (editors resend every field) leaves a legacy duplicate editable.
        if (
            new_type == RecordType.condition
            and is_active_condition(dates.ended_on)
            and (
                title != previous_title
                or "concept" in content
                or previous_type != RecordType.condition
                or not is_active_condition(previous_ended)
            )
        ):
            existing = await find_active_duplicate(
                session,
                cipher,
                family_id=family_id,
                member_id=record.member_id,
                key=condition_key(title, system, code),
                exclude_id=record.id,
            )
            if existing is not None:
                raise condition_exists_error(existing)

        # Validation is complete: apply.
        catalog_changed = any(
            key in scalar_changes and scalar_changes[key] != getattr(record, key)
            for key in ("record_type", "exclude_from_processing", "code_system")
        )
        privacy_flipped = "exclude_from_processing" in scalar_changes and bool(
            scalar_changes["exclude_from_processing"]
        ) != bool(record.exclude_from_processing)
        changed = False
        for key, value in scalar_changes.items():
            if getattr(record, key) != value:
                setattr(record, key, value)
                changed = True
        content_changed = write_record_content(
            cipher, record, changes=content, force_reencrypt=privacy_flipped
        )
        changed = changed or content_changed
        out = decrypted_record_out(cipher, record, include_catalog_repair_status=True)

    affected_families = frozenset({family_id})
    if record.exclude_from_processing or (was_hereditary and data.get("is_hereditary") is False):
        await session.flush()
        affected_families = await retire_source_egress(
            session,
            family_id=family_id,
            source=EgressSource("medical_records", record_id, record.member_id),
        )
    if "exclude_from_processing" in data:
        from app.schemas.record_explanations import SourceRef
        from app.services.record_explanations.lifecycle import invalidate_source

        await invalidate_source(session, family_id, SourceRef(kind="record", id=record.id))
    if catalog_changed or title != previous_title or "concept" in content:
        from app.services.condition_catalog_repair import mark_catalog_repair_pending

        await mark_catalog_repair_pending(session, family_id)
    # One exact change signal for the incremental RAG reindex (its chunks snapshot
    # content_version); a no-op or replayed save does not bump it.
    if changed:
        record.content_version = (record.content_version or 1) + 1
    # Walling a record off from processing (Tier-2) must promptly evict any RAG chunks it
    # already has, so nothing lingers in the vector store (retrieval also filters Tier-2).
    if record.exclude_from_processing:
        await session.execute(delete(RecordChunk).where(RecordChunk.record_id == record.id))
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.record_update,
        family_id=family_id,
        resource=str(record.id),
    )
    return RecordWrite(record, out, changed, affected_families)


def decrypt_title(cipher: FamilyCipher, record: MedicalRecord) -> str:
    return cipher.decrypt_str(
        record.title_ciphertext, context=record.aad_context("title_ciphertext")
    )


def decrypted_record_out(
    cipher: FamilyCipher, record: MedicalRecord, *, include_catalog_repair_status: bool = False
) -> RecordOut:
    """The one decryption of a whole record, for every read that answers with ``RecordOut``."""
    code, code_display = decrypt_concept(cipher, record)
    return record_out(
        record,
        title=decrypt_title(cipher, record),
        body=cipher.decrypt_str(
            record.body_ciphertext, context=record.aad_context("body_ciphertext")
        )
        if record.body_ciphertext
        else None,
        code=code,
        code_display=code_display,
        details=decrypt_details(cipher, record),
        include_catalog_repair_status=include_catalog_repair_status,
    )


async def read_records_for_egress[T](
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    reason: str,
    decode: Callable[[FamilyCipher, MedicalRecord], T],
    limit: int,
    offset: int | None = None,
    member_id: uuid.UUID | None = None,
    record_type: str | None = None,
    record_id: uuid.UUID | None = None,
) -> tuple[list[T], bool]:
    """The one records read for the public API and the AI-assistant connector, newest first, and
    whether more rows follow. There is no way to ask for private records: they are filtered in
    SQL, so one is never counted, paged or decrypted. ``decode`` opens only what the caller
    shows. Audited once; the caller resolves the person.

    The family's shared lock comes before the query: a record made private in between is
    re-read as private, never decrypted from the row as it was."""
    await acquire_family_crypto_read_lock(session, family_id)
    stmt = select(MedicalRecord).where(
        MedicalRecord.family_id == family_id,
        source_predicate("medical_records", family_id=family_id),
    )
    if member_id is not None:
        stmt = stmt.where(MedicalRecord.member_id == member_id)
    if record_type is not None:
        stmt = stmt.where(MedicalRecord.record_type == record_type)
    if record_id is not None:
        stmt = stmt.where(MedicalRecord.id == record_id)
    stmt = (
        stmt.order_by(
            MedicalRecord.occurred_on.desc().nulls_last(),
            MedicalRecord.created_at.desc(),
            MedicalRecord.id,
        )
        .offset(offset)
        .limit(limit + 1)
        .execution_options(populate_existing=True)
    )
    rows = list((await session.execute(stmt)).scalars())
    records, more = rows[:limit], len(rows) > limit
    if not records:
        return [], more

    def _decode_all() -> list[T]:
        decoded: list[T] = []
        for record in records:
            try:
                decoded.append(decode(cipher, record))
            except PrivateSlotUnavailableError:
                if cipher.has_private_key:
                    raise
        return decoded

    async with open_family_cipher(
        session, family_id, principal, reason=reason, for_write=False
    ) as cipher:
        out = await asyncio.to_thread(_decode_all)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.record_read,
        family_id=family_id,
        reason=f"{reason} ({len(out)})",
    )
    return out, more


# Only these may be stored: `record_out` serialises the system as a `TaxonomySystem`.
# The stored coding stays within RecordCreate's limits so every export re-imports.
CODE_MAX_LENGTH = 40
DISPLAY_MAX_LENGTH = 200
# "none" is the vocabulary's no-coding marker, never a stored system.
CODE_SYSTEMS = frozenset(
    system.value for system in TaxonomySystem if system is not TaxonomySystem.none
)


def _invalid_record_coding() -> NoReturn:
    raise HTTPException(
        422,
        {"code": "invalid_record_coding", "message": "Choose a code, or save as free text."},
    )


def _normal_title(value: str) -> str:
    return " ".join(value.split()).casefold()


def prepare_record_content(
    cipher: FamilyCipher, record: MedicalRecord, changes: Mapping[str, object]
) -> tuple[dict[str, object], str | None]:
    """Validate a PATCH's content and coding against the stored record; mutate nothing.

    Returns the content changes for ``write_record_content`` (title/body/details, plus
    ``concept`` only when the coding is deliberately replaced or cleared) and the resulting
    Tier-0 ``code_system``. A replacement keeps unknown keys of the stored concept."""
    current_title = cipher.decrypt_str(
        record.title_ciphertext, context=record.aad_context("title_ciphertext")
    )
    title = changes.get("title", current_title)
    if not isinstance(title, str) or not title.strip():
        raise HTTPException(422, {"code": "invalid_record_title", "message": "Add a title."})
    content = {key: changes[key] for key in ("title", "body", "details") if key in changes}
    if "details" in changes or any(key in changes for key in ONSET_KEYS):
        content["details"] = normalise_record_onset(decrypt_details(cipher, record), changes)
    supplied = set(CODING_KEYS).intersection(changes)
    old = decrypt_concept_payload(cipher, record) or None
    system = record.code_system
    if supplied:
        if supplied != set(CODING_KEYS):
            _invalid_record_coding()
        if all(changes[key] is None for key in CODING_KEYS):
            return content | {"concept": None}, None
        raw_system = changes["code_system"]
        if isinstance(raw_system, enum.Enum):
            raw_system = raw_system.value
        values = (raw_system, changes["code"], changes["code_display"])
        if any(not isinstance(value, str) or not value.strip() for value in values):
            _invalid_record_coding()
        if raw_system not in CODE_SYSTEMS:
            _invalid_record_coding()
        system = cast(str, raw_system)
        code, display = normalise_catalog_concept(
            record_type=RecordType(changes.get("record_type", record.record_type)),
            title=title,
            code_system=system,
            code=cast(str, changes["code"]),
            code_display=cast(str, changes["code_display"]),
        )
        if len(code) > CODE_MAX_LENGTH:
            _invalid_record_coding()
        display = display[:DISPLAY_MAX_LENGTH]
        content["concept"] = (old or {}) | {"code": code, "display": display}
    elif old and old.get("code") and _normal_title(title) != _normal_title(current_title):
        raise HTTPException(
            422,
            {
                "code": "record_coding_choice_required",
                "message": "Choose a matching code, or save as free text.",
            },
        )
    return content, system


def write_record_content(
    cipher: FamilyCipher,
    record: MedicalRecord,
    *,
    changes: Mapping[str, object],
    force_reencrypt: bool = False,
) -> bool:
    """Encrypt only the supplied title/body/concept/details that actually differ, under the
    record's own per-column AAD (``record:<id>|<column>``); untouched ciphertext stays
    byte-identical. Returns whether anything changed. No commit, audit or version bump:
    callers own those (the catalogue repair calls this for its concept-only correction)."""
    assignments: dict[str, bytes | None] = {}
    priv = bool(record.exclude_from_processing)
    for key in ("title", "body", "concept", "details"):
        if key not in changes and not force_reencrypt:
            continue
        column = f"{key}_ciphertext"
        ctx = record.aad_context(column)
        previous = getattr(record, column)
        decoded = cipher.decrypt_str(previous, context=ctx) if previous else None
        current = (
            json.loads(decoded)
            if decoded is not None and key in ("concept", "details")
            else decoded
        )
        if key not in changes:
            if force_reencrypt and current is not None:
                plaintext = (
                    json.dumps(current) if key in ("concept", "details") else cast(str, current)
                )
                assignments[column] = cipher.encrypt_str(plaintext, context=ctx, private=priv)
            continue
        value = changes[key]
        if key == "details":
            value = {
                k: v for k, v in cast(dict[str, str], value or {}).items() if v not in (None, "")
            } or None
        elif key in ("body", "concept"):
            value = value or None
        if current == value and not force_reencrypt:
            continue
        plaintext = json.dumps(value) if key in ("concept", "details") else cast(str, value)
        assignments[column] = (
            cipher.encrypt_str(plaintext, context=ctx, private=priv) if value is not None else None
        )
    for column, encrypted in assignments.items():
        setattr(record, column, encrypted)
    return bool(assignments)


async def import_record(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    data: Mapping[str, object],
    principal: Principal,
    cipher: FamilyCipher | None = None,
) -> MedicalRecord:
    """One readable-export / portable-archive record through the shared writer.

    Accepts both archive spellings (``excluded_from_processing``, portable ``display``).
    A legacy row whose code is empty, or whose system is unknown, is free text that
    keeps a distinct display, as the old importers treated it. Absent
    ``date_precision`` derives day/unknown from ``occurred_on``; an invalid shape is a 422 the
    caller's transaction rolls back whole. Never commits."""
    # Onset first: a known-pair conflict is `invalid_onset_age`, and the archive-only
    # adapter (not the strict interactive normaliser) decides the stored details below.
    normalise_imported_record_onset(data)
    payload = {
        key: value
        for key, value in data.items()
        if key in RecordCreate.model_fields and key not in ONSET_KEYS
    }
    payload["member_id"] = member_id
    payload["exclude_from_processing"] = data.get(
        "excluded_from_processing", data.get("exclude_from_processing", False)
    )
    if "code_display" not in payload and "display" in data:
        payload["code_display"] = data["display"]
    code = payload.get("code")
    # An unknown/invalid/`none` system imports as uncoded (never a 422).
    system = normalise_record_code_system(payload.get("code_system"))
    # A legacy over-long code cannot be re-validated: keep the record as free text.
    uncoded_display: str | None = None
    over_long = isinstance(code, str) and len(code) > CODE_MAX_LENGTH
    if system is None or not code or over_long:
        # Only an unknown system keeps a distinct display (uncoded, as the old importers did);
        # an empty or over-long code is plain free text.
        display = payload.get("code_display")
        if system is None and code and not over_long and isinstance(display, str):
            uncoded_display = display
        payload.update(code_system=None, code=None, code_display=None)
    else:
        payload["code_system"] = system
        if isinstance(payload.get("code_display"), str):
            payload["code_display"] = cast(str, payload["code_display"])[:DISPLAY_MAX_LENGTH]
    try:
        request = RecordCreate.model_validate(payload)
    except ValidationError:
        raise HTTPException(
            422, {"code": "invalid_record_import", "message": "A record in the file is invalid."}
        ) from None
    fields = request.model_dump(exclude_unset=True)
    if "date_precision" in fields and fields["date_precision"] is None:
        _invalid_record_date()
    if isinstance(fields.get("code_system"), enum.Enum):
        fields["code_system"] = fields["code_system"].value
    fields.pop("member_id")
    return await create_record(
        session,
        family_id=family_id,
        member_id=member_id,
        principal=principal,
        cipher=cipher,
        # An archive keeps its history as saved: shape is validated, chronology is not.
        check_chronology=False,
        imported_onset_payload=data,
        uncoded_display=uncoded_display,
        **fields,
    )


async def active_duplicate_condition_id(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    principal: Principal,
    title: str,
    code_system: str | None,
    code: str | None,
) -> uuid.UUID | None:
    """The person's active condition this one would duplicate, for paths that MERGE into it
    (intake) instead of refusing. Opens the boundary read-only, audited like any unwrap."""
    async with open_family_cipher(
        session, family_id, principal, reason="check duplicate condition"
    ) as cipher:
        return await find_active_duplicate(
            session,
            cipher,
            family_id=family_id,
            member_id=member_id,
            key=condition_key(title, code_system, code),
        )


def decrypt_concept(cipher: FamilyCipher, record: MedicalRecord) -> tuple[str | None, str | None]:
    """Return (code, display) from the encrypted concept blob, if any."""
    data = decrypt_concept_payload(cipher, record)
    return data.get("code"), data.get("display")


def decrypt_concept_payload(cipher: FamilyCipher, record: MedicalRecord) -> dict[str, Any]:
    """Decode once in the shared core; repair retains unknown concept fields."""
    if not record.concept_ciphertext:
        return {}
    return cast(
        dict[str, Any],
        json.loads(
            cipher.decrypt_str(
                record.concept_ciphertext, context=record.aad_context("concept_ciphertext")
            )
        ),
    )


def decrypt_details(cipher: FamilyCipher, record: MedicalRecord) -> dict[str, str] | None:
    if not record.details_ciphertext:
        return None
    return json.loads(
        cipher.decrypt_str(
            record.details_ciphertext, context=record.aad_context("details_ciphertext")
        )
    )


def record_out(
    record: MedicalRecord,
    *,
    title: str,
    body: str | None,
    code: str | None = None,
    code_display: str | None = None,
    details: dict[str, str] | None = None,
    include_catalog_repair_status: bool = False,
) -> RecordOut:
    from app.services.condition_catalog_repair import catalog_repair_decision

    # A pre-repair or restored row may still hold a system outside the taxonomy: it reads
    # as uncoded (the display stays), never as an error.
    system = normalise_record_code_system(record.code_system)
    if system is None:
        code = None
    return RecordOut(
        id=record.id,
        member_id=record.member_id,
        record_type=record.record_type,
        **record_date_fields(record_date_state(record)),
        title=title,
        body=body,
        exclude_from_processing=record.exclude_from_processing,
        is_hereditary=record.is_hereditary,
        inheritance_pattern=record.inheritance_pattern,
        code_system=TaxonomySystem(system) if system else None,
        code=code,
        code_display=code_display,
        details=details,
        **onset_fields(details),
        catalog_repair_status=(
            catalog_repair_decision(
                record_type=record.record_type,
                title=title,
                code_system=system,
                code=code,
                code_display=code_display,
            )
            if include_catalog_repair_status
            else None
        ),
    )


async def delete_record(session: AsyncSession, row: MedicalRecord) -> frozenset[uuid.UUID]:
    """Retain linked-event privacy and remove explanations in the delete transaction."""
    from app.schemas.record_explanations import SourceRef
    from app.services.condition_catalog_repair import mark_catalog_repair_pending
    from app.services.private_egress import lock_source_egress_families
    from app.services.record_explanations.lifecycle import invalidate_source

    await lock_source_egress_families(session, family_id=row.family_id, sources=())
    from app.services.private_egress import SourceRef as EgressSource
    from app.services.private_egress import retire_source_egress

    affected = await retire_source_egress(
        session,
        family_id=row.family_id,
        source=EgressSource("medical_records", row.id, row.member_id),
    )
    await preserve_linked_event_privacy(
        session, MedicalRecord.__table__, MedicalRecord.id == row.id
    )
    await invalidate_source(session, row.family_id, SourceRef(kind="record", id=row.id))
    await session.delete(row)
    await mark_catalog_repair_pending(session, row.family_id)

    return affected
