"""Encrypted storage and current-reader freshness; queue orchestration lives above this seam.

Callers own transactions. Creation consumes already-authorised full snapshots: acquire
family crypto lock BEFORE loading them. store_result is the final encryption primitive,
not a queue/auth fence: the worker must verify its claim, token and current authority
under the short transaction's guards first. No helper invokes an inference provider.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Select, and_, delete, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import CurrentUser
from app.models.document import Document
from app.models.family import FamilyMember, Membership, Role
from app.models.family_key import FamilyKey
from app.models.feature_flag import FeatureFlag
from app.models.instance_setting import InstanceSetting
from app.models.lab import LabPanel
from app.models.record import MedicalRecord
from app.models.record_explanation import RecordExplanation, RecordExplanationSource
from app.models.supplement import Supplement
from app.models.user import User
from app.schemas.record_explanations import (
    MAX_MANIFEST_BLOCKS,
    EvidenceBlock,
    ExplanationCreate,
    ExplanationOut,
    ExplanationReason,
    ExplanationResult,
    SavedQuestionsPage,
    SavedQuestionsUpdate,
    SourceRef,
    SourceSnapshot,
)
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy
from app.services.private_egress import lock_source_egress_families
from app.services.record_explanations import generation, metrics
from app.services.record_explanations.generation import GenerationContext
from app.services.record_explanations.references import load_reference_registry
from app.services.record_explanations.sources import (
    ExplanationUnavailable,
    authorize_source_ref,
    load_source,
    prepare_evidence,
)

# A create first waits up to 12 s for the capability probe. The server-wide 10 s lock wait on top
# would pass the phones' 20 s form deadline; a busy family answers its retryable 409 sooner.
CREATE_LOCK_WAIT_S = 5
# A read that misses the identity is a 503, so a busy AI service gets longer than an archive gives
# it, still inside the 12 s after which phones fall back to their saved copy.
READ_IDENTITY_TIMEOUT_S = 8


@dataclass(frozen=True)
class ArtifactVersions:
    schema_version: int = 1
    prompt_version: str = "record-explanation-v1"
    library_version: str = ""
    evidence_builder_version: str = "1"


def current_versions() -> ArtifactVersions:
    return ArtifactVersions(library_version=load_reference_registry().version)


class SourceRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: SourceRef
    revision: str = Field(min_length=1, max_length=256)


PortabilityDisposition = Literal[
    "source_current_generation_identity_matched",
    "source_current_basic",
    "historical_retained",
    "generation_verification_unavailable",
]


class PortableSourceLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: SourceRef
    ordinal: int = Field(ge=0, le=5)


class PortableOrigin(BaseModel):
    """Original attribution, never a grant or a claim of clinical verification."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    family_id: UUID
    artifact_id: UUID
    member_id: UUID
    sources: list[PortableSourceLink] = Field(min_length=1, max_length=6)
    disposition: PortabilityDisposition


class SavedRequest(BaseModel):
    """Private envelope: the accepted revisions survive restarts, never plaintext storage."""

    model_config = ConfigDict(extra="forbid")
    generation_identity: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    portable_origin: PortableOrigin | None = None
    request: ExplanationCreate
    selected_block_ids: list[str] = Field(min_length=1, max_length=MAX_MANIFEST_BLOCKS * 6)
    revisions: list[SourceRevision] = Field(min_length=1, max_length=6)


def _ref_key(ref: SourceRef) -> tuple[str, UUID]:
    return ref.kind.value, ref.id


def _selection(
    req: ExplanationCreate, sources: list[SourceSnapshot], blocks: list[EvidenceBlock]
) -> tuple[list[SourceSnapshot], list[EvidenceBlock]]:
    # Revalidate even model_copy/constructed input at this internal persistence boundary.
    req = ExplanationCreate.model_validate(req.model_dump())
    refs = [req.source, *sorted(req.related_sources, key=_ref_key)]
    by_ref = {_ref_key(source.source): source for source in sources}
    if len(by_ref) != len(sources) or set(by_ref) != {_ref_key(ref) for ref in refs}:
        raise ExplanationUnavailable("invalid_selection")
    ordered = [by_ref[_ref_key(ref)] for ref in refs]
    validated = prepare_evidence(ordered, req.block_ids)
    supplied = {block.id: block for block in blocks}
    if len(supplied) != len(blocks) or supplied != {block.id: block for block in validated}:
        raise ExplanationUnavailable("invalid_selection")
    if not any(block.source == req.source for block in validated):
        raise ExplanationUnavailable("invalid_selection")
    if req.comparison and any(not any(b.source == ref for b in validated) for ref in refs):
        raise ExplanationUnavailable("invalid_selection")
    # Stable display order follows primary-first snapshots, then their original block order.
    return ordered, [b for source in ordered for b in source.blocks if b.id in supplied]


