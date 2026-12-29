"""Bound, hash-only recent proof, mandatory bulk-egress fences and the sharing check."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import anyio
from fastapi import HTTPException, Request
from pydantic import ConfigDict, TypeAdapter
from pydantic.dataclasses import dataclass
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.responses import JSONResponse, Response
from starlette.types import Message, Receive, Scope, Send

from app.config import get_settings
from app.deps import CurrentUser, session_refused
from app.models.device import UserDevice
from app.models.export_job import ExportJob
from app.models.family import Membership
from app.models.passkey import WebauthnCredential
from app.models.user import User
from app.schemas.recent_auth import (
    ReauthFailedDetail,
    RecentAuthPurpose,
    RecentAuthRequiredDetail,
    StepUpOut,
)
from app.services.ratelimit import auth_store_transaction, security_store_unavailable

_TTL = 300
_RECEIPT = "recent-auth:v1:receipt:"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_SHARING_REQUIRED = "Confirm it's you before sharing your records."


@dataclass(frozen=True, config=ConfigDict(extra="forbid", strict=True))
class AuthBinding:
    user_id: UUID
    credential_epoch: int
    credential_fingerprint: str
    session_ref: str
    device_id: UUID | None


@dataclass(frozen=True, config=ConfigDict(extra="forbid", strict=True))
class RecentAuthGrant:
    binding: AuthBinding
    family_id: UUID
    purpose: Literal["bulk_egress", "sharing"]
    expires_at: datetime
    audit_id: UUID


_GRANT = TypeAdapter(RecentAuthGrant)


def _now() -> datetime:
    return datetime.now(UTC)


def recent_auth_required(purpose: RecentAuthPurpose = "bulk_egress") -> HTTPException:
    detail = (
        RecentAuthRequiredDetail(purpose=purpose, message=_SHARING_REQUIRED)
        if purpose == "sharing"
        else RecentAuthRequiredDetail()
    )
    return HTTPException(428, detail.model_dump(), headers={"Cache-Control": "no-store"})


def reauth_failed() -> HTTPException:
    return HTTPException(
        400, ReauthFailedDetail().model_dump(), headers={"Cache-Control": "no-store"}
    )


def canonical_token(token: str) -> bool:
    return (
        bool(_TOKEN.fullmatch(token))
        and base64.urlsafe_b64encode(base64.urlsafe_b64decode(token + "=")).decode().rstrip("=")
        == token
    )


def token_key(namespace: str, token: str) -> str:
    return namespace + hashlib.sha256(token.encode()).hexdigest()


def binding_for(
    current: CurrentUser, request: Request, *, credential_fingerprint: str
) -> AuthBinding:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise recent_auth_required()
    return AuthBinding(
        current.user_id,
        current.token_version,
        credential_fingerprint,
        "access:" + hashlib.sha256(token.encode()).hexdigest(),
        current.device_id,
    )


def ceremony_binding_for(current: CurrentUser, *, credential_fingerprint: str) -> AuthBinding:
    """For a passkey prompt that is still open. It names the session, not the access token: the app
    may renew its token while the person answers. ``lock_egress_binding`` never accepts it."""
    if current.session_id is None:
        raise recent_auth_required()
    return AuthBinding(
        current.user_id,
        current.token_version,
        credential_fingerprint,
        f"session:{current.session_id}",
        current.device_id,
    )


def credential_fingerprint_for(user: User, credentials: Sequence[WebauthnCredential]) -> str:
    try:
        recovery = json.loads(user.totp_recovery) if user.totp_recovery is not None else []
        if not isinstance(recovery, list) or any(not isinstance(v, str) or not v for v in recovery):
            raise ValueError
        if user.totp_enabled and not user.totp_secret:
            raise ValueError
        opaque_rec = getattr(user, "opaque_record", None)
        state = [
            str(user.id),
            user.token_version,
            user.password_hash,
            getattr(user, "opaque_cred_version", 1),
            hashlib.sha256(bytes(opaque_rec or b"")).hexdigest(),
            user.totp_enabled,
            user.totp_secret,
            sorted(recovery),
            sorted(
                (str(c.id), c.credential_id, base64.urlsafe_b64encode(c.public_key).decode())
                for c in credentials
            ),
        ]
        payload = json.dumps(state, separators=(",", ":"), ensure_ascii=True).encode()
    except (ValueError, TypeError):
        raise HTTPException(409, "Your sign-in settings changed. Please try again.") from None
    return hmac.new(
        get_settings().jwt_secret.get_secret_value().encode(),
        b"dossiermd:recent-auth:credentials:v1\0" + payload,
        hashlib.sha256,
    ).hexdigest()


async def credential_fingerprint(session: AsyncSession, user: User) -> str:
    credentials = list(
        await session.scalars(
            select(WebauthnCredential)
            .where(WebauthnCredential.user_id == user.id)
            .execution_options(populate_existing=True)
        )
    )
    return credential_fingerprint_for(user, credentials)


async def receipt_io[T](operation: Awaitable[T]) -> T:
    try:
        async with auth_store_transaction():
            return await operation
    except HTTPException:
        raise
    except Exception:
        raise security_store_unavailable() from None


async def store_receipt(redis: Any, grant: RecentAuthGrant) -> StepUpOut:
    if redis is None:
        raise security_store_unavailable()
    raw = secrets.token_urlsafe(32)
    stored = await receipt_io(
        redis.set(token_key(_RECEIPT, raw), _GRANT.dump_json(grant).decode(), nx=True, ex=_TTL)
    )
    if stored is not True:
        raise security_store_unavailable()
    return StepUpOut(step_up_token=raw, expires_at=grant.expires_at)


async def require_recent_auth(
    redis: Any,
    current: CurrentUser,
    request: Request,
    family_id: UUID,
    *,
    token: str | None,
    purpose: RecentAuthPurpose = "bulk_egress",
) -> RecentAuthGrant:
    if token is None or not canonical_token(token):
        raise recent_auth_required(purpose)
    if redis is None:
        raise security_store_unavailable()
    raw = await receipt_io(redis.get(token_key(_RECEIPT, token)))
    try:
        grant = _GRANT.validate_json(raw)
        if grant.expires_at.tzinfo is None or not (
            _now() < grant.expires_at <= _now() + timedelta(seconds=_TTL)
        ):
            raise ValueError
        expected = binding_for(
            current, request, credential_fingerprint=grant.binding.credential_fingerprint
        )
        if grant.family_id != family_id or grant.purpose != purpose or grant.binding != expected:
            raise ValueError
    except (ValueError, TypeError):
        raise recent_auth_required(purpose) from None
    return grant


async def recheck_receipt_binding(
    session: AsyncSession, current: CurrentUser, request: Request, grant: RecentAuthGrant
) -> None:
    # The caller owns family → credential locks; this is not a Redis authority cache.
    user = await session.get(User, current.user_id, populate_existing=True)
    if (
        user is None
        or not user.is_active
        or user.token_version != grant.binding.credential_epoch
        or grant.expires_at <= _now()
    ):
        raise recent_auth_required(grant.purpose)
    try:
        fingerprint = await credential_fingerprint(session, user)
    except HTTPException:
        raise recent_auth_required(grant.purpose) from None
    expected = binding_for(current, request, credential_fingerprint=fingerprint)
    if (
        not hmac.compare_digest(fingerprint, grant.binding.credential_fingerprint)
        or expected != grant.binding
    ):
        raise recent_auth_required(grant.purpose)
    if current.device_id is not None:
        device = await session.get(UserDevice, current.device_id, populate_existing=True)
        if device is None or device.user_id != current.user_id or device.revoked_at is not None:
            raise recent_auth_required(grant.purpose)


async def require_sharing_auth(
    request: Request, current: CurrentUser, session: AsyncSession, redis: Any, family_id: UUID
) -> None:
    """428 unless this session holds a live ``sharing`` receipt for this family.
    The receipt is read, never spent, so several shares inside its TTL prompt once. Call it
    after the route's own 403/404 gates and before any reservation, write, mint or mail, with no
    family lock held: it waits on Redis."""
    if (
        session.info.get("family_crypto_locks")
        or session.info.get("family_crypto_read_locks")
        or session.info.get("crypto_target_locked")
    ):
        raise RuntimeError("check the sharing proof before taking domain locks")
    grant = await require_recent_auth(
        redis,
        current,
        request,
        family_id,
        token=request.headers.get("X-Step-Up-Token"),
        purpose="sharing",
    )
    await recheck_receipt_binding(session, current, request, grant)


async def proof_authority(session: AsyncSession, current: CurrentUser, family_id: UUID) -> User:
    """Final proof transaction. Never await security storage while these locks are held."""
    from app.security.locks import acquire_family_crypto_lock
    from app.services.api_key import lock_credential_user

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    user = await lock_credential_user(session, current.user_id, token_version=current.token_version)
    membership = await session.scalar(
        select(Membership.id).where(
            Membership.user_id == current.user_id, Membership.family_id == family_id
        )
    )
    if membership is None:
        raise HTTPException(403, "not a member of this family")
    if current.device_id is not None:
        device = await session.scalar(
            select(UserDevice)
            .where(UserDevice.id == current.device_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if device is None or device.user_id != current.user_id or device.revoked_at is not None:
            raise session_refused("device_revoked", "session expired, please sign in again")
    return user


async def lock_egress_binding(
    session: AsyncSession,
    binding: AuthBinding,
    family_id: UUID,
    *,
    kind: str,
    preparing: bool = False,
    job_id: UUID | None = None,
) -> ExportJob | None:
    """Current authority in family → credential → device → job order. No Redis/builds."""
    from app.models.family import Family, Role
    from app.security.locks import acquire_family_crypto_lock
    from app.services.api_key import lock_credential_user
    from app.services.erasure.guard import pending_login_erasure

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    user = await lock_credential_user(
        session, binding.user_id, token_version=binding.credential_epoch
    )
    if await session.scalar(select(pending_login_erasure(binding.user_id))):
        raise session_refused("revoked", "session expired, please sign in again")
    if binding.device_id is not None:
        device = await session.scalar(
            select(UserDevice)
            .where(UserDevice.id == binding.device_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if device is None or device.user_id != binding.user_id or device.revoked_at is not None:
            raise session_refused("device_revoked", "session expired, please sign in again")
    family = await session.get(Family, family_id, populate_existing=True)
    member = await session.scalar(
        select(Membership)
        .where(Membership.family_id == family_id, Membership.user_id == binding.user_id)
        .execution_options(populate_existing=True)
    )
    if family is None or family.erasure_requested_at is not None or member is None:
        raise HTTPException(403, "not a member of this family")
    job = None
    if job_id is not None:
        job = await session.scalar(
            select(ExportJob)
            .where(ExportJob.id == job_id, ExportJob.family_id == family_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            job is None
            or job.kind != kind
            or (job.kind == "archive" and job.requested_by != binding.user_id)
            or (job.kind == "backup" and member.role not in (Role.owner, Role.admin))
        ):
            raise HTTPException(404, "export job not found")
    if kind == "backup" and member.role not in (Role.owner, Role.admin):
        raise HTTPException(403, "requires owner/admin role")
    if preparing and member.role == Role.viewer:
        raise HTTPException(403, "read-only access — needs member role or higher")
    # Only the reference of a validated session carries authority.
    if not re.fullmatch(r"access:[0-9a-f]{64}", binding.session_ref):
        raise recent_auth_required()
    try:
        fingerprint = await credential_fingerprint(session, user)
    except HTTPException:
        raise recent_auth_required() from None
    if not hmac.compare_digest(fingerprint, binding.credential_fingerprint):
        raise recent_auth_required()
    return job


@asynccontextmanager
async def locked_egress_authority(
    session: AsyncSession,
    current: CurrentUser,
    request: Request,
    family_id: UUID,
    grant: RecentAuthGrant,
    *,
    kind: str,
    job_id: UUID | None = None,
    preparing: bool = False,
) -> AsyncIterator[ExportJob | None]:
    # Expiry admits a request, not a build deadline. Publication repeats current authority
    # without extending the receipt or aborting an already-admitted response midway.
    if grant.family_id != family_id or grant.binding != binding_for(
        current, request, credential_fingerprint=grant.binding.credential_fingerprint
    ):
        raise recent_auth_required()
    yield await lock_egress_binding(
        session, grant.binding, family_id, kind=kind, preparing=preparing, job_id=job_id
    )


async def fresh_egress_transaction(session: AsyncSession) -> None:
    """End only a read preflight/completed audited build; never discard pending writes."""
    if session.new or session.dirty or session.deleted:
        raise RuntimeError("Egress preflight has pending writes")
    await session.commit()
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        await session.connection(execution_options={"isolation_level": "READ COMMITTED"})


async def admit_bulk_egress(
    session: AsyncSession,
    redis: Any,
    current: CurrentUser,
    request: Request,
    family_id: UUID,
    *,
    token: str | None,
    kind: str,
    preparing: bool = False,
    job_id: UUID | None = None,
) -> RecentAuthGrant:
    grant = await require_recent_auth(redis, current, request, family_id, token=token)
    await fresh_egress_transaction(session)
    async with locked_egress_authority(
        session,
        current,
        request,
        family_id,
        grant,
        kind=kind,
        preparing=preparing,
        job_id=job_id,
    ):
        if not preparing:
            await session.commit()
    return grant


async def record_admitted_download(
    session: AsyncSession, grant: RecentAuthGrant, kind: str, job_id: UUID | None = None
) -> None:
    from app.audit.log import AuditDetails, record_audit
    from app.models.audit import ActorType, AuditAction

    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(grant.binding.user_id),
        action=AuditAction.bulk_egress_download,
        family_id=grant.family_id,
        resource=str(job_id) if job_id is not None else None,
        reason=f"Bulk {kind} download admitted.",
        details=AuditDetails(related_ids=(grant.audit_id,)),
    )


# Bound backpressure while publication holds cut/conflict locks. This is not a
# receipt/build deadline; the rest of an admitted download has no new timer.
_FIRST_BODY_TIMEOUT_S = 5.0


async def send_egress_message(scope: Scope, message: Message, send: Send) -> None:
    """Acknowledge the transport send, outside BaseHTTPMiddleware's memory streams."""
    fence = scope.get("dossiermd.egress_publication")
    if fence is None:
        await send(message)
        return
    deadline, accepted = fence
    async with asyncio.timeout_at(deadline):
        await send(message)
    if message["type"] == "http.response.body" and (
        message.get("body") or not message.get("more_body", False)
    ):
        await accepted()
        scope.pop("dossiermd.egress_publication", None)


