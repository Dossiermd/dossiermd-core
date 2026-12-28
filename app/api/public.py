"""The public actions behind document, report and intake links.

No login — the unguessable link token is the primary credential. A link may
*also* carry an optional password (on by default at creation), a required second
factor checked here with per-token attempt rate-limiting. Links are inert once
expired or revoked; access is audited and responses are never cached.

The content actions serve a link; the ``meta`` actions let the SPA viewer page
show a gate (is a password needed? what's the file?) before pulling anything.

Every action takes an already-resolved link. The routes are the ``/capabilities/*`` handle
adapters (``app/api/capabilities.py``).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any, Protocol

from fastapi import HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.document import DocumentShareLink
from app.models.family import Family
from app.models.intake import IntakeLink
from app.models.report import ProfileShareLink
from app.schemas import (
    IntakePublicSubmitResult,
    IntakeShareMeta,
    IntakeSubmissionCreate,
)
from app.security.locks import acquire_family_crypto_lock
from app.services import intake_catalog
from app.services.cost_admission import family_kdf_engine, run_kdf
from app.services.idempotency import public_intake_receipt_exists, reserve_public_intake
from app.services.intake import (
    INTAKE_LINK_PRINCIPAL,
    IntakeAdmissionRefusal,
    link_exhausted,
    submit_intake_link,
)
from app.services.members import get_member
from app.services.ratelimit import FailureLimit, network_rate_limit, rate_limit
from app.services.security_alerts import record_share_used
from app.services.share_link import (
    check_share_password,
    link_unavailable,
)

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


def share_used_notice(redis: Any, link: ProfileShareLink | DocumentShareLink) -> BackgroundTask:
    """The creator's bell, after the bytes have left: a public read never waits on it. Reads
    here carry no identity, so a creator opening their own link rings it like anyone else."""
    return BackgroundTask(record_share_used, redis, link.id, link.created_by_user_id)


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
