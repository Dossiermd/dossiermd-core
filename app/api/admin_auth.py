"""Admin-console authentication — the ``admin_users`` realm.

Completely separate from patient ``/auth``: different table, different token realm
("admin"), so the two credential stores never cross. The standalone ``admin/`` app
signs in here; patient apps never touch these routes.

Every operator session requires a password AND a WebAuthn user-verified passkey.
``/login`` only answers the next step: ``factor`` (a UV assertion challenge) or
``enrollment`` (no passkey yet: enroll with the one-use CLI capability, then sign in
again). ``/factor/complete`` is the only operator session issuer. Enrollment never creates
a session. All ceremonies are browser-transport only (exact Origin, CSRF header and
context), the RP ID/origin come only from trusted installation configuration, and each
route is admitted before any account lookup, KDF or ceremony work.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.browser_sessions import (
    _binding,
    _session_response,
    admin_refresh_guard,
    browser_refresh,
)
from app.db import get_session
from app.deps import CurrentAdmin, get_current_admin, get_redis
from app.models.admin_security import AdminSecurityNotice, AdminWebauthnCredential
from app.models.admin_user import AdminUser
from app.schemas import AdminAccountOut, AdminLoginRequest, RefreshRequest
from app.schemas.admin_auth import (
    AdminChallengeOut,
    AdminEnrollmentOptionsRequest,
    AdminEnrollmentRequiredOut,
    AdminFactorCompleteRequest,
    AdminFactorRequiredOut,
    AdminSecurityNoticeOut,
    AdminSigninChallengeOut,
    AdminStepUpOptionsRequest,
    AdminStepUpOut,
)
from app.schemas.sessions import (
    SESSION_ERROR_RESPONSES,
    BrowserRefreshRequest,
    BrowserSessionOut,
    NativeRefreshRequest,
)
from app.security.browser_transport import (
    admin_issuer_guard,
    select_session_transport,
    session_error,
)
from app.security.passwords import hash_password_async, needs_rehash
from app.services import admin_factors
from app.services import sessions as core
from app.services.cost_admission import (
    admit_operator_ceremony,
    admit_operator_notice_read,
    admit_operator_step_up,
)
from app.services.email import MailIntent, send_email
from app.services.ratelimit import (
    browser_auth_admission,
    client_identity,
    identity_ip_line,
    network_bucket,
)
from app.services.secops import SignalKind, emit
from app.services.security_alerts import derive_label

logger = logging.getLogger("dossiermd.admin_auth")

router = APIRouter(prefix="/admin/auth", tags=["admin-auth"])

_INVALID_CREDENTIALS = "invalid credentials"
_CEREMONY_RESPONSES: dict[int | str, dict[str, Any]] = {
    **SESSION_ERROR_RESPONSES,
    401: {"description": "Invalid email or password."},
}

# Strong refs for fire-and-forget alert emails, so the tasks aren't GC'd mid-send.
_BG_EMAIL_TASKS: set[asyncio.Task] = set()


def _now() -> datetime:
    return datetime.now(UTC)


async def _send_admin_signin_email(
    to: str, *, ip_line: str, ua: str, when: str, user_id: object | None = None
) -> None:
    try:
        await send_email(
            MailIntent("security", to, str(uuid4()), user_id, None),
            subject="New sign-in to the DossierMD operator console",
            text=(
                f"Your DossierMD operator account was just signed in.\n\nTime: {when}\n{ip_line}"
                f"\nDevice: {ua}\n\nIf this wasn't you, ask another super admin to reset your "
                f"operator passkey and deactivate the account."
            ),
        )
    except Exception:  # noqa: BLE001 - sign-in notifications must never block login
        logger.warning("mail purpose=security outcome=failed")


def _spawn_admin_signin_email(
    to: str, *, ip_line: str, ua: str, user_id: object | None = None
) -> None:
    """After the issuing commit only: the durable in-console notice is already written."""
    when = datetime.now(tz=UTC).strftime("%Y-%m-%d %H:%M UTC")
    task = asyncio.get_running_loop().create_task(
        _send_admin_signin_email(to, ip_line=ip_line, ua=ua, when=when, user_id=user_id)
    )
    _BG_EMAIL_TASKS.add(task)
    task.add_done_callback(_BG_EMAIL_TASKS.discard)


def account_out(a: AdminUser) -> AdminAccountOut:
    return AdminAccountOut(
        id=a.id,
        email=a.email,
        display_name=a.display_name,
        role=a.role,
        is_active=a.is_active,
        last_login_at=a.last_login_at,
        created_at=a.created_at,
    )


async def _admit(request: Request, redis: Any, purpose: str, *, account: str) -> None:
    """Closed browser admission, then the CLOSED per-network and per-account ceremony
    budgets (300 s); every one refuses before any lookup, KDF or verifier work."""
    await browser_auth_admission(request, redis, realm="admin")
    await admit_operator_ceremony(
        redis,
        purpose=purpose,
        network=network_bucket(client_identity(request)),
        account=account,
    )


async def _password(
    session: AsyncSession, email: str, password: str
) -> admin_factors.VerifiedOperatorPassword:
    proof = await admin_factors.prove_operator_password(session, email=email, password=password)
    if proof is None:
        emit(SignalKind.ADMIN_LOGIN_FAILED, attrs={"stage": "password"})
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, _INVALID_CREDENTIALS)
    return proof


@router.post(
    "/login",
    response_model=AdminSigninChallengeOut,
    responses=_CEREMONY_RESPONSES,
    dependencies=[Depends(admin_issuer_guard)],
    response_description="Password accepted: the next operator step (passkey or enrollment).",
)
async def admin_login(
    req: AdminLoginRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> AdminFactorRequiredOut | AdminEnrollmentRequiredOut:
    """Password step. Never a token, cookie or session: an enrolled operator gets a UV
    assertion challenge; an operator without a passkey gets enrollment instructions."""
    rp_id, origin = admin_factors.ceremony_config()
    await _admit(request, redis, "adminlogin", account=f"email:{req.email}")
    now = _now()
    binding = await _binding(request, session, "admin", now)
    proof = await _password(session, req.email, req.password)
    enrolled = await session.scalar(
        select(AdminWebauthnCredential.id).where(
            AdminWebauthnCredential.admin_user_id == proof.admin_id
        )
    )
    stored_hash = await session.scalar(
        select(AdminUser.password_hash).where(AdminUser.id == proof.admin_id)
    )
    await session.rollback()
    if enrolled is None:
        return AdminEnrollmentRequiredOut()
    # Transparent upgrade of outdated KDF parameters (as patient login): hashed here, before
    # any lock, and stored with the challenge under the operator lock.
    upgraded = (
        await hash_password_async(req.password)
        if stored_hash is not None and needs_rehash(stored_hash)
        else None
    )
    challenge = await admin_factors.begin_operator_signin(
        session,
        binding=binding,
        password_proof=proof,
        rp_id=rp_id,
        origin=origin,
        now=now,
        upgraded_hash=upgraded,
    )
    return AdminFactorRequiredOut(
        challenge_id=challenge.challenge_id,
        options=challenge.options,
        expires_at=challenge.expires_at,
    )


@router.post(
    "/factor/complete",
    response_model=BrowserSessionOut,
    responses=_CEREMONY_RESPONSES,
    dependencies=[Depends(admin_issuer_guard)],
    response_description="Operator session issued after a user-verified passkey assertion.",
)
async def admin_factor_complete(
    req: AdminFactorCompleteRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> BrowserSessionOut:
    rp_id, origin = admin_factors.ceremony_config()
    await _admit(request, redis, "adminfactor", account=f"challenge:{req.challenge_id}")
    now = _now()
    binding = await _binding(request, session, "admin", now)
    try:
        proof = await admin_factors.verify_operator_factor(
            session,
            challenge_id=req.challenge_id,
            credential=req.credential,
            purpose="signin",
            rp_id=rp_id,
            origin=origin,
            now=now,
        )
    except HTTPException as exc:
        if exc.status_code == 400:
            emit(SignalKind.ADMIN_LOGIN_FAILED, attrs={"stage": "factor"})
        raise
    outcome = await admin_factors.complete_operator_signin(
        session, binding=binding, proof=proof, now=now
    )
    issued = await _session_response(request, response, session, "admin", outcome, now)
    admin = await session.get(AdminUser, proof.admin_id)
    if admin is not None:
        _spawn_admin_signin_email(
            admin.email,
            user_id=admin.id,
            ip_line=identity_ip_line(client_identity(request)),
            # A coarse label, never the raw header: it is unbounded and can carry line breaks.
            ua=derive_label(
                device_name="", platform=None, user_agent=request.headers.get("user-agent", "")
            ),
        )
    return issued


@router.post(
    "/enrollment/options",
    response_model=AdminChallengeOut,
    responses=_CEREMONY_RESPONSES,
    dependencies=[Depends(admin_issuer_guard)],
    response_description="A single-use passkey registration challenge.",
)
async def admin_enrollment_options(
    req: AdminEnrollmentOptionsRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> AdminChallengeOut:
    """Password plus the one-use CLI enrollment capability -> a UV registration challenge.
    The capability is consumed only by a successful registration completion."""
    rp_id, origin = admin_factors.ceremony_config()
    await _admit(request, redis, "adminenroll", account=f"email:{req.email}")
    now = _now()
    binding = await _binding(request, session, "admin", now)
    proof = await _password(session, req.email, req.password)
    return await admin_factors.begin_operator_enrollment(
        session,
        binding=binding,
        admin_id=proof.admin_id,
        capability=req.enrollment_capability,
        password_proof=proof,
        rp_id=rp_id,
        origin=origin,
        now=now,
    )


@router.post(
    "/enrollment/complete",
    status_code=204,
    responses=_CEREMONY_RESPONSES,
    dependencies=[Depends(admin_issuer_guard)],
    response_description="Passkey enrolled. No session: sign in again with password and passkey.",
)
async def admin_enrollment_complete(
    req: AdminFactorCompleteRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> Response:
    rp_id, origin = admin_factors.ceremony_config()
    await _admit(request, redis, "adminenroll", account=f"challenge:{req.challenge_id}")
    now = _now()
    binding = await _binding(request, session, "admin", now)
    proof = await admin_factors.verify_operator_factor(
        session,
        challenge_id=req.challenge_id,
        credential=req.credential,
        purpose="enrollment",
        rp_id=rp_id,
        origin=origin,
        now=now,
    )
    try:
        await admin_factors.complete_operator_enrollment_locked(
            session, binding=binding, proof=proof, now=now
        )
        await session.commit()
    except HTTPException:
        await session.rollback()
        raise
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        await core._rollback_unavailable(session)
        raise session_error(503, "session_unavailable", 5) from None
    return Response(status_code=204)


@router.post(
    "/refresh",
    response_model=BrowserSessionOut,
    response_description="Operator session refreshed.",
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(admin_refresh_guard)],
)
async def admin_refresh(
    req: BrowserRefreshRequest | NativeRefreshRequest | RefreshRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> BrowserSessionOut:
    """Cookie-only rotation of a UV-assured operator chain. There is no native or
    stateless admin refresh: old admin JWT pairs carry no authority."""
    if select_session_transport(request, realm="admin", issuing=True) != "browser":
        raise session_error(400, "browser_transport_required")
    return await browser_refresh(req, request, response, session, redis, "admin")


@router.get("/me", response_model=AdminAccountOut)
async def admin_me(current: CurrentAdmin = Depends(get_current_admin)) -> AdminAccountOut:
    return account_out(current.admin)


@router.get(
    "/security-notices",
    response_model=list[AdminSecurityNoticeOut],
    response_description="The signed-in operator's own security notices, newest first.",
)
async def admin_security_notices(
    before_id: UUID | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    current: CurrentAdmin = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> list[AdminSecurityNoticeOut]:
    """Self-only and bounded: never another operator's notices or any directory data."""
    await admit_operator_notice_read(redis, current.admin.id)
    query = select(AdminSecurityNotice).where(AdminSecurityNotice.admin_user_id == current.admin.id)
    if before_id is not None:
        anchor = await session.get(AdminSecurityNotice, before_id)
        if anchor is None or anchor.admin_user_id != current.admin.id:
            return []
        query = query.where(
            or_(
                AdminSecurityNotice.created_at < anchor.created_at,
                and_(
                    AdminSecurityNotice.created_at == anchor.created_at,
                    AdminSecurityNotice.id < anchor.id,
                ),
            )
        )
    rows = (
        await session.scalars(
            query.order_by(
                AdminSecurityNotice.created_at.desc(), AdminSecurityNotice.id.desc()
            ).limit(limit)
        )
    ).all()
    return [
        AdminSecurityNoticeOut(id=row.id, kind=row.kind, created_at=row.created_at) for row in rows
    ]


