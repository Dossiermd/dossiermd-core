"""Unauthenticated public endpoints: temporary document + report share links.

No login — the unguessable token in the path is the primary credential. A link may
*also* carry an optional password (on by default at creation), a required second
factor checked here with per-token attempt rate-limiting. Links are inert once
expired or revoked; access is audited and responses are never cached.

The token endpoints serve content; the ``/meta`` endpoints let the SPA viewer page
show a gate (is a password needed? what's the file?) before pulling anything.

Every domain action below takes an already-resolved link and is shared by the
``/capabilities/*`` handle adapters (``app/api/capabilities.py``). The former token-URL
adapters here are retired: each answers the fixed 410 ``legacy_link_retired``
(``app/api/legacy_capabilities.py``) and reads nothing.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from typing import Any, Protocol

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask, BackgroundTasks

from app.api.legacy_capabilities import RETIRED_RESPONSES, legacy_link_retired, retired_path
from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.document import Document, DocumentCollection, DocumentShareLink
from app.models.family import Family
from app.models.intake import IntakeLink
from app.models.report import ProfileShareLink
from app.schemas import (
    IntakePublicSubmitResult,
    IntakeShareMeta,
    IntakeSubmissionCreate,
    ReportShareMeta,
    ShareLinkMeta,
)
from app.security.locks import acquire_family_crypto_lock
from app.services import intake_catalog
from app.services.blob_codec import BlobTooLargeError
from app.services.cost_admission import capability_work, family_kdf_engine, run_kdf, work_busy
from app.services.idempotency import public_intake_receipt_exists, reserve_public_intake
from app.services.image_sanitize import ImageNotCleanable, clean_image_for_egress
from app.services.intake import (
    INTAKE_LINK_PRINCIPAL,
    IntakeAdmissionRefusal,
    link_exhausted,
    submit_intake_link,
)
from app.services.members import get_member
from app.services.ratelimit import FailureLimit, network_rate_limit, rate_limit
from app.services.report_share import build_report
from app.services.security_alerts import record_share_used
from app.services.share_link import (
    LINK_PRINCIPAL,
    check_share_password,
    clean_collection_images,
    iter_spooled,
    link_unavailable,
    public_plaintext_bounds,
    read_collection_through_link,
    read_through_link,
    require_link_servable,
    uniform_link_refusal,
)

router = APIRouter(prefix="/shared", tags=["public"])

# Hard byte cap on the unauthenticated intake body, enforced by streaming the raw body
# (before JSON parsing / model validation) so a huge upload can't exhaust the shared
# process's memory. The validated IntakeAnswers model bounds the logical size on top.
# Deliberately stricter than the 512 KiB public body cap (main._PUBLIC_BODY_MAX_BYTES)
# that buffers this route first; /capabilities/intake/submit uses the same 256 KiB.
_INTAKE_MAX_BYTES = 256 * 1024

_NO_STORE = {"cache-control": "no-store", "pragma": "no-cache"}


class _PasswordLink(Protocol):
    id: Any
    family_id: Any
    password_hash: str | None


async def _share_password_gate(
    session: AsyncSession,
    redis: Any,
    *,
    link_id: object,
    family_id: Any,
    password_hash: str | None,
    presented: str | None,
) -> None:
    """Gate a protected link. No-op for links without a password. Raises 401
    ``password_required`` (none presented) or ``password_incorrect`` (wrong), and
    limits wrong guesses per KNOWN link (its id, never the raw token). The limit fails
    CLOSED: a password is a guessable secret, so while its counter cannot be read or
    written the link answers 503 instead of allowing unlimited guesses. The caller
    holds no SQL domain lock: Argon2id runs under the process/known-family KDF bounds."""
    if not password_hash:
        return
    if not presented:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "password_required")
    guesses = FailureLimit(
        redis,
        f"sharepw:{link_id}",
        limit=12,
        window_seconds=60,
        fail_closed=True,
        unavailable=_share_password_unavailable,
    )
    await guesses.check()
    engine = family_kdf_engine(session)
    verified = await run_kdf(
        partial(check_share_password, password_hash, presented),
        family_id=family_id if engine is not None else None,
        family_engine=engine,
    )
    if not verified:
        await guesses.record_failure()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "password_incorrect")


def _share_password_unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "password_check_unavailable",
        headers={"Retry-After": "5"},
    )


async def _gate_released[L: _PasswordLink](
    session: AsyncSession,
    redis: Any,
    link: L,
    presented: str | None,
    reload: Callable[[], Awaitable[L | None]],
) -> L:
    """Release the resolver's family lock before a password KDF, then resolve the live
    link again. An earlier resolution never certifies a later read."""
    password_hash = link.password_hash
    if password_hash is None:
        return link
    link_id, family_id = link.id, link.family_id
    await session.rollback()
    await _share_password_gate(
        session,
        redis,
        link_id=link_id,
        family_id=family_id,
        password_hash=password_hash,
        presented=presented,
    )
    current = await reload()
    if current is None or current.id != link_id or current.password_hash != password_hash:
        raise link_unavailable()
    return current


def content_too_large() -> HTTPException:
    return HTTPException(
        413,
        {
            "code": "content_too_large",
            "message": "This file is too large to open from a shared link.",
        },
        headers=_NO_STORE,
    )


async def _read_body_capped(request: Request, max_bytes: int) -> bytes:
    """Stream the raw request body, aborting (413) once it exceeds ``max_bytes`` — so an
    oversized unauthenticated body is rejected without buffering more than the cap."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(413, "submission too large")
        chunks.append(chunk)
    return b"".join(chunks)


