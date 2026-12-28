"""Temporary, unauthenticated links to a document, a scan collection or a report.

A share link is a *capability*: whoever holds the unguessable token can fetch the one copy it
points at, until it expires or is revoked. The copy was sealed on the sharer's device (ADR-0061),
so the server serves ciphertext and can never read it. A link is bounded by a 256-bit token, a
short default lifetime, revocation, an optional password and an audit trail.
"""

from __future__ import annotations

import datetime
import hashlib
import secrets
import tempfile
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from typing import cast

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.document import Document, DocumentCollection, DocumentShareLink, ScanStatus
from app.models.intake import IntakeLink
from app.models.report import ProfileShareLink
from app.security.locks import FamilyAccessChanged, FamilyBusy, acquire_family_crypto_lock
from app.security.passwords import hash_password as _hash_secret
from app.security.passwords import hash_password_async
from app.security.passwords import verify_password as _verify_secret
from app.security.principal import Principal
from app.services.cost_admission import family_kdf_engine, work_busy
from app.services.feature_flags import (
    PolicyAction,
    PolicyActor,
    evaluate_target_policy,
    require_target_policy,
)
from app.services.file_safety import FILE_SECURITY_HEADERS
from app.services.integration_authority import subject_live
from app.services.private_egress import (
    EgressPurpose,
    SourceRef,
    lock_source_egress_families,
    require_public_sources,
    sources_eligible,
)
from app.services.scan_gate import (
    collection_servable,
    effective_scan_status,
    require_collection_servable,
    require_servable,
    servable_or_404,
)
from app.services.zip_build import AsyncZipWriter, ZipBuildSlot, build_entrance

LINK_PRINCIPAL = Principal.worker("share-link")
MAX_DAYS = 365
#: The public answer for an unknown, expired or revoked link — and for a link whose file isn't
#: servable right now, so a link holder never learns a scan state.
LINK_UNAVAILABLE = "This link has expired or is unavailable."


def link_unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_404_NOT_FOUND,
        LINK_UNAVAILABLE,
        headers={**FILE_SECURITY_HEADERS, "Pragma": "no-cache"},
    )


@asynccontextmanager
async def uniform_link_refusal() -> AsyncIterator[None]:
    """Public capability holders only ever see the uniform link-unavailable answer.

    A family-set change racing the egress freeze answers a signed-in member "access changed,
    retry" (409). A public link holder must not learn that anything changed, so
    every PUBLIC entry point (``app/api/public.py``, the ``/capabilities`` adapters) maps exactly
    that refusal to ``link_unavailable()``, and the freeze's lock timeout (``FamilyBusy``) to the
    work lease's 503 + Retry-After. The resolvers and services themselves keep raising them:
    authenticated callers never enter this context and keep their 409.
    """
    try:
        yield
    except FamilyAccessChanged:
        raise link_unavailable() from None
    except FamilyBusy:
        # The lock timeout is a capacity answer, not a state one: the lease's 503 + Retry-After.
        raise work_busy() from None


