"""Readable data export (the user's right to leave).

Export produces a *decrypted, portable* copy of a family's data on demand. It
goes through the crypto boundary (so every export is audited) and includes
everything the family owns — including Tier-2 records, because this is the user
taking their own data, not a background agent reading it.

Formats:
* ``json`` — canonical, complete, lossless (``dossiermd.export.v1``).
* ``fhir`` — HL7 FHIR Bundle for interoperability with other health systems.

Human-readable PDF is a planned format layered on top of the JSON export.
"""

from __future__ import annotations

import contextlib
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.export import fhir
from app.models.audit import AuditAction
from app.models.document import Document, RecordDocumentLink
from app.models.family import Family, FamilyMember
from app.models.record import MedicalRecord
from app.models.relationship import MemberRelationship
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.security.grant_context import is_grant_header_request
from app.security.principal import Principal
from app.security.tno_metadata import (
    hydrate_document_names_with_cipher,
    hydrate_member_names_with_cipher,
)
from app.services.record_onset import onset_fields
from app.services.records import decrypt_concept, decrypt_details, record_date_state


def _record_entry(cipher: FamilyCipher, r: MedicalRecord) -> dict[str, Any]:
    dates = record_date_state(r)
    code, code_display = decrypt_concept(cipher, r)
    return {
        "id": str(r.id),
        "member_id": str(r.member_id),
        "record_type": r.record_type.value,
        # Day / year / unknown, the coding, details and end date ride
        # the readable export too (re-imported through the one writer).
        "date_precision": dates.precision,
        "occurred_on": dates.occurred_on.isoformat() if dates.occurred_on else None,
        "occurred_year": dates.occurred_year,
        "occurred_on_approximate": dates.approximate,
        "ended_on": dates.ended_on.isoformat() if dates.ended_on else None,
        "code_system": r.code_system,
        "code": code,
        "code_display": code_display,
        "details": (details := decrypt_details(cipher, r)),
        # The typed onset projection beside the reserved detail keys.
        **onset_fields(details),
        "title": cipher.decrypt_str(r.title_ciphertext, context=r.aad_context("title_ciphertext")),
        "body": (
            cipher.decrypt_str(r.body_ciphertext, context=r.aad_context("body_ciphertext"))
            if r.body_ciphertext
            else None
        ),
        "excluded_from_processing": r.exclude_from_processing,
        "is_hereditary": r.is_hereditary,
        "inheritance_pattern": (r.inheritance_pattern.value if r.inheritance_pattern else None),
    }


async def _collect(
    session: AsyncSession, family_id: uuid.UUID, principal: Principal
) -> dict[str, Any]:
    family = await session.get(Family, family_id)
    if family is None:
        raise LookupError(f"family {family_id} not found")

    members = list(
        (
            await session.execute(select(FamilyMember).where(FamilyMember.family_id == family_id))
        ).scalars()
    )
    records = list(
        (
            await session.execute(select(MedicalRecord).where(MedicalRecord.family_id == family_id))
        ).scalars()
    )
    relationships = list(
        (
            await session.execute(
                select(MemberRelationship).where(MemberRelationship.family_id == family_id)
            )
        ).scalars()
    )
    documents = list(
        (await session.execute(select(Document).where(Document.family_id == family_id))).scalars()
    )
    doc_links = (
        await session.execute(
            select(RecordDocumentLink.document_id, RecordDocumentLink.record_id).where(
                RecordDocumentLink.family_id == family_id,
                RecordDocumentLink.document_id.isnot(None),  # document links only
            )
        )
    ).all()
    links_by_doc: dict[str, list[str]] = {}
    for doc_id, rec_id in doc_links:
        links_by_doc.setdefault(str(doc_id), []).append(str(rec_id))

    decrypted: list[dict[str, Any]] = []
    async with open_family_cipher(
        session, family_id, principal, reason="user data export", for_write=False
    ) as cipher:
        # A device asked for this file, so it must be whole: a private entry the device has no
        # key for stops the export (428) instead of being left out in silence.
        if is_grant_header_request():
            cipher._can_retry_private = True
        # A self-keyed family keeps names only as ciphertext; the columns hold placeholders.
        for m in members:
            hydrate_member_names_with_cipher(cipher, m)
        for d in documents:
            with contextlib.suppress(PrivateSlotUnavailableError):
                hydrate_document_names_with_cipher(cipher, d)
        for r in records:
            try:
                decrypted.append(_record_entry(cipher, r))
            except PrivateSlotUnavailableError:
                # A private record this grant cannot open stays out, as in every archive.
                if cipher._dk_private is None:
                    continue
                raise

    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.data_export,
        family_id=family_id,
        reason=f"exported {len(decrypted)} records",
    )
    return {
        "family": {"id": str(family.id), "name": family.name},
        "members": [
            {
                "id": str(m.id),
                "display_name": m.display_name,
                "relationship_label": m.relationship_label,
                "sex": m.sex.value if m.sex else None,
                "birth_year": m.birth_year,
                "birth_date": m.birth_date.isoformat() if m.birth_date else None,
                "is_deceased": m.is_deceased,
                "deceased_on": m.deceased_on.isoformat() if m.deceased_on else None,
                "deceased_on_approximate": m.deceased_on_approximate,
                "blood_type": m.blood_type,
                "sleep_target_min": m.sleep_target_min,
                "is_self": m.is_self,
            }
            for m in members
        ],
        "relationships": [
            {
                "from_member_id": str(rel.from_member_id),
                "to_member_id": str(rel.to_member_id),
                "relation_type": rel.relation_type.value,
                "note": rel.note,
                "half": rel.half,
                "biological": rel.biological,
            }
            for rel in relationships
        ],
        "records": decrypted,
        "documents": [
            {
                "id": str(d.id),
                "member_id": str(d.member_id),
                "filename": d.filename,
                "display_name": d.display_name,
                "content_type": d.content_type,
                "size_bytes": d.size_bytes,
                "document_type": d.document_type.value,
                "document_date": d.document_date.isoformat() if d.document_date else None,
                "linked_record_ids": links_by_doc.get(str(d.id), []),
                # Raw bytes are not inlined here — fetch them via the per-document
                # download endpoint, or restore from an encrypted backup archive.
            }
            for d in documents
        ],
    }


async def export_family(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    fmt: str = "json",
) -> dict[str, Any]:
    data = await _collect(session, family_id, principal)
    if fmt == "json":
        return {"format": "dossiermd.export.v1", **data}
    if fmt == "fhir":
        return fhir.to_bundle(data)
    raise ValueError(f"unsupported export format {fmt!r} (use 'json' or 'fhir')")
