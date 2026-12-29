"""Authorised, bounded source snapshots. Revisions are sensitive: persist encrypted only."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.models.document import Document
from app.models.family import FamilyMember, Membership
from app.models.lab import LabPanel
from app.models.record import MedicalRecord, RecordType
from app.models.supplement import Supplement
from app.models.user import User
from app.schemas.record_explanations import (
    MAX_MANIFEST_BLOCKS,
    EvidenceBlock,
    ExplanationReason,
    SourceCoverage,
    SourceRef,
    SourceSnapshot,
)
from app.security.principal import Principal
from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy
from app.services.private_egress import (
    SourceRef as ProcessingSourceRef,
)
from app.services.private_egress import (
    lock_source_egress_families,
    processing_sources_eligible,
)
from app.services.record_explanations.document_source import load_document_source
from app.services.record_explanations.lab_source import load_lab_source
from app.services.record_explanations.record_source import load_record_source
from app.services.record_explanations.regimen_source import load_regimen_source


class ExplanationUnavailable(Exception):
    """Safe codes only; source_not_found is a uniform 404, invalid_selection a 422."""

    def __init__(self, code: ExplanationReason | Literal["source_not_found", "invalid_selection"]):
        self.code = code.value if isinstance(code, ExplanationReason) else code
        super().__init__(self.code)


LOADERS = {
    "document": load_document_source,
    "record": load_record_source,
    "lab_panel": load_lab_source,
    "supplement": load_regimen_source,
}


async def authorize_source[SourceRow: MedicalRecord | LabPanel | Supplement | Document](
    session: AsyncSession,
    family_id: UUID,
    row: SourceRow | None,
    *,
    user_id: UUID,
    flag: str | None,
    expected_member_id: UUID | None = None,
) -> SourceRow:
    """Check scope and current access before any child reads or key unwrap."""
    if row is None or row.family_id != family_id:
        raise ExplanationUnavailable("source_not_found")
    if expected_member_id is not None and row.member_id != expected_member_id:
        raise ExplanationUnavailable("source_not_found")
    member = await session.get(FamilyMember, row.member_id, populate_existing=True)
    membership = await session.scalar(
        select(Membership.id).where(
            Membership.family_id == family_id, Membership.user_id == user_id
        )
    )
    user = await session.get(User, user_id, populate_existing=True)
    if member is None or member.family_id != family_id or membership is None or user is None:
        raise ExplanationUnavailable("source_not_found")
    if (
        flag is not None
        and not (
            await evaluate_target_policy(
                session, PolicyActor(user_id), family_id, flag, PolicyAction("read", "explanation")
            )
        ).allowed
    ):
        raise ExplanationUnavailable("source_not_found")
    source = ProcessingSourceRef(row.__tablename__, row.id, row.member_id)
    await lock_source_egress_families(session, family_id=family_id, sources=(source,), shared=True)
    if not await processing_sources_eligible(
        session, family_id=family_id, sources=(source,), member_ids=frozenset({row.member_id})
    ):
        raise ExplanationUnavailable(ExplanationReason.excluded_from_processing)
    return row


async def load_source(
    session: AsyncSession,
    family_id: UUID,
    ref: SourceRef,
    principal: Principal,
    *,
    user_id: UUID,
    expected_member_id: UUID | None = None,
) -> SourceSnapshot:
    """Load one source only. Related callers pass the primary's expected_member_id."""
    loader = LOADERS.get(ref.kind.value)
    if loader is None:
        raise ExplanationUnavailable("source_not_found")
    await authorize_source_ref(session, family_id, ref, user_id=user_id)
    return await loader(
        session,
        family_id,
        ref,
        principal,
        user_id=user_id,
        expected_member_id=expected_member_id,
    )