def selection_key(
    req: ExplanationCreate,
    sources: list[SourceSnapshot],
    blocks: list[EvidenceBlock],
    *,
    versions: ArtifactVersions | None = None,
    generation_identity: str | None = None,
) -> str:
    ordered, selected = _selection(req, sources, blocks)
    identity: dict[str, Any] = dict(
        primary=req.source.model_dump(mode="json"),
        related=[s.source.model_dump(mode="json") for s in ordered[1:]],
        blocks=sorted(b.id for b in selected),
        mode=req.mode,
        generation_identity=generation_identity if req.mode != "basic" else None,
        versions=asdict(versions or current_versions()),
    )
    if req.comparison:
        identity["comparison"] = True
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


async def _refresh_key(session: AsyncSession, family_id: UUID) -> None:
    # expire_on_commit=False is the app default: a prior rotation must not leave a cached DEK.
    await session.scalar(
        select(FamilyKey)
        .where(FamilyKey.family_id == family_id)
        .execution_options(populate_existing=True)
    )


async def create_artifact(
    session: AsyncSession,
    family_id: UUID,
    req: ExplanationCreate,
    sources: list[SourceSnapshot],
    blocks: list[EvidenceBlock],
    principal: Principal,
    *,
    requested_by: UUID,
    generation_identity: str | None = None,
) -> RecordExplanation:
    """Persist a validated selection. Caller handles active dedup/cap and job atomically."""
    ordered, selected = _selection(req, sources, blocks)
    if any(source.family_id != family_id for source in ordered):
        raise ExplanationUnavailable("source_not_found")
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await _refresh_key(session, family_id)
    versions = current_versions()
    row = RecordExplanation(
        id=uuid4(),
        family_id=family_id,
        member_id=ordered[0].member_id,
        requested_by=requested_by,
        selection_key=selection_key(
            req, ordered, selected, versions=versions, generation_identity=generation_identity
        ),
        **asdict(versions),
    )
    envelope = SavedRequest(
        generation_identity=generation_identity,
        request=req.model_copy(update={"related_sources": [s.source for s in ordered[1:]]}),
        selected_block_ids=[b.id for b in selected],
        revisions=[SourceRevision(source=s.source, revision=s.revision) for s in ordered],
    )
    async with open_family_cipher(
        session, family_id, principal, reason="save explanation request"
    ) as cipher:
        row.request_ciphertext = cipher.encrypt_str(
            envelope.model_dump_json(), context=row.aad_context("request_ciphertext")
        )
    session.add(row)
    await session.flush()
    session.add_all(
        [
            RecordExplanationSource(
                explanation_id=row.id,
                family_id=family_id,
                kind=s.source.kind.value,
                source_id=s.source.id,
                ordinal=i,
            )
            for i, s in enumerate(ordered)
        ]
    )
    await session.flush()
    return row


async def guard_artifact_sources(session: AsyncSession, row: RecordExplanation) -> None:
    """Stored source links are a bounded metadata preflight, never a grant to decrypt."""
    links = list(
        await session.scalars(
            select(RecordExplanationSource).where(RecordExplanationSource.explanation_id == row.id)
        )
    )
    if not links or any(link.family_id != row.family_id for link in links):
        raise ExplanationUnavailable("source_not_found")
    try:
        refs = [SourceRef(kind=link.kind, id=link.source_id) for link in links]
    except ValueError:
        raise ExplanationUnavailable("source_not_found") from None
    await guard_sources(session, refs, family_id=row.family_id)


async def load_request(
    session: AsyncSession, row: RecordExplanation, principal: Principal
) -> SavedRequest:
    """Internal decrypt seam; callers authorise the requester/reader before using it."""
    await lock_source_egress_families(session, family_id=row.family_id, sources=(), shared=True)
    await _refresh_key(session, row.family_id)
    await guard_artifact_sources(session, row)
    await session.refresh(row, ["request_ciphertext"])
    async with open_family_cipher(
        session, row.family_id, principal, reason="read explanation request", for_write=False
    ) as cipher:
        return SavedRequest.model_validate_json(
            cipher.decrypt_str(
                row.request_ciphertext, context=row.aad_context("request_ciphertext")
            )
        )


