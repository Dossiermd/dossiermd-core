"""Canonical stored document passages; explanation requests never parse uploads."""

import hashlib
import json
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document
from app.schemas.record_explanations import (
    EvidenceBlock,
    ExplanationReason,
    SourceCoverage,
    SourceRef,
    SourceSnapshot,
)
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.principal import Principal


def _passages(text: str) -> list[tuple[int, str]]:
    """Keep literal layout and neighbouring headings/tables; never infer columns.

    Pack paragraphs into bounded passages. Attach a Markdown table to the preceding
    paragraph (usually its heading). Only an oversized unit needs a hard split.
    Offsets refer to the canonical stored text, including whitespace.
    """
    units = re.findall(r".+?(?:\n\s*\n|\Z)", text, flags=re.DOTALL)
    grouped: list[str] = []
    for unit in units:
        if unit.lstrip().startswith("|") and grouped:
            grouped[-1] += unit
        else:
            grouped.append(unit)
    passages: list[tuple[int, str]] = []
    offset = 0
    pending = ""
    for unit in grouped:
        if pending and len(pending) + len(unit) > 24_000:
            passages.append((offset, pending))
            offset += len(pending)
            pending = ""
        while len(unit) > 24_000:
            # Prefer intact rows; an exceptionally long single row still has to split.
            end = unit.rfind("\n", 0, 24_000) + 1 or 24_000
            passages.append((offset, unit[:end]))
            offset += end
            unit = unit[end:]
        pending += unit
    if pending:
        passages.append((offset, pending))
    return passages


def document_snapshot(document: Document, cipher: FamilyCipher) -> SourceSnapshot:
    """Builder for already-authorised export; preload both deferred text columns."""
    from app.services.record_explanations.sources import ExplanationUnavailable

    text = (
        cipher.decrypt_str(
            document.text_ciphertext, context=document.aad_context("text_ciphertext")
        )
        if document.text_ciphertext
        else ""
    )
    if not text.strip():
        raise ExplanationUnavailable(ExplanationReason.no_readable_text)
    metadata = (
        json.loads(
            cipher.decrypt_str(
                document.extraction_metadata_ciphertext,
                context=document.aad_context("extraction_metadata_ciphertext"),
            )
        )
        if document.extraction_metadata_ciphertext
        else {"method": "unknown", "completeness": "unknown"}
    )
    coverage = SourceCoverage(scope="extracted_text", **metadata)
    if coverage.text_truncated:
        coverage = coverage.model_copy(update={"completeness": "partial"})
    ref = SourceRef(kind="document", id=document.id)
    canonical = {
        "id": str(document.id),
        "member_id": str(document.member_id),
        "filename": document.filename,
        "content_type": document.content_type,
        "document_type": document.document_type.value,
        "document_date": document.document_date.isoformat() if document.document_date else None,
        "collection_id": str(document.collection_id) if document.collection_id else None,
        "tags": document.tags,
        "parse_status": document.parse_status.value,
        "exclude_from_processing": document.exclude_from_processing,
        "text": text,
    }
    # Preserve revisions of existing unnamed sources and historical explanations.
    if document.display_name is not None:
        canonical["display_name"] = document.display_name
    revision_data = dict(
        source=ref.model_dump(mode="json"),
        family_id=str(document.family_id),
        canonical=canonical,
        coverage=coverage.model_dump(mode="json"),
        content_version=document.content_version,
    )
    revision = hashlib.sha256(
        json.dumps(revision_data, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    return SourceSnapshot(
        source=ref,
        family_id=document.family_id,
        member_id=document.member_id,
        title=document.display_name or document.filename,
        occurred_on=document.document_date,
        canonical=canonical,
        coverage=coverage,
        revision=revision,
        blocks=[
            EvidenceBlock(
                id=f"document:{document.id}/text/{offset}",
                source=ref,
                label=f"Passage {index + 1}",
                field_path=f"/text/{offset}",
                text=passage,
            )
            for index, (offset, passage) in enumerate(_passages(text))
        ],
    )


async def load_document_source(
    session: AsyncSession,
    family_id: UUID,
    ref: SourceRef,
    principal: Principal,
    *,
    user_id: UUID,
    expected_member_id: UUID | None = None,
) -> SourceSnapshot:
    from app.services.record_explanations.sources import authorize_source

    document = await session.scalar(
        select(Document)
        .execution_options(populate_existing=True)
        .where(Document.id == ref.id, Document.family_id == family_id)
    )
    document = await authorize_source(
        session,
        family_id,
        document,
        user_id=user_id,
        flag="documents",
        expected_member_id=expected_member_id,
    )
    # Fetch sensitive columns only after scope, feature and processing gates succeed.
    await session.refresh(document, ["text_ciphertext", "extraction_metadata_ciphertext"])
    async with open_family_cipher(
        session, family_id, principal, reason="explain document source", for_write=False
    ) as cipher:
        return document_snapshot(document, cipher)