def structured_snapshot(
    *,
    source: SourceRef,
    family_id: UUID,
    member_id: UUID,
    title: str,
    occurred_on: date | None,
    canonical: dict[str, Any],
    record_type: RecordType | None = None,
    revision_metadata: dict[str, Any] | None = None,
) -> SourceSnapshot:
    """Lossless per-field evidence; long values split, never silently clipped.

    Canonical values must already be JSON serialisable. Coverage and source ownership
    participate in the digest. The digest has no safe plaintext persistence channel.
    """
    coverage = SourceCoverage(scope="structured_record", completeness="complete")
    blocks = []
    for key, value in canonical.items():
        values = list(enumerate(value)) if isinstance(value, list) else [(None, value)]
        # An empty collection still carries meaningful information.
        if not values:
            values = [(None, [])]
        for index, item in values:
            path = f"/{key}" + (f"/{index}" if index is not None else "")
            text = (
                json.dumps(item, ensure_ascii=False, sort_keys=True)
                if not isinstance(item, str)
                else item
            )
            text = f"{key}: {text}"
            for part, start in enumerate(range(0, len(text), 24_000)):
                blocks.append(
                    EvidenceBlock(
                        id=f"{source.kind.value}:{source.id}{path}/{part}",
                        source=source,
                        label=key.replace("_", " "),
                        field_path=path,
                        text=text[start : start + 24_000],
                    )
                )
    if len(blocks) > MAX_MANIFEST_BLOCKS:
        raise ExplanationUnavailable(ExplanationReason.selection_required)
    revision_data = dict(
        source=source.model_dump(mode="json"),
        family_id=str(family_id),
        member_id=str(member_id),
        canonical=canonical,
        coverage=coverage.model_dump(mode="json"),
        metadata=revision_metadata,
    )
    revision = hashlib.sha256(
        json.dumps(revision_data, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    return SourceSnapshot(
        source=source,
        family_id=family_id,
        member_id=member_id,
        title=title if 0 < len(title) <= 800 else "Record",
        occurred_on=occurred_on,
        record_type=record_type,
        canonical=canonical,
        revision=revision,
        blocks=blocks,
        coverage=coverage,
    )


def prepare_evidence(
    sources: list[SourceSnapshot], block_ids: list[str] | None
) -> list[EvidenceBlock]:
    if len({s.family_id for s in sources}) != 1 or len({s.member_id for s in sources}) != 1:
        raise ExplanationUnavailable("source_not_found")
    available = {b.id: b for s in sources for b in s.blocks}
    if len(available) != sum(len(s.blocks) for s in sources):
        raise ExplanationUnavailable("invalid_selection")
    selected = list(available) if block_ids is None else block_ids
    if (
        (block_ids is not None and len(block_ids) > 256)
        or len(selected) != len(set(selected))
        or any(i not in available for i in selected)
    ):
        raise ExplanationUnavailable("invalid_selection")
    blocks = [available[i] for i in selected]
    if not blocks:
        raise ExplanationUnavailable(ExplanationReason.no_readable_text)
    if sum(len(b.text) for b in blocks) > 24_000:
        raise ExplanationUnavailable(ExplanationReason.selection_required)
    return blocks


async def authorize_source_ref(
    session: AsyncSession,
    family_id: UUID,
    ref: SourceRef,
    *,
    user_id: UUID,
) -> MedicalRecord | Document | LabPanel | Supplement:
    """Metadata-only entry for source discovery, including unreadable imported documents.

    Shares domain/ownership/privacy authorization with evidence loaders; never opens a
    cipher or reconstructs evidence from an explanation. Historical policy stays separate.
    """
    from app.services.record_explanations.record_source import RECORD_FLAGS

    models: dict[str, type[MedicalRecord] | type[Document] | type[LabPanel] | type[Supplement]] = {
        "record": MedicalRecord,
        "document": Document,
        "lab_panel": LabPanel,
        "supplement": Supplement,
    }
    model = models[ref.kind.value]
    columns = [model.id, model.family_id, model.member_id, model.exclude_from_processing]
    if model is MedicalRecord:
        columns.append(MedicalRecord.record_type)
    elif model is Supplement:
        columns.append(Supplement.kind)
    row = await session.scalar(
        select(model)
        .options(load_only(*columns))
        .where(model.id == ref.id)
        .execution_options(populate_existing=True)
    )
    if isinstance(row, MedicalRecord):
        flag = RECORD_FLAGS.get(row.record_type)
    elif isinstance(row, Supplement):
        flag = "medications" if row.kind == "medication" else "supplements"
    else:
        flag = "documents" if ref.kind.value == "document" else "labs"
    if not isinstance(row, (MedicalRecord, Document, LabPanel, Supplement)):
        raise ExplanationUnavailable("source_not_found")
    return await authorize_source(session, family_id, row, user_id=user_id, flag=flag)