async def reload_request_sources(
    session: AsyncSession,
    row: RecordExplanation,
    saved: SavedRequest,
    principal: Principal,
    *,
    user_id: UUID,
) -> tuple[list[SourceSnapshot], list[EvidenceBlock]]:
    """Bind a queued/read artifact to the POST-accepted full source revisions.

    Caller verifies current feature/account/role policy; source loaders verify current
    source ownership, member, domain flags and privacy. The worker adds its row guards around
    this helper for preparation and final save. Mismatches never silently select new text.
    """
    req = saved.request
    refs = [req.source, *req.related_sources]
    if [r.source for r in saved.revisions] != refs:
        raise ExplanationUnavailable(ExplanationReason.source_changed)
    sources = [
        await load_source(
            session,
            row.family_id,
            ref,
            principal,
            user_id=user_id,
            expected_member_id=row.member_id,
        )
        for ref in refs
    ]
    if any(s.revision != r.revision for s, r in zip(sources, saved.revisions, strict=True)):
        raise ExplanationUnavailable(ExplanationReason.source_changed)
    # Full implicit selections may exceed the public explicit-id count cap (256).
    blocks = prepare_evidence(sources, req.block_ids)
    if {b.id for b in blocks} != set(saved.selected_block_ids) or len(
        saved.selected_block_ids
    ) != len(blocks):
        raise ExplanationUnavailable(ExplanationReason.source_changed)
    ordered, selected = _selection(req, sources, blocks)
    return ordered, selected


async def store_result(
    session: AsyncSession, row: RecordExplanation, result: ExplanationResult, principal: Principal
) -> None:
    """Encrypt an already-validated result AFTER caller's current auth/source/claim fences.

    This deliberately does not acquire AiJob/source guards or commit; the worker owns their
    ordering and atomic final save. Historical import uses its own trusted path.
    """
    # model_copy deliberately bypasses Pydantic validators; persistence must not.
    result = ExplanationResult.model_validate(result_payload(result))
    await lock_source_egress_families(session, family_id=row.family_id, sources=())
    saved = await load_request(session, row, principal)
    revisions = {_ref_key(r.source): r.revision for r in saved.revisions}
    result_ids = [b.id for source in result.sources for b in source.blocks]
    if (
        result.historical
        or result.sources[0].source != saved.request.source
        or any(
            s.family_id != row.family_id
            or s.member_id != row.member_id
            or revisions.get(_ref_key(s.source)) != s.revision
            for s in result.sources
        )
        or set(result_ids) != set(saved.selected_block_ids)
        or len(result_ids) != len(saved.selected_block_ids)
        or (saved.request.mode == "basic" and result.mode != "basic")
        or saved.request.comparison != (result.comparison is not None)
    ):
        raise ExplanationUnavailable(ExplanationReason.invalid_model_output)
    async with open_family_cipher(
        session, row.family_id, principal, reason="save explanation result"
    ) as cipher:
        row.payload_ciphertext = cipher.encrypt_str(
            json.dumps(result_payload(result)), context=row.aad_context("payload_ciphertext")
        )
    row.state = "basic" if result.mode == "basic" else "ready"
    row.safe_reason = None
    await session.flush()


async def authorize_operation(
    session: AsyncSession,
    family_id: UUID,
    user_id: UUID,
    *,
    write: bool = False,
    guard: bool = False,
    member_id: UUID | None = None,
) -> User:
    """Fresh policy evaluation; NOWAIT guards linearize existing-row authorization.

    Optional absent flag/membership insertions retain shared evaluator semantics and the
    current-read backstop; this is not table-wide serializable predicate locking.
    """

    def query[T](stmt: Select[tuple[T]]) -> Select[tuple[T]]:
        stmt = stmt.execution_options(populate_existing=True)
        return stmt.with_for_update(read=True, nowait=True) if guard else stmt

    user = await session.scalar(query(select(User).where(User.id == user_id)))
    if member_id is not None:
        member = await session.scalar(
            query(select(FamilyMember).where(FamilyMember.id == member_id))
        )
        if member is None or member.family_id != family_id:
            raise ExplanationUnavailable("source_not_found")
    memberships = list(
        (
            await session.scalars(
                query(
                    select(Membership)
                    .where(Membership.user_id == user_id)
                    .order_by(Membership.family_id, Membership.id)
                )
            )
        ).all()
    )
    if user is None or not user.is_active or family_id not in {m.family_id for m in memberships}:
        raise ExplanationUnavailable("source_not_found")
    membership = next(m for m in memberships if m.family_id == family_id)
    if write and (user.is_demo or membership.role == Role.viewer):
        raise ExplanationUnavailable("source_not_found")
    # Existing relevant flags only; fresh reads also prevent identity-map policy reuse.
    await session.scalars(
        query(
            select(FeatureFlag)
            .where(
                FeatureFlag.key.in_(
                    [
                        "record_explanations",
                        "documents",
                        "labs",
                        "medications",
                        "supplements",
                        "immunizations",
                        "family_history",
                    ]
                )
            )
            .order_by(FeatureFlag.key, FeatureFlag.id)
        )
    )
    if not (
        await evaluate_target_policy(
            session,
            PolicyActor(user_id),
            family_id,
            "record_explanations",
            PolicyAction("write" if write else "read", "explanation"),
        )
    ).allowed:
        raise ExplanationUnavailable("source_not_found")
    return user


