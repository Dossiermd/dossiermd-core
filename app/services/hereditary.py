"""Hereditary-risk computation: the hereditary conditions present in a person's
blood relatives — what they may be predisposed to.

One implementation, reused by the person-profile endpoint and the physician
report builder. Requires an already-open ``FamilyCipher`` so the caller controls
the crypto-boundary scope (and its audit)."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import FamilyMember
from app.models.record import MedicalRecord
from app.models.relationship import MemberRelationship
from app.schemas import HereditaryRiskItem
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.security.tno_metadata import hydrate_member_names_with_cipher
from app.services.private_egress import EgressPurpose, source_predicate
from app.services.record_onset import onset_fields
from app.services.tree import classify_relations, compute_tree, relation_label


def _risk_dates(record: MedicalRecord) -> dict[str, object]:
    """Precision-preserving date of a relative's record (no end date on a risk row)."""
    from app.services.records import record_date_fields, record_date_state

    fields = record_date_fields(record_date_state(record))
    fields.pop("ended_on")
    return fields


async def compute_hereditary_risk(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    cipher: FamilyCipher,
    *,
    include_excluded: bool = False,
    include_relative_names: bool = True,
) -> list[HereditaryRiskItem]:
    """Hereditary conditions in a person's blood relatives. By default records the
    user marked Tier-2 (``exclude_from_processing``) are omitted — that flag means
    "no agent may read this", so it must hold on any non-owner egress (e.g. the
    unauthenticated physician report). The authenticated owner endpoint may set
    ``include_excluded=True`` to show the user their own family's data.

    ``include_relative_names=False`` drops the relative's name from each item (the
    physician report sets this): a relative is a *third party* who never consented to
    a clinician seeing their name, and the name carries no clinical value — family
    history is meaningful by relationship + condition + onset, not by who. The catalogue
    code goes with it: it only serves the app's own grouping of duplicate records. The
    relationship itself is still re-identifying in a small family, so this is data
    minimisation, not anonymisation."""
    from app.services.records import (
        decrypt_concept,
        decrypt_details,
        normalise_record_code_system,
    )

    members = list(
        (
            await session.execute(select(FamilyMember).where(FamilyMember.family_id == family_id))
        ).scalars()
    )
    for m in members:
        hydrate_member_names_with_cipher(cipher, m)
    names = {m.id: m.display_name for m in members}
    sex = {m.id: (m.sex.value if m.sex else None) for m in members}
    relationships = list(
        (
            await session.execute(
                select(MemberRelationship).where(MemberRelationship.family_id == family_id)
            )
        ).scalars()
    )
    graph = compute_tree(relationships, member_id)
    kinds = classify_relations(relationships, member_id)
    hered_stmt = select(MedicalRecord).where(
        MedicalRecord.family_id == family_id,
        MedicalRecord.is_hereditary.is_(True),
    )
    hered_stmt = hered_stmt.where(
        source_predicate(
            "medical_records",
            family_id=family_id,
            purpose=EgressPurpose.COPY_OF_RECORD
            if include_excluded
            else EgressPurpose.PUBLIC_SHARE,
        )
    )
    hered = list((await session.execute(hered_stmt)).scalars())
    relevant = [
        r for r in hered if r.member_id != member_id and (graph.degrees.get(r.member_id) or 0) >= 1
    ]
    out: list[HereditaryRiskItem] = []
    for r in relevant:
        try:
            title = cipher.decrypt_str(
                r.title_ciphertext, context=r.aad_context("title_ciphertext")
            )
            details = decrypt_details(cipher, r)
            # As ``record_out`` reads it: a system outside the taxonomy means uncoded.
            system = normalise_record_code_system(r.code_system) if include_relative_names else None
            code = decrypt_concept(cipher, r)[0] if system else None
        except PrivateSlotUnavailableError:
            if cipher._dk_private is None:
                continue
            raise
        out.append(
            HereditaryRiskItem(
                title=title,
                code_system=system if code else None,
                code=code,
                relative_id=r.member_id,
                relative_name=(
                    names.get(r.member_id, "Relative") if include_relative_names else None
                ),
                relation=relation_label(kinds.get(r.member_id), sex.get(r.member_id)),
                degree=graph.degrees.get(r.member_id),
                inheritance_pattern=(
                    r.inheritance_pattern.value if r.inheritance_pattern else None
                ),
                **_risk_dates(r),
                # Decrypted only for the already SQL-filtered relevant records.
                **onset_fields(details),
            )
        )
    out.sort(key=lambda i: (i.degree or 99, i.title))
    return out