# --- physician profile report ------------------------------------------------


async def report_meta_action(
    redis: Any, link: ProfileShareLink, *, sealed: dict[str, Any] | None = None
) -> Response:
    """Whether a report link needs a password (+ expiry), with no PHI. A device-sealed link
    adds its "as of", password parameters and whether the fragment key is needed."""
    await rate_limit(redis, f"reportmeta:{link.id}", limit=60, window_seconds=60)
    meta = ReportShareMeta(
        requires_password=link.password_hash is not None or link.auth_verifier is not None,
        expires_at=link.expires_at,
        **(sealed or {}),
    )
    return JSONResponse(content=jsonable_encoder(meta), headers=_NO_STORE)


async def _resolved[L](reload: Callable[[], Awaitable[L | None]]) -> L:
    """The authoritative resolve under the work lease; unknown is the uniform 404."""
    link = await reload()
    if link is None:
        raise link_unavailable()
    return link


def _share_used(redis: Any, link: ProfileShareLink | DocumentShareLink) -> BackgroundTask:
    """The creator's bell, after the bytes have left: a public read never waits on it. Reads
    here carry no identity, so a creator opening their own link rings it like anyone else."""
    return BackgroundTask(record_share_used, redis, link.id, link.created_by_user_id)


async def report_content_action(
    session: AsyncSession,
    redis: Any,
    link: ProfileShareLink,
    *,
    password: str | None,
    reload: Callable[[], Awaitable[ProfileShareLink | None]],
) -> Response:
    """Decrypt and assemble the report under the public work bounds; audited.

    ``link`` is the caller's LOCK-FREE first look (``peek_active_report_by_reference``): it
    only names the
    family to lease. The work lease is admitted before the first egress lock, so a second
    concurrent build of one family is refused at once (503, Retry-After 1) instead of queueing
    on the first build's exclusive fence. The authoritative resolve is ``reload``,
    under the lease.
    """
    async with capability_work(session, family_id=link.family_id), uniform_link_refusal():
        link = await _resolved(reload)
        # Bound reload/scan churn on a known link (fail-open) before the decrypt+assemble cost,
        # independent of the password-guess limiter (which no-ops on password-less links).
        await rate_limit(redis, f"reportview:{link.id}", limit=60, window_seconds=60)
        link = await _gate_released(session, redis, link, password, reload)
        try:
            report = await build_report(session, link)
        except LookupError as exc:
            raise link_unavailable() from exc
        except HTTPException as exc:
            # A family whose keys are held on its members' devices can't be read with no member
            # present (428 ``vault_locked``). An anonymous holder gets the uniform answer, as a
            # document link does (``read_through_link``), never the custody state.
            if exc.status_code == status.HTTP_428_PRECONDITION_REQUIRED:
                raise link_unavailable() from None
            raise
        used = _share_used(redis, link)
        await session.commit()
    # Decrypted PHI — never cache (matches the document endpoints).
    return JSONResponse(content=jsonable_encoder(report), headers=_NO_STORE, background=used)


_REPORT_LINK_UNAVAILABLE: dict[int | str, dict[str, Any]] = {
    404: {
        "description": (
            "This link has expired or is unavailable: revoked, private, erased, missing or "
            "withdrawn links are indistinguishable (no-store)."
        )
    }
}


