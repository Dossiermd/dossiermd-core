"""Private, versioned portable derived artifacts. No inference or public DTO changes."""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from typing import Any, Literal, Self, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document
from app.models.lab import LabPanel, LabResult
from app.models.record import MedicalRecord
from app.models.record_explanation import RecordExplanation, RecordExplanationSource
from app.models.supplement import Supplement, SupplementSpan
from app.schemas.record_explanations import ExplanationResult, SourceRef
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.services.record_explanations.document_source import document_snapshot
from app.services.record_explanations.lab_source import lab_snapshot
from app.services.record_explanations.lifecycle import (
    PortabilityDisposition,
    PortableOrigin,
    PortableSourceLink,
    SavedRequest,
    current_versions,
)
from app.services.record_explanations.record_source import record_snapshot
from app.services.record_explanations.regimen_source import regimen_snapshot
from app.services.record_explanations.sources import ExplanationUnavailable
from app.services.scan_gate import SERVABLE

MAX_ENVELOPE_BYTES = 512_000
MAX_ARCHIVE_EXPLANATIONS = 10_000
# Same plain-text boundary as ai.record_explanations._validate_output. Canonical source
# quotations remain literal, including source markup; none is interpreted by the viewer.
_UNSAFE = re.compile(
    r"[a-z][a-z0-9+.-]*://|mailto:|javascript:|www\.|<[^>]+>|\[[^]]*\]\([^)]*\)", re.I
)


class PortableExplanationEnvelopeV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    id: UUID
    family_id: UUID
    member_id: UUID
    disposition: PortabilityDisposition
    origin: PortableOrigin
    request: SavedRequest
    links: list[PortableSourceLink] = Field(min_length=1, max_length=6)
    result: ExplanationResult

    @model_validator(mode="after")
    def coherent(self) -> Self:
        refs = [self.request.request.source, *self.request.request.related_sources]
        if (
            [r.source for r in self.request.revisions] != refs
            or [link.source for link in self.links] != refs
            or [link.ordinal for link in self.links] != list(range(len(refs)))
            or [link.ordinal for link in self.origin.sources] != list(range(len(refs)))
            or len(self.origin.sources) != len(refs)
            or self.request.portable_origin is not None
        ):
            raise ValueError("invalid explanation dependencies")
        result = self.result
        revisions = {(r.source.kind, r.source.id): r.revision for r in self.request.revisions}
        ids = [b.id for s in result.sources for b in s.blocks]
        if (
            result.sources[0].source != refs[0]
            or self.request.request.comparison != (result.comparison is not None)
            or any(
                s.member_id != self.member_id
                or s.family_id != self.family_id
                or revisions.get((s.source.kind, s.source.id)) != s.revision
                for s in result.sources
            )
            or set(ids) != set(self.request.selected_block_ids)
            or len(ids) != len(self.request.selected_block_ids)
            or (
                self.request.request.block_ids is not None
                and set(ids) != set(self.request.request.block_ids)
            )
            or sum(len(b.text) for s in result.sources for b in s.blocks) > 24_000
            or any(not s.blocks for s in result.sources)
        ):
            raise ValueError("invalid explanation selection")
        for source in result.sources:
            if source.coverage.scope == "selected_passages" and source.canonical:
                raise ValueError("unselected canonical data")
            if ("id" in source.canonical and source.canonical["id"] != str(source.source.id)) or (
                "member_id" in source.canonical
                and source.canonical["member_id"] != str(self.member_id)
            ):
                raise ValueError("invalid canonical identity")
            for block in source.blocks:
                if not block.id.startswith(f"{source.source.kind.value}:{source.source.id}/"):
                    raise ValueError("invalid evidence identity")
        if result.mode == "basic" and (result.statements or result.provenance is not None):
            raise ValueError("invalid basic explanation")
        if result.mode == "explanation" and result.provenance is None:
            raise ValueError("missing generation provenance")
        if (
            self.disposition in {"historical_retained", "generation_verification_unavailable"}
            and not result.historical
        ):
            raise ValueError("historical copy must be labelled")
        if self.disposition == "source_current_basic" and result.mode != "basic":
            raise ValueError("invalid basic disposition")
        if self.disposition == "source_current_generation_identity_matched" and (
            result.mode != "explanation"
            or not self.request.generation_identity
            or result.provenance is None
            or result.provenance.generation_identity != self.request.generation_identity
        ):
            raise ValueError("invalid generation disposition")
        for text in [s.text for s in result.statements] + [t.term for t in result.terms]:
            if not text.strip() or _UNSAFE.search(text):
                raise ValueError("explanation requires plain text")
        return self