async def current_capability[Capability: (DocumentShareLink, ProfileShareLink, IntakeLink)](
    session: AsyncSession, link: Capability, *, feature: str | None, dataset: str
) -> Capability | None:
    """Re-read stored authority under its family lock, including direct service calls."""
    model = type(link)
    with session.no_autoflush:
        family_id = await session.scalar(select(model.family_id).where(model.id == link.id))
        if family_id is None:
            return None
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        current = await session.scalar(
            select(model)
            .where(model.id == link.id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        if current is None or current.family_id != family_id or current.revoked_at is not None:
            return None
        expires = current.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=datetime.UTC)
        if expires <= _now():
            return None
        decision = await evaluate_target_policy(
            session,
            PolicyActor(current.created_by_user_id),
            family_id,
            feature,
            PolicyAction("use", dataset),
        )
        return current if decision.allowed else None


async def require_capability_release[Capability: (DocumentShareLink, ProfileShareLink, IntakeLink)](
    session: AsyncSession, link: Capability
) -> None:
    """Recheck a just-minted capability after commit, before returning/mailing its URL.

    Retire an unreleased link durably if policy changed; ordinary public denials
    only read metadata and never call this mint-only cleanup path.
    """
    from app.services.intake import current_intake_link
    from app.services.report_share import current_report_link

    if isinstance(link, ProfileShareLink):
        allowed = await current_report_link(session, link) is not None
    elif isinstance(link, IntakeLink):
        allowed = await current_intake_link(session, link) is not None
    else:
        try:
            await require_link_servable(session, link)
            allowed = True
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            allowed = False
    if allowed:
        return
    current = await session.get(type(link), link.id, populate_existing=True)
    if current is not None:
        current.revoked_at = _now()
        await session.commit()
    raise HTTPException(404, "feature not available")


def hash_token(raw: str) -> str:
    """Store only a one-way hash of a capability token, so a DB leak yields no
    working links. The raw token (shown to the creator once) is never persisted."""
    return hashlib.sha256(raw.encode()).hexdigest()


# Unambiguous alphabet for human-typed passwords (no 0/O/1/I/L).
_PW_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _normalize_password(raw: str) -> str:
    """Compare passwords case-insensitively and ignoring separators/spaces, so the
    recipient can type "ABC-DEF-GHI", "abcdefghi", etc."""
    return "".join(ch for ch in raw.upper() if ch.isalnum())


def generate_share_password() -> str:
    """A short, human-friendly password for a share link: 9 chars in 3 dashed groups
    from an unambiguous alphabet (~44 bits). Shown to the creator once; only its hash
    is stored."""
    raw = "".join(secrets.choice(_PW_ALPHABET) for _ in range(9))
    return f"{raw[0:3]}-{raw[3:6]}-{raw[6:9]}"


def hash_password(raw: str) -> str:
    """Salted Argon2id hash of a (normalised) share-link password. The token is high-entropy
    (SHA-256 is fine), but this human-typed password is low-entropy (~44 bits), so it gets a
    slow, salted KDF to resist offline cracking if the DB leaks. (Changing the scheme
    invalidates passwords on links minted under the old SHA-256 format — fine pre-production.)"""
    return _hash_secret(_normalize_password(raw))


async def hash_share_password_async(
    raw: str, *, family_id: uuid.UUID | None, family_engine: AsyncEngine | None
) -> str:
    """The ONE admitted share/report/intake/schedule password hash — normalized once,
    then the shared bounded KDF lane (two per process, one per known family, 503 when busy).
    ``hash_password`` stays the pure synchronous primitive for tests and explicit utilities."""
    return await hash_password_async(
        _normalize_password(raw),
        family_id=family_id if family_engine is not None else None,
        family_engine=family_engine if family_id is not None else None,
    )


def refuse_locked_preparation(session: AsyncSession) -> None:
    """KDF work never runs under a family/target domain lock: prepare first, then lock."""
    if (
        session.info.get("family_crypto_locks")
        or session.info.get("family_crypto_read_locks")
        or session.info.get("crypto_target_locked")
    ):
        raise RuntimeError("prepare share password material before taking domain locks")


async def prepare_share_password(session: AsyncSession, family_id: uuid.UUID) -> tuple[str, str]:
    """Generate a share password and its admitted hash BEFORE the caller's locks. The caller
    then re-checks authority under fresh locks and passes ``password_hash`` to the mint."""
    refuse_locked_preparation(session)
    password = generate_share_password()
    password_hash = await hash_share_password_async(
        password, family_id=family_id, family_engine=family_kdf_engine(session)
    )
    return password, password_hash


async def preflight_then_prepare[T](
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    protect: bool,
    authorize: Callable[[], Awaitable[T]],
    prove: Callable[[], Awaitable[None]],
) -> tuple[T, str | None, str | None]:
    """Admission order for a mint: run EVERY mint check (so any target, source, privacy
    or erasure denial precedes the caller's proof and password work), release that preflight
    transaction, take the sharing proof, then for a protected link prepare the admitted hash,
    all with no domain lock held, then run every check AGAIN under fresh locks. Returns
    ``(authorized, password, password_hash)``; a passwordless mint does zero KDF work."""
    await authorize()
    await session.rollback()
    await prove()
    password, password_hash = None, None
    if protect:
        await session.rollback()  # the proof's read holds no connection across the KDF
        password, password_hash = await prepare_share_password(session, family_id)
    return await authorize(), password, password_hash


async def prepared_hash(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    password: str | None,
    password_hash: str | None,
) -> str | None:
    """A mint core's password material: a prepared hash, or a raw password hashed from an
    UNLOCKED transaction only — a locked caller passing raw material is a programming
    error. Never both."""
    # Truthiness, as the pre-D1 mint cores tested it: an empty password is no password, and
    # the route-policy source walk prunes a literal passwordless caller (break-glass) exactly
    # as it did before, so its reviewed cost stays bounded-db.
    if password and password_hash is not None:
        raise ValueError("pass either a raw password or a prepared hash, never both")
    if password:
        refuse_locked_preparation(session)
    return (
        await hash_share_password_async(
            password, family_id=family_id, family_engine=family_kdf_engine(session)
        )
        if password
        else password_hash
    )


def check_share_password(password_hash: str | None, presented: str | None) -> bool:
    """Verify a presented password against the stored Argon2id hash (constant-time internally).
    A link with no password (``password_hash is None``) needs none, so returns True."""
    if not password_hash:
        return True
    if not presented:
        return False
    return _verify_secret(_normalize_password(presented), password_hash)


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


# In-memory cap for a collection zip before it spills to disk — keeps peak memory
# at ~one decrypted slice instead of the whole study.
_ZIP_SPOOL_MAX_BYTES = 8 * 1024 * 1024


async def collection_slices(
    session: AsyncSession, collection_id: uuid.UUID, *, family_id: uuid.UUID
) -> list[tuple[uuid.UUID, str | None, ScanStatus]]:
    """A collection's slices as ``(id, filename, scan_status)`` in zip order — metadata only,
    so the gate can judge the whole collection before any blob is fetched. A slice whose
    original was never imported projects as blocked (left out) unless it is pending."""
    rows = await session.execute(
        select(Document.id, Document.filename, Document.scan_status, Document.file_available)
        .where(Document.collection_id == collection_id, Document.family_id == family_id)
        .order_by(Document.filename.asc(), Document.created_at.asc())
    )
    return [
        (doc_id, filename, cast(ScanStatus, effective_scan_status(scan, available)))
        for doc_id, filename, scan, available in rows.all()
    ]


async def zip_documents(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    docs: Sequence[tuple[uuid.UUID, str | None]],
    *,
    build_slot: ZipBuildSlot | None = None,
) -> tempfile.SpooledTemporaryFile[bytes]:
    """Copy approved slices one at a time; discard the entire ZIP on a late pending slice.

    The build holds one ZIP build slot: the caller's, else one reserved here.
    Decryption stays on the loop; the ZIP sink gets bounded bytes on the slot's worker.
    """
    from app.services.file_safety import safe_file_name
    from app.services.file_snapshot import (
        UnavailableFileSnapshot,
        capture_servable_file,
        decrypt_file_snapshot,
    )

    async with build_entrance(session, family_id, build_slot) as slot:
        writer = AsyncZipWriter(
            slot,
            spool=tempfile.SpooledTemporaryFile(max_size=_ZIP_SPOOL_MAX_BYTES),
            allow_zip64=False,
        )
        try:
            for doc_id, _ in docs:
                await session.flush()
                try:
                    snapshot = await capture_servable_file(
                        session, family_id=family_id, file_id=doc_id, kind="document"
                    )
                except UnavailableFileSnapshot as exc:
                    if exc.status_code == 410:
                        continue
                    raise
                served = await decrypt_file_snapshot(session, snapshot, principal)
                await writer.write_flat(safe_file_name(doc_id, served.safety), served.data)
            spool = await writer.finish()
            await slot.confirm()
            return cast("tempfile.SpooledTemporaryFile[bytes]", spool)
        except BaseException:
            await writer.abort()
            raise


def iter_spooled(
    fh: tempfile.SpooledTemporaryFile[bytes], chunk_size: int = 64 * 1024
) -> Iterator[bytes]:
    """Chunked reader over a spooled temp file, for StreamingResponse (which runs a
    sync iterator in a threadpool). Close the file via the response's background task."""
    fh.seek(0)
    while True:
        chunk = fh.read(chunk_size)
        if not chunk:
            return
        yield chunk


async def create_link(
    session: AsyncSession,
    *,
    document: Document | None = None,
    collection: DocumentCollection | None = None,
    expires_in_days: int,
    created_by_user_id: uuid.UUID,
    principal: Principal,
) -> tuple[DocumentShareLink, str]:
    """Mint a share link for exactly one of a document or a collection. Returns
    ``(link, raw_token)`` — the raw token is shown to the creator once and never
    stored (only its hash is). It serves nothing until its sealed copy is uploaded."""
    if (document is None) == (collection is None):
        raise ValueError("exactly one of document/collection must be given")
    family_id = document.family_id if document else collection.family_id  # type: ignore[union-attr]
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await require_target_policy(
        session,
        PolicyActor(created_by_user_id),
        family_id,
        "documents",
        PolicyAction("mint", "document"),
    )
    target_id = document.id if document else collection.id  # type: ignore[union-attr]
    target = (
        await session.get(Document, target_id, populate_existing=True)
        if document
        else await session.get(DocumentCollection, target_id, populate_existing=True)
    )
    if target is None or target.family_id != family_id:
        raise link_unavailable()
    if target.member_id is not None and not await subject_live(
        session, family_id=family_id, member_id=target.member_id
    ):
        raise link_unavailable()
    await require_public_sources(
        session,
        family_id=family_id,
        sources=(
            SourceRef(
                "documents" if document else "document_collections", target_id, target.member_id
            ),
        ),
        member_ids=frozenset({target.member_id}) if target.member_id is not None else frozenset(),
    )
    if isinstance(target, Document):
        require_servable(target.scan_status, file_available=target.file_available)
    else:
        require_collection_servable(
            scan for _, _, scan in await collection_slices(session, target_id, family_id=family_id)
        )
    days = max(1, min(expires_in_days, MAX_DAYS))
    raw_token = secrets.token_urlsafe(32)
    link = DocumentShareLink(
        family_id=family_id,
        document_id=document.id if document else None,
        collection_id=collection.id if collection else None,
        token=hash_token(raw_token),  # store the hash; raw is returned once
        expires_at=_now() + datetime.timedelta(days=days),
        created_by_user_id=created_by_user_id,
    )
    session.add(link)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.share_link_create,
        family_id=family_id,
        resource=str(target_id),
        reason=f"share link, {days}d",
    )
    return link, raw_token