# --- Fresh step-up: purpose + target bound, one use, <= 300 s -------------
_STEP_UP_RESPONSES: dict[int | str, dict[str, Any]] = {
    **SESSION_ERROR_RESPONSES,
    403: {"description": "This role cannot confirm this action (operator_step_up_required)."},
}


async def _step_up_start(
    request: Request, session: AsyncSession, redis: Any, current: CurrentAdmin
) -> tuple[str, str, Any, datetime, UUID, UUID | None]:
    """Trusted RP, closed per-operator budget, then the caller's own browser binding. The
    authentication read is ended first (ids captured before): the ceremony services need a
    clean session and recheck everything under their own locks."""
    rp_id, origin = admin_factors.ceremony_config()
    admin_id, session_id = current.admin.id, current.session_id
    await admit_operator_step_up(redis, admin_id)
    await session.rollback()
    now = _now()
    binding = await _binding(request, session, "admin", now)
    return rp_id, origin, binding, now, admin_id, session_id


@router.post(
    "/step-up/options",
    response_model=AdminChallengeOut,
    responses=_STEP_UP_RESPONSES,
    response_description="A single-use UV assertion challenge for one purpose and target.",
)
async def admin_step_up_options(
    req: AdminStepUpOptionsRequest,
    request: Request,
    current: CurrentAdmin = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> AdminChallengeOut:
    rp_id, origin, binding, now, admin_id, session_id = await _step_up_start(
        request, session, redis, current
    )
    return await admin_factors.begin_operator_step_up(
        session,
        admin_id=admin_id,
        session_id=session_id,
        binding=binding,
        purpose=req.purpose,
        target=req.target,
        rp_id=rp_id,
        origin=origin,
        now=now,
    )


@router.post(
    "/step-up/complete",
    response_model=AdminStepUpOut,
    responses=_STEP_UP_RESPONSES,
    response_description="A one-use step-up receipt, returned once.",
)
async def admin_step_up_complete(
    req: AdminFactorCompleteRequest,
    request: Request,
    response: Response,
    current: CurrentAdmin = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> AdminStepUpOut:
    rp_id, origin, binding, now, admin_id, session_id = await _step_up_start(
        request, session, redis, current
    )
    proof = await admin_factors.verify_operator_factor(
        session,
        challenge_id=req.challenge_id,
        credential=req.credential,
        purpose="step_up",
        rp_id=rp_id,
        origin=origin,
        now=now,
    )
    raw, receipt = await admin_factors.complete_operator_step_up(
        session,
        admin_id=admin_id,
        session_id=session_id,
        binding=binding,
        proof=proof,
        now=now,
    )
    response.headers["Cache-Control"] = "no-store"
    return AdminStepUpOut.model_validate(
        {
            "receipt": raw,
            "purpose": receipt.purpose,
            "target": receipt.target,
            "expires_at": receipt.expires_at,
        }
    )