def dump_envelope(envelope: PortableExplanationEnvelopeV1) -> dict[str, Any]:
    value = envelope.model_dump(mode="json")
    if envelope.result.provenance:
        value["result"]["provenance"]["generation_identity"] = (
            envelope.result.provenance.generation_identity
        )
    return value


def parse_envelopes(rows: Any) -> list[PortableExplanationEnvelopeV1]:
    if not isinstance(rows, list) or len(rows) > MAX_ARCHIVE_EXPLANATIONS:
        raise ValueError("invalid portable explanations")
    out = []
    for row in rows:
        if len(json.dumps(row).encode()) > MAX_ENVELOPE_BYTES:
            raise ValueError("portable explanation exceeds limit")
        out.append(PortableExplanationEnvelopeV1.model_validate(row))
    if len({row.id for row in out}) != len(out):
        raise ValueError("duplicate portable explanation")
    return out


async def collect_explanations(
    session: AsyncSession,
    family_id: UUID,
    cipher: FamilyCipher,
    records: list[MedicalRecord],
    documents: list[Document],
    panels: list[LabPanel],
    results: list[LabResult],
    supplements: list[Supplement],
    spans: list[SupplementSpan],
    *,
    member_ids: set[UUID],
    generation_identity: str | None,
) -> list[dict[str, Any]]:
    # The trusted export caller already authorized the family/slice. Do not require the
    # original requester or UI flags. Metadata policy precedes request/payload decryption.
    by_ref = {
        (kind, r.id): r
        for kind, rows in (
            ("record", records),
            ("document", documents),
            ("lab_panel", panels),
            ("supplement", supplements),
        )
        for r in rows
    }
    output = []
    rows = (
        await session.scalars(
            select(RecordExplanation)
            .where(
                RecordExplanation.family_id == family_id,
                RecordExplanation.member_id.in_(member_ids),
                RecordExplanation.state.in_(["ready", "basic", "historical"]),
            )
            .order_by(RecordExplanation.created_at, RecordExplanation.id)
        )
    ).all()
    for row in rows:
        links = (
            await session.scalars(
                select(RecordExplanationSource)
                .where(RecordExplanationSource.explanation_id == row.id)
                .order_by(RecordExplanationSource.ordinal)
            )
        ).all()
        source_rows = [by_ref.get((link.kind, link.source_id)) for link in links]
        if (
            not links
            or any(link.family_id != family_id for link in links)
            or any(
                r is None
                or r.family_id != family_id
                or r.member_id != row.member_id
                or r.exclude_from_processing
                for r in source_rows
            )
        ):
            continue
        await session.refresh(row, ["request_ciphertext", "payload_ciphertext"])
        if row.payload_ciphertext is None:
            continue
        saved = SavedRequest.model_validate_json(
            cipher.decrypt_str(
                row.request_ciphertext, context=row.aad_context("request_ciphertext")
            )
        )
        try:
            result = ExplanationResult.model_validate_json(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
        except ValidationError:
            continue  # A malformed derived copy must not prevent exporting its originals.
        portable_links = [
            PortableSourceLink(
                source=SourceRef(kind=link.kind, id=link.source_id), ordinal=link.ordinal
            )
            for link in links
        ]
        if [link.source for link in portable_links] != [r.source for r in saved.revisions]:
            continue
        if row.state != "historical":
            if any(getattr(row, key) != value for key, value in asdict(current_versions()).items()):
                continue
            snapshots = []
            try:
                for source in source_rows:
                    if isinstance(source, MedicalRecord):
                        snapshot = record_snapshot(source, cipher)
                    elif isinstance(source, Document):
                        await session.refresh(
                            source, ["text_ciphertext", "extraction_metadata_ciphertext"]
                        )
                        snapshot = document_snapshot(source, cipher)
                    elif isinstance(source, LabPanel):
                        snapshot = lab_snapshot(
                            source,
                            sorted(
                                [
                                    r
                                    for r in results
                                    if r.panel_id == source.id and r.member_id == source.member_id
                                ],
                                key=lambda r: r.id,
                            ),
                            cipher,
                        )
                    else:
                        supplement = cast(Supplement, source)  # Metadata eligibility above.
                        snapshot = regimen_snapshot(
                            supplement,
                            sorted(
                                [
                                    s
                                    for s in spans
                                    if s.supplement_id == supplement.id
                                    and s.member_id == supplement.member_id
                                ],
                                key=lambda s: (s.started_on, s.created_at, s.id),
                            ),
                            cipher,
                        )
                    snapshots.append(snapshot)
            except ExplanationUnavailable:
                continue
            if [s.revision for s in snapshots] != [r.revision for r in saved.revisions]:
                continue
            if result.mode == "basic":
                disposition = "source_current_basic"
            else:
                actual = result.provenance.generation_identity if result.provenance else None
                if generation_identity is not None and (
                    not actual
                    or actual != saved.generation_identity
                    or actual != generation_identity
                ):
                    continue
                disposition = (
                    "source_current_generation_identity_matched"
                    if generation_identity
                    else "generation_verification_unavailable"
                )
                if generation_identity is None:
                    result = result.model_copy(update={"historical": True})
        else:
            disposition = "historical_retained"
        origin = saved.portable_origin or PortableOrigin(
            family_id=family_id,
            artifact_id=row.id,
            member_id=row.member_id,
            sources=portable_links,
            disposition=disposition,
        )
        envelope = PortableExplanationEnvelopeV1(
            id=row.id,
            family_id=family_id,
            member_id=row.member_id,
            disposition=disposition,
            origin=origin,
            request=saved.model_copy(update={"portable_origin": None}),
            links=portable_links,
            result=result,
        )
        output.append(dump_envelope(envelope))
    return output


def remap_envelope(
    envelope: PortableExplanationEnvelopeV1,
    family_id: UUID,
    maps: dict[str, dict[str, UUID]],
) -> PortableExplanationEnvelopeV1:
    """Remap declared identifiers only; UUID-looking clinical strings are untouched."""
    value = dump_envelope(envelope)

    def mapped(kind: str, old: str | None) -> str | None:
        if old is None:
            return None
        try:
            return str(maps[kind][old])
        except (KeyError, TypeError):
            raise ValueError("portable explanation source is missing") from None

    def ref(source: dict[str, Any]) -> None:
        source["id"] = mapped(source["kind"], source["id"])

    def field(kind: str, name: str, item: Any) -> Any:
        target = {"id": kind, "member_id": "member"}.get(name)
        if name == "collection_id" and kind == "document":
            target = "collection"
        if name == "document_id" and kind == "lab_panel":
            target = "document"
        if target:
            return mapped(target, item)
        if name == "results" and kind == "lab_panel":
            items = item if isinstance(item, list) else [item]
            for child in items:
                child["id"] = mapped("lab_result", child["id"])
            return items if isinstance(item, list) else items[0]
        return item

    evidence_map = {}
    for source in value["result"]["sources"]:
        kind = source["source"]["kind"]
        old_prefix = f"{kind}:{source['source']['id']}"
        ref(source["source"])
        new_prefix = f"{kind}:{source['source']['id']}"
        source["family_id"] = str(family_id)
        source["member_id"] = mapped("member", source["member_id"])
        for name, item in source["canonical"].items():
            source["canonical"][name] = field(kind, name, item)
        for block in source["blocks"]:
            old = block["id"]
            block["id"] = new_prefix + old[len(old_prefix) :]
            evidence_map[old] = block["id"]
            ref(block["source"])
            # Only structural fields emitted by structured_snapshot contain identifiers.
            # Reparse these fields as JSON; text/body/notes and document passages stay exact.
            path = (block.get("field_path") or "").split("/")
            name = path[1] if len(path) > 1 else ""
            if name in {"id", "member_id", "collection_id", "document_id", "results"}:
                prefix = f"{name}: "
                if not block["text"].startswith(prefix):
                    raise ValueError("invalid structured evidence")
                raw = block["text"][len(prefix) :]
                item = (
                    raw
                    if name in {"id", "member_id", "collection_id", "document_id"} and raw != "null"
                    else json.loads(raw)
                )
                new = field(kind, name, item)
                block["text"] = prefix + (
                    new
                    if isinstance(new, str)
                    else json.dumps(new, ensure_ascii=False, sort_keys=True)
                )
    request = value["request"]
    ref(request["request"]["source"])
    for source in request["request"]["related_sources"]:
        ref(source)
    for revision in request["revisions"]:
        ref(revision["source"])
    for link in value["links"]:
        ref(link["source"])
    request["selected_block_ids"] = [evidence_map[id] for id in request["selected_block_ids"]]
    if request["request"]["block_ids"] is not None:
        request["request"]["block_ids"] = [
            evidence_map[id] for id in request["request"]["block_ids"]
        ]
    for item in [*value["result"]["statements"], *value["result"]["terms"]]:
        item["evidence_ids"] = [evidence_map[id] for id in item["evidence_ids"]]
    if value["result"].get("comparison") is not None:
        for item in value["result"]["comparison"]["items"]:
            for side in ("left_evidence_ids", "right_evidence_ids"):
                item[side] = [evidence_map[id] for id in item[side]]
    value.update(
        id=str(uuid4()),
        family_id=str(family_id),
        member_id=mapped("member", value["member_id"]),
        disposition="historical_retained",
    )
    value["result"]["historical"] = True
    return PortableExplanationEnvelopeV1.model_validate(value)


def skip_unexported_document_sources(
    rows: list[PortableExplanationEnvelopeV1], documents: list[dict[str, Any]]
) -> tuple[list[PortableExplanationEnvelopeV1], int]:
    """Drop the envelopes over a document the archive deliberately carries no bytes for (its
    row has no ``file_path`` and a non-servable ``scan_status`` — pending or removed at export).
    The importer skips such a document, so its explanation can't land;
    the archive itself keeps it as copy of record. Anything else that lost its file — a
    ``file_path`` the zip lacks, or no path with a servable status — stays for
    :func:`validate_import_dependencies` to refuse. Returns ``(kept, skipped)``."""
    left_behind = {
        str(d.get("id"))
        for d in documents
        if d.get("file_path") is None
        and d.get("scan_status") is not None
        and d.get("scan_status") not in {s.value for s in SERVABLE}
    }
    kept = [
        envelope
        for envelope in rows
        if not any(
            link.source.kind.value == "document" and str(link.source.id) in left_behind
            for link in envelope.links
        )
    ]
    return kept, len(rows) - len(kept)


def validate_import_dependencies(
    rows: list[PortableExplanationEnvelopeV1],
    datasets: dict[str, list[dict[str, Any]]],
    family_id: UUID,
) -> None:
    """Reject malformed/incomplete artifacts before the importer writes any rows."""
    if not rows:
        return  # Older archives have no explanation envelope to validate.
    maps = {kind: {str(r["id"]): UUID(r["id"]) for r in data} for kind, data in datasets.items()}
    for envelope in rows:
        if envelope.family_id != family_id:
            raise ValueError("invalid portable explanation family")
        for link in envelope.links:
            found = next(
                (r for r in datasets[link.source.kind.value] if r["id"] == str(link.source.id)),
                None,
            )
            if (
                found is None
                or found["member_id"] != str(envelope.member_id)
                or found.get(
                    "excluded_from_processing"
                    if link.source.kind.value == "record"
                    else "exclude_from_processing",
                    False,
                )
            ):
                raise ValueError("portable explanation source is unavailable")
        remap_envelope(envelope, family_id, maps)


async def import_explanations(
    session: AsyncSession,
    rows: list[PortableExplanationEnvelopeV1],
    family_id: UUID,
    maps: dict[str, dict[str, UUID]],
    cipher: FamilyCipher,
) -> int:
    from app.security.boundary import validate_family_cipher

    validate_family_cipher(session, family_id, cipher)
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    for envelope in rows:
        imported = remap_envelope(envelope, family_id, maps)
        row = RecordExplanation(
            id=imported.id,
            family_id=family_id,
            member_id=imported.member_id,
            state="historical",
            selection_key=uuid4().hex + uuid4().hex,
            **asdict(current_versions()),
        )
        saved = imported.request.model_copy(update={"portable_origin": imported.origin})
        row.request_ciphertext = cipher.encrypt_str(
            saved.model_dump_json(), context=row.aad_context("request_ciphertext")
        )
        row.payload_ciphertext = cipher.encrypt_str(
            json.dumps(dump_envelope(imported)["result"]),
            context=row.aad_context("payload_ciphertext"),
        )
        session.add(row)
        await session.flush()
        session.add_all(
            [
                RecordExplanationSource(
                    explanation_id=row.id,
                    family_id=family_id,
                    kind=link.source.kind.value,
                    source_id=link.source.id,
                    ordinal=link.ordinal,
                )
                for link in imported.links
            ]
        )
        await session.flush()
    return len(rows)