async def _unexpired_link_row(
    session: AsyncSession, *conditions: ColumnElement[bool]
) -> DocumentShareLink | None:
    link = (
        await session.execute(
            select(DocumentShareLink).where(*conditions).execution_options(autoflush=False)
        )
    ).scalar_one_or_none()
    if link is None or link.revoked_at is not None:
        return None
    if link.activated_at is None:
        return None  # a link reserved for upload is no link yet (ADR-0061)
    # SQLite (tests) drops tzinfo; normalise to UTC before comparing.
    expires = link.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=datetime.UTC)
    if expires <= _now():
        return None
    return link


async def resolve_active(session: AsyncSession, token: str) -> DocumentShareLink | None:
    """Return the link iff it exists, isn't revoked, and hasn't expired. The lookup
    hashes the presented token to match the stored hash."""
    link = await _unexpired_link_row(session, DocumentShareLink.token == hash_token(token))
    if link is None:
        return None
    await require_link_servable(session, link)
    return link


async def peek_active_by_reference(
    session: AsyncSession, *, link_id: uuid.UUID, token_hash: str
) -> DocumentShareLink | None:
    """Lock-free first look: the link row iff it is unexpired and unrevoked.

    It takes no egress fence and certifies nothing. It exists so a public build can learn the
    family to lease (``capability_work``) BEFORE the first egress lock; the handle route's
    ``resolve_active_by_reference`` then decides under the fence.
    """
    return await _unexpired_link_row(
        session, DocumentShareLink.id == link_id, DocumentShareLink.token == token_hash
    )


