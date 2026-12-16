"""When two condition records are "the same condition" for one person.

One definition, used by the create/update refusal (``condition_exists``) and by the hub list
(one hub per condition identity). TWIN: ``web/src/lib/conditionIdentity.ts`` <->
Android ``ui/ConditionIdentity.kt`` <-> iOS ``UI/ConditionIdentity.swift``.

Identity is the catalogue code when BOTH records carry one in the same system, otherwise the
normalised name (casefolded, trimmed, whitespace collapsed). A coded and an uncoded record
therefore match on their names, and ``E10`` never matches ``E11``.
"""

from __future__ import annotations

import datetime
import unicodedata
import uuid
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.record import MedicalRecord, RecordType
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError

CONDITION_EXISTS = "condition_exists"
CONDITION_EXISTS_MESSAGE = "That condition is already on this person's record."


def normalise_condition_name(name: str) -> str:
    """NFC, casefold, trim and collapse any run of whitespace (``str.split`` covers NBSP, NEL).

    The client twins NFC + lowercase instead of casefold, so a hint can miss a match this
    function makes (``ß`` vs ``ss``); the refusal here is the authority."""
    return " ".join(unicodedata.normalize("NFC", name).casefold().split())


@dataclass(frozen=True)
class ConditionKey:
    name: str
    code_system: str | None
    code: str | None


def condition_key(title: str, code_system: str | None, code: str | None) -> ConditionKey:
    coded = bool(code_system and code and code.strip())
    return ConditionKey(
        name=normalise_condition_name(title),
        code_system=code_system.strip().casefold() if coded and code_system else None,
        code=code.strip().casefold() if coded and code else None,
    )


def same_condition(a: ConditionKey, b: ConditionKey) -> bool:
    if a.code is not None and b.code is not None and a.code_system == b.code_system:
        return a.code == b.code
    return bool(a.name) and a.name == b.name


def is_active_condition(ended_on: datetime.date | None, today: datetime.date | None = None) -> bool:
    """Not ended, or ended only in the future (still ongoing today)."""
    return ended_on is None or ended_on > (today or datetime.datetime.now(datetime.UTC).date())


def condition_exists_error(record_id: uuid.UUID) -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        {
            "code": CONDITION_EXISTS,
            "message": CONDITION_EXISTS_MESSAGE,
            "record_id": str(record_id),
        },
    )


async def find_active_duplicate(
    session: AsyncSession,
    cipher: FamilyCipher,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    key: ConditionKey,
    exclude_id: uuid.UUID | None = None,
) -> uuid.UUID | None:
    """The OLDEST active condition (not ended, or ending in the future) with this identity."""
    # Local import: ``records`` imports this module's error helper at call time only.
    from app.services.records import decrypt_concept

    today = datetime.datetime.now(datetime.UTC).date()
    stmt = (
        select(MedicalRecord)
        .where(
            MedicalRecord.family_id == family_id,
            MedicalRecord.member_id == member_id,
            MedicalRecord.record_type == RecordType.condition,
            or_(MedicalRecord.ended_on.is_(None), MedicalRecord.ended_on > today),
        )
        .order_by(MedicalRecord.created_at, MedicalRecord.id)
        # The caller opened ``cipher`` after taking the family crypto lock, so these rows must be
        # read as they are NOW: an instance already in the session from before a key rotation
        # committed would carry the old ciphertext and fail to open under the new key (the same
        # reason ``update_record`` loads its own row with populate_existing).
        .execution_options(populate_existing=True)
    )
    if exclude_id is not None:
        # In SQL, not after loading: populate_existing would otherwise refresh the row the caller
        # is editing and discard its unflushed changes.
        stmt = stmt.where(MedicalRecord.id != exclude_id)
    for row in (await session.execute(stmt)).scalars():
        try:
            title = cipher.decrypt_str(
                row.title_ciphertext, context=row.aad_context("title_ciphertext")
            )
            code, _display = decrypt_concept(cipher, row)
        except PrivateSlotUnavailableError:
            if cipher.has_private_key:
                raise
            continue  # a locked private record cannot be compared
        if same_condition(key, condition_key(title, row.code_system, code)):
            return row.id
    return None