@router.get(
    "/report/{token}/meta",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
@router.get(
    "/report/{token}/meta/",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
async def shared_report_meta() -> JSONResponse:
    """The retired path-token report link; use POST /capabilities/report/meta."""
    return legacy_link_retired()


@router.get(
    "/report/{token}",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
@router.get(
    "/report/{token}/",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
async def view_shared_report() -> JSONResponse:
    """The retired path-token report link; use POST /capabilities/report/content."""
    return legacy_link_retired()


# --- health-history intake (UNAUTHENTICATED inbound WRITE) --------------------
#
# The token binds family_id + member_id SERVER-SIDE — the filler never supplies (or can
# tamper with) which person/family they write to (no IDOR). The catalog is Tier-0
# reference content; nothing here ever reads back or returns existing chart/PHI. A
# submission lands PENDING for owner review — it is NOT applied here. All responses are
# no-store, and no PHI appears in any error.


async def intake_meta_action(session: AsyncSession, redis: Any, link: IntakeLink) -> Response:
    """Non-PHI gate metadata: the family name + the person's FIRST name (withheld while a
    password is required) + whether a password is needed."""
    await rate_limit(redis, f"intakemeta:{link.id}", limit=60, window_seconds=60)
    family = await session.get(Family, link.family_id)
    member = await get_member(
        session,
        link.family_id,
        link.member_id,
        detail="This link has expired or is unavailable.",
        # Nobody here holds a device-keyed family's key: its sealed name reads "this person".
        named=False,
    )
    if family is None:
        raise link_unavailable()
    requires_password = link.password_hash is not None
    # For a PASSWORD-PROTECTED link, withhold the family + person name until the password is
    # presented — the identity of who a health-history is being collected for is itself PHI, so
    # the password must gate the metadata too, matching the document-meta stance above.
    first_name = (member.display_name or "").strip().split(" ")[0] or "this person"
    meta = IntakeShareMeta(
        family_name="" if requires_password else family.name,
        person_name="this person" if requires_password else first_name,
        requires_password=requires_password,
        expires_at=link.expires_at,
    )
    return JSONResponse(content=jsonable_encoder(meta), headers=_NO_STORE)


async def intake_catalog_action(
    session: AsyncSession,
    redis: Any,
    link: IntakeLink,
    *,
    password: str | None,
    reload: Callable[[], Awaitable[IntakeLink | None]],
) -> Response:
    """The Tier-0 question set; reads no chart data. Password-gated and audited."""
    link = await _gate_released(session, redis, link, password, reload)
    # Bound audit/DB churn from reloads/scanning even on a password-less link.
    await rate_limit(redis, f"intakeopen:{link.id}", limit=30, window_seconds=60)
    await record_audit(
        session,
        actor_type=INTAKE_LINK_PRINCIPAL.actor_type,
        actor_id=INTAKE_LINK_PRINCIPAL.actor_id,
        action=AuditAction.intake_link_access,
        family_id=link.family_id,
        resource=str(link.member_id),
        reason=str(link.id),
    )
    await session.commit()
    payload = jsonable_encoder(intake_catalog.catalog_payload())
    return JSONResponse(content=payload, headers=_NO_STORE)


async def intake_submit_action(
    session: AsyncSession,
    redis: Any,
    request: Request,
    link: IntakeLink,
    *,
    password: str | None,
    reload: Callable[[bool], Awaitable[IntakeLink | None]],
    read_body: Callable[[], Awaitable[bytes]],
) -> Response:
    """Create a PENDING submission for the person the link is bound to. Repeatable while
    the link lives (it is not single-use); every live check runs again inside the final
    family-lock transaction."""
    family_id, link_id, password_hash = link.family_id, link.id, link.password_hash
    # An exhausted link is admitted this far only for a keyed retry. Without a receipt
    # for that key it is the unknown-token 404 before ANY password, KDF or rate-limit work
    # (no existence oracle); with one, every check below still runs before the replay ack.
    if link_exhausted(link) and not await public_intake_receipt_exists(session, request, link_id):
        raise link_unavailable()
    # current_capability validated under its family lock. Release before the KDF/body
    # preparation, then resolve current authority again before reserving anything.
    await session.rollback()
    await _share_password_gate(
        session,
        redis,
        link_id=link_id,
        family_id=family_id,
        password_hash=password_hash,
        presented=password,
    )
    # Rate-limit real submissions per link and per source IP (bound abuse of the write path).
    await rate_limit(redis, f"intakesubmit:tok:{link_id}", limit=10, window_seconds=60)
    await network_rate_limit(redis, request, "intakesubmit", limit=20, window_seconds=60)

    raw = await read_body()
    try:
        body = json.loads(raw or b"{}")
        parsed = IntakeSubmissionCreate.model_validate(body)
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        # No PHI, no field detail — a malformed body is just "invalid".
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid submission") from exc

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    current = await reload(True)
    if current is None or current.id != link_id or current.family_id != family_id:
        raise link_unavailable()
    if current.password_hash != password_hash:
        password_hash = current.password_hash
        await session.rollback()
        await _share_password_gate(
            session,
            redis,
            link_id=link_id,
            family_id=family_id,
            password_hash=password_hash,
            presented=password,
        )
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        current = await reload(True)
        if (
            current is None
            or current.id != link_id
            or current.family_id != family_id
            or current.password_hash != password_hash
        ):
            raise link_unavailable()
    link = current
    reservation = await reserve_public_intake(session, request, link.id)
    if reservation is False:
        await session.commit()
        return JSONResponse(content={"ok": True}, headers=_NO_STORE)
    # A keyed retry may reach here on an exhausted link to find its receipt (above); with
    # no receipt the exhausted link is the ordinary unavailable 404 (the new receipt rolls
    # back with the request).
    if link_exhausted(link):
        raise link_unavailable()

    answers = parsed.answers.model_dump(mode="json")
    # One admission transaction — the fresh link row FOR UPDATE, current authority,
    # use limit, family-wide pending cap, then charge + store + audit. family_id + member_id
    # come ONLY from the server-resolved link, never from the caller. A failure after the
    # charge raises and the request's rollback undoes the use, the row and the receipt.
    try:
        await submit_intake_link(
            session,
            link_id=link_id,
            family_id=family_id,
            expected_password_hash=password_hash,
            answers=answers,
            principal=INTAKE_LINK_PRINCIPAL,
        )
    except IntakeAdmissionRefusal as exc:
        raise HTTPException(exc.status_code, exc.detail.model_dump(), headers=_NO_STORE) from None
    await session.commit()
    return JSONResponse(content=jsonable_encoder(IntakePublicSubmitResult()), headers=_NO_STORE)


@router.get(
    "/intake/{token}/meta",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
@router.get(
    "/intake/{token}/meta/",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
async def shared_intake_meta() -> JSONResponse:
    """The retired path-token intake link; use POST /capabilities/intake/meta."""
    return legacy_link_retired()


@router.get(
    "/intake/{token}",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
@router.get(
    "/intake/{token}/",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
async def shared_intake_form() -> JSONResponse:
    """The retired path-token intake link; use POST /capabilities/intake/catalog."""
    return legacy_link_retired()


@router.post(
    "/intake/{token}",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
@router.post(
    "/intake/{token}/",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
async def submit_shared_intake() -> JSONResponse:
    """The retired path-token intake link; use POST /capabilities/intake/submit.
    The body is never read."""
    return legacy_link_retired()


# --- document / collection ---------------------------------------------------


async def document_meta_action(
    session: AsyncSession,
    redis: Any,
    link: DocumentShareLink,
    *,
    password: str | None,
    reload: Callable[[], Awaitable[DocumentShareLink | None]],
) -> Response:
    """What the link points at + whether it needs a password. For a PASSWORD-PROTECTED
    link the filename/content-type are withheld until the password is presented (medical
    filenames can embed names/diagnoses, so the password must gate the metadata too)."""
    # Before the rate limit and the password: a non-servable file reads as an unknown link.
    async with uniform_link_refusal():
        await require_link_servable(session, link)
    await rate_limit(redis, f"docmeta:{link.id}", limit=60, window_seconds=60)
    kind = "collection" if link.collection_id is not None else "document"
    requires_password = link.password_hash is not None
    expires_at = link.expires_at
    filename: str | None = None
    display_name: str | None = None
    content_type: str | None = None
    if not requires_password or password is not None:
        async with uniform_link_refusal():
            link = await _gate_released(session, redis, link, password, reload)
        if link.document_id is not None:
            doc = await session.get(Document, link.document_id)
            if doc is not None:
                filename, content_type = doc.filename, doc.content_type
                display_name = doc.display_name
        elif link.collection_id is not None:
            coll = await session.get(DocumentCollection, link.collection_id)
            if coll is not None:
                filename = coll.name
        # The password unlocked the name: audit that disclosure. An unprotected link's probe
        # stays a read (its file fetch is audited), so anonymous probes write nothing.
        if requires_password:
            await record_audit(
                session,
                actor_type=LINK_PRINCIPAL.actor_type,
                actor_id=LINK_PRINCIPAL.actor_id,
                action=AuditAction.share_link_access,
                family_id=link.family_id,
                resource=str(link.document_id or link.collection_id),
                reason=str(link.id),
            )
            await session.commit()
    meta = ShareLinkMeta(
        kind=kind,
        filename=filename,
        display_name=display_name,
        content_type=content_type,
        requires_password=requires_password,
        expires_at=expires_at,
    )
    return JSONResponse(content=jsonable_encoder(meta), headers=_NO_STORE)


async def document_content_action(
    session: AsyncSession,
    redis: Any,
    link: DocumentShareLink,
    *,
    password: str | None,
    download: bool,
    reload: Callable[[], Awaitable[DocumentShareLink | None]],
) -> Response:
    """The shared document's bytes, or a collection ZIP. Safe inline type-safelist, the
    sandbox CSP and no-store come from ``file_response_headers``; readers recheck
    servability before decrypting. Plaintext is bounded per member and in total."""
    from app.services.file_safety import ZIP_SAFETY, file_response_headers

    # ``link`` is the caller's lock-free first look (``peek_active_by_reference``); see
    # report_content_action.
    bounds = public_plaintext_bounds()
    async with capability_work(session, family_id=link.family_id), uniform_link_refusal():
        link = await _resolved(reload)
        # Before the rate limit and the password: a non-servable file reads as an unknown link.
        await require_link_servable(session, link)
        # Bound reload/scan churn on a known link (fail-open) before the decrypt cost,
        # independent of the password-guess limiter (which no-ops on password-less links).
        await rate_limit(redis, f"docview:{link.id}", limit=60, window_seconds=60)
        link = await _gate_released(session, redis, link, password, reload)
        used = _share_used(redis, link)
        family_id = link.family_id
        try:
            if link.collection_id is not None:
                collection_id = link.collection_id
                name, spool = await read_collection_through_link(session, link, bounds=bounds)
                try:
                    await session.commit()
                except BaseException:
                    spool.close()
                    raise
                # Photos leave without their location/device metadata. After the
                # commit, so the sandbox never decodes under a crypto or egress lock.
                with _metadata_refusal():
                    spool = await clean_collection_images(session, family_id, spool)
                # Spooled temp file (built one slice at a time) → stream it out, close after.
                return StreamingResponse(
                    iter_spooled(spool),
                    media_type="application/zip",
                    headers=file_response_headers(collection_id, ZIP_SAFETY, download=True),
                    background=BackgroundTasks([BackgroundTask(spool.close), used]),
                )
            served = await read_through_link(session, link, bounds=bounds)
        except LookupError as exc:
            raise link_unavailable() from exc
        except BlobTooLargeError:
            await session.rollback()
            raise content_too_large() from None
        await session.commit()
        with _metadata_refusal():
            served = replace(
                served, data=await clean_image_for_egress(served.data, family_id=family_id)
            )
    return Response(
        content=served.data,
        media_type=served.safety.content_type,
        headers=file_response_headers(served.metadata.file_id, served.safety, download=download),
        background=used,
    )


@contextmanager
def _metadata_refusal() -> Iterator[None]:
    """An image whose metadata could not be removed is never served. A busy sandbox is
    the work lease's retryable 503; anything else is the uniform unknown-link 404, exactly like
    a file the scan gate will not release, so a link holder learns nothing about the file."""
    try:
        yield
    except ImageNotCleanable as exc:
        raise (work_busy() if exc.busy else link_unavailable()) from None


@router.get(
    "/{token}/meta",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
@router.get(
    "/{token}/meta/",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
async def shared_document_meta() -> JSONResponse:
    """The retired path-token share link; use POST /capabilities/document/meta."""
    return legacy_link_retired()


@router.get(
    "/{token}",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
@router.get(
    "/{token}/",
    status_code=410,
    response_model=None,
    openapi_extra=retired_path("token"),
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
async def view_shared_document() -> JSONResponse:
    """The retired path-token share link; use POST /capabilities/document/content."""
    return legacy_link_retired()