async def read_explanation(
    session: AsyncSession,
    family_id: UUID,
    explanation_id: UUID,
    current: CurrentUser,
    *,
    generation_context: GenerationContext | None = None,
) -> ExplanationOut:
    """Return text only under this reader's current policy and complete source freshness."""
    await authorize_operation(session, family_id, current.user.id)
    row = await session.scalar(
        select(RecordExplanation)
        .where(RecordExplanation.id == explanation_id, RecordExplanation.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ExplanationUnavailable("source_not_found")
    stale = ExplanationOut(id=row.id, state="stale", reason=ExplanationReason.source_changed)
    if row.state == "stale":
        return ExplanationOut(
            id=row.id, state="stale", reason=row.safe_reason or ExplanationReason.source_changed
        )
    if row.state == "historical":
        return await read_historical(session, row, current)
    if any(getattr(row, key) != value for key, value in asdict(current_versions()).items()):
        return stale
    try:
        saved = await load_request(session, row, current.principal)
        await reload_request_sources(
            session, row, saved, current.principal, user_id=current.user.id
        )
    except ExplanationUnavailable as exc:
        return ExplanationOut(
            id=row.id,
            state="stale",
            reason=ExplanationReason.excluded_from_processing
            if exc.code == "excluded_from_processing"
            else ExplanationReason.source_changed,
        )
    if row.state not in {"ready", "basic"}:
        return ExplanationOut(id=row.id, state=row.state, reason=row.safe_reason)
    await session.refresh(row, ["payload_ciphertext"])
    if row.payload_ciphertext is None:
        return stale
    async with open_family_cipher(
        session, family_id, current.principal, reason="read explanation result", for_write=False
    ) as cipher:
        try:
            result = ExplanationResult.model_validate_json(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
        except ValidationError:
            return ExplanationOut(
                id=row.id, state="stale", reason=ExplanationReason.invalid_model_output
            )
    if result.mode == "explanation":
        context = generation_context or GenerationContext()
        if not context.configuration_id:
            return ExplanationOut(id=row.id, state="failed", reason="provider_unavailable")
        actual = result.provenance.generation_identity if result.provenance else None
        if not actual or actual != saved.generation_identity or actual != context.configuration_id:
            return stale
    return ExplanationOut(id=row.id, state=row.state, result=result)


async def read_historical(
    session: AsyncSession,
    row: RecordExplanation,
    current: CurrentUser,
) -> ExplanationOut:
    """Read imported snapshots under current metadata policy, never as live evidence."""
    links = (
        await session.scalars(
            select(RecordExplanationSource)
            .where(RecordExplanationSource.explanation_id == row.id)
            .order_by(RecordExplanationSource.ordinal)
        )
    ).all()
    if not links or any(link.family_id != row.family_id for link in links):
        raise ExplanationUnavailable("source_not_found")
    for link in links:
        source = await authorize_source_ref(
            session,
            row.family_id,
            SourceRef(kind=link.kind, id=link.source_id),
            user_id=current.user.id,
        )
        if source.member_id != row.member_id:
            raise ExplanationUnavailable("source_not_found")
    saved = await load_request(session, row, current.principal)
    if [r.source for r in saved.revisions] != [
        SourceRef(kind=link.kind, id=link.source_id) for link in links
    ] or saved.portable_origin is None:
        raise ExplanationUnavailable("source_not_found")
    await session.refresh(row, ["payload_ciphertext"])
    if row.payload_ciphertext is None:
        raise ExplanationUnavailable("source_not_found")
    async with open_family_cipher(
        session,
        row.family_id,
        current.principal,
        reason="read historical explanation",
        for_write=False,
    ) as cipher:
        try:
            result = ExplanationResult.model_validate_json(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
        except ValidationError:
            return ExplanationOut(
                id=row.id, state="stale", reason=ExplanationReason.invalid_model_output
            )
    if not result.historical:
        raise ExplanationUnavailable("source_not_found")
    return ExplanationOut(id=row.id, state="historical", result=result)


def identity_unchecked(out: ExplanationOut, context: GenerationContext) -> bool:
    """For a row stored as ``ready``: withheld only because the generation-identity probe
    went unanswered while generation IS configured (sidecar down, black-holed, restarting;
    never merely a slow provider, which the identity call does not touch).

    That is "couldn't check", never absence. Reads must not answer it as discard, a 200
    "failed" artifact, no saved result or an empty page: phones delete their saved copy on
    those answers. With no generation configured (no AI
    service URL, or one outside the allowlist, so every probe fails closed before the network),
    an unknown identity is the deployment's steady state and keeps its existing projection.
    """
    return (
        out.state == "failed"
        and out.reason == ExplanationReason.provider_unavailable
        and context.configuration_id is None
        and generation.generation_configured()
    )


async def find_current_artifact(
    session: AsyncSession,
    family_id: UUID,
    key: str,
    current: CurrentUser,
    *,
    generation_context: GenerationContext | None = None,
) -> ExplanationOut | None:
    """Current cached/status lookup; terminal failures retain their durable attempt budget.

    Request orchestration separately prioritises active matches under the family lock;
    this lookup neither restarts failed work nor bypasses read-time source/policy checks.
    A job an outage exhausted before any inference was reserved consumed no budget, so it
    is not retained: otherwise the selection answers that outage's failure forever.
    """
    row_id = await session.scalar(
        select(RecordExplanation.id)
        .where(RecordExplanation.family_id == family_id, RecordExplanation.selection_key == key)
        .order_by(RecordExplanation.created_at.desc(), RecordExplanation.id.desc())
        .limit(1)
    )
    if row_id is None:
        return None
    out = await read_explanation(
        session, family_id, row_id, current, generation_context=generation_context
    )
    if out.state == "failed" and out.reason == ExplanationReason.provider_unavailable:
        row = await session.get(RecordExplanation, row_id)  # identity map: read just loaded it
        if row is not None and row.state == "failed" and row.inference_attempts == 0:
            return None
    return (
        None
        if out.state in {"stale", "historical"}
        or (
            out.reason == ExplanationReason.provider_unavailable
            and (generation_context is None or generation_context.configuration_id is None)
        )
        else out
    )


async def invalidate_source(session: AsyncSession, family_id: UUID, source: SourceRef) -> None:
    """Purge whole dependent artifacts atomically with caller's source mutation.

    No job mutation: orphan id-only jobs discover the missing artifact and terminate.
    This preserves the family→job→artifact worker lock order.
    """
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    ids = select(RecordExplanationSource.explanation_id).where(
        RecordExplanationSource.family_id == family_id,
        RecordExplanationSource.kind == source.kind.value,
        RecordExplanationSource.source_id == source.id,
    )
    affected = (
        (
            await session.execute(
                select(RecordExplanation.id).where(
                    RecordExplanation.family_id == family_id,
                    RecordExplanation.id.in_(ids),
                    RecordExplanation.state.in_(["queued", "working", "ready", "basic"]),
                )
            )
        )
        .scalars()
        .all()
    )
    for explanation_id in affected:
        await metrics.transition(session, explanation_id, metrics.Outcome.stale, "source_changed")
    await session.execute(
        delete(RecordExplanation).where(
            RecordExplanation.family_id == family_id, RecordExplanation.id.in_(ids)
        )
    )


async def provider_snapshot(session: AsyncSession, *, guard: bool = False) -> dict[str, str | None]:
    stmt = (
        select(InstanceSetting)
        .where(InstanceSetting.key == "ai_chat")
        .execution_options(populate_existing=True)
    )
    if guard:
        stmt = stmt.with_for_update(read=True, nowait=True)
    row = await session.scalar(stmt)
    value = row.value if row else {}
    return {key: value.get(key) for key in ("provider", "base_url", "model")}


async def resolve_operation_context(
    session: AsyncSession,
) -> tuple[dict[str, str | None], GenerationContext]:
    """Caller finishes any policy read first. No transaction/key spans source-free HTTP."""
    provider = await provider_snapshot(session)
    await session.commit()
    context = await generation.resolve_generation_context(provider)
    return provider, context


async def resolve_read_context(
    session: AsyncSession,
) -> tuple[dict[str, str | None], GenerationContext]:
    """The configuration identity alone, all a saved result is checked against: a slow
    provider never holds a read. Same caller rules as ``resolve_operation_context``."""
    provider = await provider_snapshot(session)
    await session.commit()
    identity = await generation.resolve_generation_identity(
        provider, timeout=READ_IDENTITY_TIMEOUT_S
    )
    return provider, GenerationContext(configuration_id=identity)


async def guard_sources(
    session: AsyncSession, refs: list[SourceRef], *, family_id: UUID | None = None
) -> None:
    models: dict[str, type[MedicalRecord] | type[Document] | type[LabPanel] | type[Supplement]] = {
        "record": MedicalRecord,
        "document": Document,
        "lab_panel": LabPanel,
        "supplement": Supplement,
    }
    from app.services.private_egress import (
        SourceRef as ProcessingSourceRef,
    )
    from app.services.private_egress import (
        lock_source_egress_families,
        processing_sources_eligible,
    )

    identities = []
    for ref in sorted(refs, key=_ref_key):
        model = models[ref.kind.value]
        row = (
            await session.execute(
                select(model.family_id, model.member_id).where(model.id == ref.id)
            )
        ).first()
        if row is None or (family_id is not None and row.family_id != family_id):
            raise ExplanationUnavailable("source_not_found")
        identities.append(
            (row.family_id, ProcessingSourceRef(model.__tablename__, ref.id, row.member_id))
        )
    if len({fid for fid, _ in identities}) > 1:
        raise ExplanationUnavailable("source_not_found")
    if identities:
        family_id = identities[0][0]
        sources = tuple(ref for _, ref in identities)
        await lock_source_egress_families(
            session, family_id=family_id, sources=sources, shared=True
        )
        if not await processing_sources_eligible(
            session,
            family_id=family_id,
            sources=sources,
            member_ids=frozenset(ref.member_id for ref in sources if ref.member_id is not None),
        ):
            raise ExplanationUnavailable(ExplanationReason.excluded_from_processing)


async def request_explanation(
    session: AsyncSession,
    family_id: UUID,
    req: ExplanationCreate,
    current: CurrentUser,
    redis: Any = None,
) -> ExplanationOut:
    """Accept a selection atomically; inference is exclusively durable worker work."""
    from app.services.ai_queue import enqueue_ai_job
    from app.services.ratelimit import ai_rate_limit

    user_id = current.user.id
    await authorize_operation(session, family_id, user_id, write=True)
    if req.mode == "basic":
        provider, context = None, GenerationContext()
    else:
        provider, context = await resolve_operation_context(session)
    bounded = provider is not None and session.get_bind().dialect.name == "postgresql"
    if bounded:
        await session.execute(text(f"SET LOCAL lock_timeout = '{CREATE_LOCK_WAIT_S}s'"))
    await lock_source_egress_families(session, family_id=family_id, sources=())
    if bounded:
        # Only the family lock answers a timeout with the retryable 409; row locks keep the default.
        await session.execute(text("SET LOCAL lock_timeout TO DEFAULT"))
    metadata = await authorize_source_ref(session, family_id, req.source, user_id=user_id)
    await authorize_operation(
        session, family_id, user_id, write=True, guard=True, member_id=metadata.member_id
    )
    if provider is not None and await provider_snapshot(session, guard=True) != provider:
        raise ExplanationUnavailable(ExplanationReason.provider_unavailable)
    refs = [req.source, *sorted(req.related_sources, key=_ref_key)]
    await guard_sources(session, refs, family_id=family_id)
    primary = await load_source(session, family_id, req.source, current.principal, user_id=user_id)
    sources = [primary]
    for ref in refs[1:]:
        sources.append(
            await load_source(
                session,
                family_id,
                ref,
                current.principal,
                user_id=user_id,
                expected_member_id=primary.member_id,
            )
        )
    blocks = prepare_evidence(sources, req.block_ids)
    sources, blocks = _selection(req, sources, blocks)
    identity = context.configuration_id if req.mode == "auto" else None
    key = selection_key(req, sources, blocks, generation_identity=identity)
    # Retire invalid active work under the family mutex; caller-only denial preserves the slot.
    active = list(
        (
            await session.scalars(
                select(RecordExplanation).where(
                    RecordExplanation.family_id == family_id,
                    RecordExplanation.state.in_(["queued", "working"]),
                )
            )
        ).all()
    )
    for row in active:
        if any(getattr(row, name) != value for name, value in asdict(current_versions()).items()):
            row.state, row.safe_reason = "stale", "source_changed"
            await metrics.transition(session, row.id, metrics.Outcome.stale, "source_changed")
            continue
        try:
            if row.requested_by is None:
                raise ExplanationUnavailable("source_not_found")
            await authorize_operation(
                session,
                family_id,
                row.requested_by,
                write=True,
                guard=True,
                member_id=row.member_id,
            )
            saved = await load_request(session, row, current.principal)
            for revision in saved.revisions:
                await authorize_source_ref(
                    session, family_id, revision.source, user_id=row.requested_by
                )
        except ExplanationUnavailable:
            row.state, row.safe_reason = "stale", "source_changed"
            await metrics.transition(session, row.id, metrics.Outcome.stale, "source_changed")
            continue
        # Caller visibility is not evidence that another requester's work is invalid.
        # Check metadata before decrypting sources; preserved jobs still count toward the cap.
        try:
            for revision in saved.revisions:
                await authorize_source_ref(session, family_id, revision.source, user_id=user_id)
        except ExplanationUnavailable:
            continue
        try:
            active_sources, active_blocks = await reload_request_sources(
                session, row, saved, current.principal, user_id=user_id
            )
        except ExplanationUnavailable:
            row.state, row.safe_reason = "stale", "source_changed"
            await metrics.transition(session, row.id, metrics.Outcome.stale, "source_changed")
            continue
        same = selection_key(saved.request, active_sources, active_blocks) == selection_key(
            req, sources, blocks
        )
        if same and (
            context.configuration_id is None
            or saved.generation_identity == context.configuration_id
        ):
            metrics.stage(session, metrics.Outcome.requested, req.source.kind)
            return ExplanationOut(id=row.id, state=row.state)
        if (
            saved.generation_identity
            and context.configuration_id
            and saved.generation_identity != context.configuration_id
        ):
            row.state, row.safe_reason = "stale", "source_changed"
            await metrics.transition(session, row.id, metrics.Outcome.stale, "source_changed")
    if not req.refresh:
        cached = await find_current_artifact(
            session, family_id, key, current, generation_context=context
        )
        if cached is not None:
            metrics.stage(session, metrics.Outcome.requested, req.source.kind)
            if cached.state in {"ready", "basic"} and cached.result is not None:
                metrics.stage(session, metrics.Outcome.cache_hit, req.source.kind)
            return cached
        if req.mode == "auto" and identity is not None:
            basic_key = selection_key(req, sources, blocks, generation_identity=None)
            fallback = await find_current_artifact(
                session, family_id, basic_key, current, generation_context=context
            )
            if fallback is not None and fallback.state == "basic":
                metrics.stage(session, metrics.Outcome.requested, req.source.kind)
                metrics.stage(session, metrics.Outcome.cache_hit, req.source.kind)
                return fallback
    if req.mode == "auto" and context.available and context.configuration_id:
        if sum(row.state in {"queued", "working"} for row in active) >= 2:
            raise HTTPException(429, "explanation concurrency limit reached")
        await ai_rate_limit(redis, user_id)
    row = await create_artifact(
        session,
        family_id,
        req,
        sources,
        blocks,
        current.principal,
        requested_by=user_id,
        generation_identity=identity if context.available else None,
    )
    if req.mode == "basic" or not context.available or context.configuration_id is None:
        result = generation.basic_result(sources, blocks, now=datetime.now(UTC))
        if req.comparison:
            from app.services.record_explanations.comparison import build_comparison

            result = result.model_copy(update={"comparison": build_comparison(result.sources)})
        await store_result(session, row, result, current.principal)
        metrics.stage(session, metrics.Outcome.requested, req.source.kind)
        metrics.stage(session, metrics.Outcome.basic, req.source.kind)
        return ExplanationOut(id=row.id, state="basic", result=result)
    await enqueue_ai_job(
        session, family_id=family_id, kind="explain_record", payload={"explanation_id": str(row.id)}
    )
    metrics.stage(session, metrics.Outcome.requested, req.source.kind)
    return ExplanationOut(id=row.id, state="queued")


def result_payload(result: ExplanationResult) -> dict[str, Any]:
    """Private storage serialization; public DTOs deliberately omit generation identity."""
    payload = result.model_dump(mode="json")
    if result.provenance is not None:
        payload["provenance"]["generation_identity"] = result.provenance.generation_identity
    return payload


async def save_questions(
    session: AsyncSession,
    family_id: UUID,
    explanation_id: UUID,
    indices: list[int],
    current: CurrentUser,
) -> ExplanationOut:
    """Change only encrypted selection, under current policy/provider/source row guards."""
    SavedQuestionsUpdate(indices=indices)
    await authorize_operation(session, family_id, current.user.id, write=True)
    row = await session.scalar(
        select(RecordExplanation).where(
            RecordExplanation.id == explanation_id, RecordExplanation.family_id == family_id
        )
    )
    if row is None:
        raise ExplanationUnavailable("source_not_found")
    provider, context = None, GenerationContext()
    if row.state == "ready":
        provider, context = await resolve_read_context(session)
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await guard_artifact_sources(session, row)
    row = await session.scalar(
        select(RecordExplanation)
        .where(RecordExplanation.id == explanation_id, RecordExplanation.family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ExplanationUnavailable("source_not_found")
    await authorize_operation(
        session, family_id, current.user.id, write=True, guard=True, member_id=row.member_id
    )
    if provider is not None and await provider_snapshot(session, guard=True) != provider:
        raise ExplanationUnavailable(ExplanationReason.provider_unavailable)
    saved = await load_request(session, row, current.principal)
    await guard_sources(session, [r.source for r in saved.revisions], family_id=family_id)
    out = await read_explanation(
        session, family_id, explanation_id, current, generation_context=context
    )
    if row.state == "ready" and identity_unchecked(out, context):
        raise HTTPException(503, ExplanationReason.provider_unavailable.value)
    if out.result is None or out.state not in {"ready", "historical"}:
        raise ExplanationUnavailable("invalid_selection")
    payload = result_payload(out.result)
    payload["saved_question_indices"] = indices
    try:
        result = ExplanationResult.model_validate(payload)
    except ValidationError:
        raise ExplanationUnavailable("invalid_selection") from None
    # Do not use store_result: a historical import must keep its historical state,
    # request/provenance, immutable statement list and original selected snapshots.
    async with open_family_cipher(
        session, family_id, current.principal, reason="save explanation question selection"
    ) as cipher:
        row.payload_ciphertext = cipher.encrypt_str(
            json.dumps(result_payload(result)), context=row.aad_context("payload_ciphertext")
        )
    await session.flush()
    return ExplanationOut(id=row.id, state=row.state, result=result)


def _question_cursor(row: RecordExplanation, family_id: UUID, member_id: UUID | None) -> str:
    value = [
        str(family_id),
        str(member_id) if member_id else None,
        row.created_at.isoformat(),
        str(row.id),
    ]
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


async def list_saved_questions(
    session: AsyncSession,
    family_id: UUID,
    current: CurrentUser,
    *,
    member_id: UUID | None = None,
    cursor: str | None = None,
) -> SavedQuestionsPage:
    """Scan at most fifty encrypted candidates; advance even when all are filtered out."""
    await authorize_operation(session, family_id, current.user.id)
    stmt = select(RecordExplanation).where(
        RecordExplanation.family_id == family_id,
        RecordExplanation.state.in_(["ready", "historical"]),
    )
    if member_id is not None:
        stmt = stmt.where(RecordExplanation.member_id == member_id)
    if cursor:
        try:
            scope, person, timestamp, id = json.loads(
                base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
            )
            if scope != str(family_id) or person != (str(member_id) if member_id else None):
                raise ValueError("cursor scope mismatch")
            if not isinstance(timestamp, str) or not isinstance(id, str):
                raise ValueError("invalid cursor types")
            created, row_id = datetime.fromisoformat(timestamp), UUID(id)
        except (ValueError, TypeError, UnicodeError):
            raise ExplanationUnavailable("invalid_selection") from None
        stmt = stmt.where(
            or_(
                RecordExplanation.created_at < created,
                and_(RecordExplanation.created_at == created, RecordExplanation.id < row_id),
            )
        )
    rows = list(
        (
            await session.scalars(
                stmt.order_by(
                    RecordExplanation.created_at.desc(), RecordExplanation.id.desc()
                ).limit(50)
            )
        ).all()
    )
    context = GenerationContext()
    if any(row.state == "ready" for row in rows):
        provider, context = await resolve_read_context(session)
        if await provider_snapshot(session) != provider:
            context = GenerationContext()
    items = []
    for row in rows:
        try:
            out = await read_explanation(
                session, family_id, row.id, current, generation_context=context
            )
        except ExplanationUnavailable:
            continue
        if row.state == "ready" and identity_unchecked(out, context):
            # Its questions can't be read right now: an incomplete page would read as none.
            raise HTTPException(503, ExplanationReason.provider_unavailable.value)
        if out.result is not None and out.result.saved_question_indices:
            items.append(out)
    return SavedQuestionsPage(
        items=items,
        next_cursor=(_question_cursor(rows[-1], family_id, member_id) if len(rows) == 50 else None),
    )
