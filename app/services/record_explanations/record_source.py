"""All MedicalRecord variants share the canonical record representation."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.record import MedicalRecord, RecordType
from app.schemas.record_explanations import SourceKind, SourceRef, SourceSnapshot
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.principal import Principal
from app.services.records import decrypt_concept, decrypt_details, record_out

RECORD_FLAGS = {
    RecordType.medication: "medications",
    RecordType.lab_result: "labs",
    RecordType.immunization: "immunizations",
    RecordType.family_history: "family_history",
}


def record_snapshot(record: MedicalRecord, cipher: FamilyCipher) -> SourceSnapshot:
    """Canonical builder for callers that already authorised processing of this row."""
    from app.services.record_explanations.sources import structured_snapshot

    title = cipher.decrypt_str(
        record.title_ciphertext, context=record.aad_context("title_ciphertext")
    )
    code, display = decrypt_concept(cipher, record)
    canonical = record_out(
        record,
        title=title,
        body=cipher.decrypt_str(
            record.body_ciphertext, context=record.aad_context("body_ciphertext")
        )
        if record.body_ciphertext
        else None,
        code=code,
        code_display=display,
        details=decrypt_details(cipher, record),
    ).model_dump(mode="json")
    return structured_snapshot(
        source=SourceRef(kind=SourceKind.record, id=record.id),
        family_id=record.family_id,
        member_id=record.member_id,
        title=title,
        occurred_on=record.occurred_on,
        record_type=record.record_type,
        canonical=canonical,
        revision_metadata={"content_version": record.content_version},
    )


async def load_record_source(
    session: AsyncSession,
    family_id: UUID,
    ref: SourceRef,
    principal: Principal,
    *,
    user_id: UUID,
    expected_member_id: UUID | None = None,
) -> SourceSnapshot:
    from app.services.record_explanations.sources import authorize_source

    record = await session.scalar(
        select(MedicalRecord)
        .execution_options(populate_existing=True)
        .where(
            MedicalRecord.id == ref.id,
            MedicalRecord.family_id == family_id,
        )
    )
    record = await authorize_source(
        session,
        family_id,
        record,
        user_id=user_id,
        flag=RECORD_FLAGS.get(record.record_type) if record else None,
        expected_member_id=expected_member_id,
    )
    async with open_family_cipher(
        session, family_id, principal, reason="explain record source", for_write=False
    ) as cipher:
        return record_snapshot(record, cipher)