class AdmittedEgressResponse(Response):
    """Fence attachment headers and the first body send with current SQL authority."""

    def __init__(
        self,
        response_factory: Callable[[AsyncSession], Awaitable[Response]],
        *,
        authority_sessions: async_sessionmaker[AsyncSession],
        current: CurrentUser,
        request: Request,
        family_id: UUID,
        grant: RecentAuthGrant,
        kind: str,
        job_id: UUID | None = None,
        prepared_response: Response | None = None,
    ) -> None:
        super().__init__()
        self.response_factory = response_factory
        self.authority_sessions = authority_sessions
        self.current = current
        self.request = request
        self.family_id = family_id
        self.grant = grant
        self.kind = kind
        self.job_id = job_id
        self.prepared_response = prepared_response

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = self.prepared_response
        started = False
        released = False
        try:
            async with self.authority_sessions() as session:
                await fresh_egress_transaction(session)
                async with locked_egress_authority(
                    session,
                    self.current,
                    self.request,
                    self.family_id,
                    self.grant,
                    kind=self.kind,
                    job_id=self.job_id,
                ):
                    response = await self.response_factory(session)
                    # Durable disclosure audit while the authority locks remain held.
                    async with self.authority_sessions() as audit_session:
                        await record_admitted_download(
                            audit_session, self.grant, self.kind, self.job_id
                        )
                        await audit_session.commit()

                    published = asyncio.Event()

                    async def accepted() -> None:
                        nonlocal released
                        await session.commit()
                        released = True
                        published.set()

                    scope["dossiermd.egress_publication"] = (
                        asyncio.get_running_loop().time() + _FIRST_BODY_TIMEOUT_S,
                        accepted,
                    )

                    async def fenced_send(message: Message) -> None:
                        nonlocal started
                        if message["type"] == "http.response.start":
                            started = True
                        if scope.get("dossiermd.egress_transport"):
                            await send(message)
                        else:
                            await send_egress_message(scope, message, send)
                        if (
                            not released
                            and message["type"] == "http.response.body"
                            and (message.get("body") or not message.get("more_body", False))
                        ):
                            await published.wait()

                    await response(scope, receive, fenced_send)
        except HTTPException as exc:
            if started:
                raise
            await JSONResponse(
                {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
            )(scope, receive, send)
        finally:
            scope.pop("dossiermd.egress_publication", None)
            # StreamingResponse's background callback is not guaranteed on disconnect or
            # pre-publication refusal. Closing a spool twice is harmless.
            if response is not None:
                # BaseHTTPMiddleware cancels its child task on transport failure. Shield
                # disposal from that cancellation so an open spool cannot escape cleanup.
                with anyio.CancelScope(shield=True):
                    try:
                        iterator = getattr(response, "body_iterator", None)
                        close = getattr(iterator, "aclose", None)
                        if close is not None:
                            await close()
                    finally:
                        if response.background is not None:
                            await response.background()


def admitted_response(
    response: Response,
    current: CurrentUser,
    request: Request,
    family_id: UUID,
    grant: RecentAuthGrant,
    *,
    kind: str,
) -> AdmittedEgressResponse:
    from app import db

    async def ready(session: AsyncSession) -> Response:
        return response

    return AdmittedEgressResponse(
        ready,
        authority_sessions=db.SessionLocal,
        current=current,
        request=request,
        family_id=family_id,
        grant=grant,
        kind=kind,
        prepared_response=response,
    )