async def resolve_active_by_reference(
    session: AsyncSession, *, link_id: uuid.UUID, token_hash: str
) -> DocumentShareLink | None:
    """A capability handle's twin: the stored row must still carry the opened hash, and
    every live servability/policy check runs again on each use."""
    link = await _unexpired_link_row(
        session, DocumentShareLink.id == link_id, DocumentShareLink.token == token_hash
    )
    if link is None:
        return None
    await require_link_servable(session, link)
    return link


async def require_link_servable(session: AsyncSession, link: DocumentShareLink) -> None:
    """Answer a link to a file that isn't servable now exactly as an unknown link (404): a
    pending or blocked document, or a collection with a pending slice or nothing servable
    left. Covers a legacy ``not_scanned`` file a later rescan blocks. A vanished document or
    collection keeps its own "no longer exists" answer."""
    # Source locks precede capability locks: privacy triggers retire those capabilities.
    with session.no_autoflush:
        metadata = (
            await session.execute(
                select(
                    DocumentShareLink.family_id,
                    DocumentShareLink.document_id,
                    DocumentShareLink.collection_id,
                ).where(DocumentShareLink.id == link.id)
            )
        ).one_or_none()
    if metadata is None:
        raise link_unavailable()
    await lock_source_egress_families(session, family_id=metadata.family_id, sources=())
    model = Document if metadata.document_id is not None else DocumentCollection
    target_id = metadata.document_id or metadata.collection_id
    with session.no_autoflush:
        member_id = await session.scalar(
            select(model.member_id).where(
                model.id == target_id, model.family_id == metadata.family_id
            )
        )
    ref = SourceRef(model.__tablename__, target_id, member_id)
    if not await sources_eligible(
        session,
        family_id=metadata.family_id,
        sources=(ref,),
        member_ids=frozenset({member_id}) if member_id is not None else frozenset(),
        purpose=EgressPurpose.PUBLIC_SHARE,
        check_scan=False,
    ):
        raise link_unavailable()
    current = await current_capability(session, link, feature="documents", dataset="document")
    if current is None:
        raise link_unavailable()
    if (current.family_id, current.document_id, current.collection_id) != tuple(metadata):
        raise link_unavailable()
    if link.document_id is not None:
        document = await session.get(Document, link.document_id, populate_existing=True)
        if document is None or document.family_id != link.family_id:
            raise link_unavailable()
        if document.member_id is not None and not await subject_live(
            session, family_id=link.family_id, member_id=document.member_id
        ):
            raise link_unavailable()
        state = (
            await session.execute(
                select(Document.scan_status, Document.file_available).where(
                    Document.id == link.document_id
                )
            )
        ).one_or_none()
        if state is not None:
            servable_or_404(
                state.scan_status, link_unavailable(), file_available=state.file_available
            )
        return
    if link.collection_id is not None:
        collection = await session.get(
            DocumentCollection, link.collection_id, populate_existing=True
        )
        if collection is None or collection.family_id != link.family_id:
            raise link_unavailable()
        if collection.member_id is not None and not await subject_live(
            session, family_id=link.family_id, member_id=collection.member_id
        ):
            raise link_unavailable()
        slices = await collection_slices(session, link.collection_id, family_id=link.family_id)
        if not collection_servable(scan for _, _, scan in slices):
            raise link_unavailable()
