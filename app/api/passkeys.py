"""Passkey (WebAuthn) endpoints: register an authenticator for the signed-in user, list/remove
them, and a passwordless login flow. Verification + challenge handling live in
``app/services/passkeys.py``; this module is just the HTTP surface + token issuance."""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import (
    _signin_result,
    admit_authenticated,
    prepare_reauth,
    reauth_passkey,
    recheck_owner_session,
    recheck_reauth,
    spend_reauth_passkey,
)
from app.api.restore_gate import RESTORE_REFUSALS
from app.audit.log import record_audit
from app.db import get_session
from app.deps import CurrentUser, get_current_user, get_redis, get_redis_degraded
from app.models.audit import AuditAction
from app.models.passkey import WebauthnCredential
from app.schemas import LoginResult, PasskeyRegisterBeginRequest
from app.schemas.sessions import (
    SESSION_ERROR_RESPONSES,
    SessionOut,
    TwofaChallengeOut,
)
from app.security.browser_transport import (
    patient_issuer_guard,
)
from app.services import auth_links, passkeys, security_alerts
from app.services.api_key import lock_credential_user
from app.services.clinical_text import PROTOCOL_TEXT_MAX
from app.services.device_hold import require_settled_device
from app.services.ratelimit import (
    auth_finish,
    client_identity,
    security_store_unavailable,
)
from app.services.retry_errors import AUTH_RESPONSES, SECURITY_HOLD_RESPONSES
from app.services.secops import SignalKind, emit

router = APIRouter(prefix="/auth/passkeys", tags=["passkeys"], responses=AUTH_RESPONSES)


class RegisterComplete(BaseModel):
    credential: dict  # the PublicKeyCredential JSON from navigator.credentials.create
    # Stored truncated to 100 characters; the input is only bounded (a backstop).
    name: str = Field(default="Passkey", max_length=PROTOCOL_TEXT_MAX)


class LoginBegin(BaseModel):
    email: str | None = None


class LoginComplete(BaseModel):
    handle: str
    credential: dict  # the assertion JSON from navigator.credentials.get


class PasskeyOut(BaseModel):
    id: uuid.UUID
    name: str
    created_at: str
    last_used_at: str | None


class LoginOptions(BaseModel):
    handle: str
    options: dict


@router.post("/register/begin", responses=SECURITY_HOLD_RESPONSES)
async def register_begin(
    req: PasskeyRegisterBeginRequest,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> dict:
    """Mint a user-bound registration challenge after password and enrolled-factor step-up."""
    await require_settled_device(session, current)
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "passkey_enroll",
        req.current_password,
        req.totp_code,
        enrollment=True,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )
    user = current.user
    try:
        options = await passkeys.begin_registration(
            session,
            redis,
            user,
            recovery_hash=proof.recovery_hash,
            proof=proof,
            owner_session_key=auth_links.owner_session_key(
                current, request.headers.get("authorization", "")
            ),
        )
        locked = await lock_credential_user(
            session, current.user_id, token_version=current.token_version
        )
        await recheck_owner_session(session, current, proof)
        if proof.credential_epoch is not None:
            from app.services.auth_links import auth_credential_epoch, unavailable

            if auth_credential_epoch(locked) != proof.credential_epoch:
                raise unavailable()
        # Begin never consumes a recovery code; completion owns that mutation.
        if (locked.password_hash, locked.totp_enabled, locked.totp_secret) != (
            proof.password_hash,
            proof.factor_enabled,
            proof.factor_secret,
        ):
            raise HTTPException(409, "Your sign-in settings changed. Please try again.")
        await spend_reauth_passkey(session, current.user_id, proof)
        await session.commit()
    except HTTPException:
        raise
    except passkeys.RegistrationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.detail) from exc
    except Exception as exc:  # noqa: BLE001 — safe fallback for storage errors
        passkeys.log_failure("registration begin", exc)
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Could not add the passkey. Try again."
        ) from exc
    return options


@router.post("/register/complete", response_model=PasskeyOut, status_code=status.HTTP_201_CREATED)
async def register_complete(
    req: RegisterComplete,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> PasskeyOut:
    passkeys._check_authentication_payload(await request.body(), request_body=True)
    user = current.user
    link_epoch = auth_links.auth_credential_epoch(user)
    try:
        cred = await passkeys.complete_registration(
            session,
            redis,
            user,
            json.dumps(req.credential),
            req.name,
            current=current,
            request=request,
        )
        await session.flush()
        await record_audit(
            session,
            actor_type=current.principal.actor_type,
            actor_id=current.principal.actor_id,
            action=AuditAction.passkey_create,
            resource=str(cred.id),
            reason="passkey added",
        )
        await session.commit()
        await auth_links.invalidate_changed_auth_links(redis, user, link_epoch)
    except HTTPException:
        raise
    except passkeys.RegistrationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.detail) from exc
    except Exception as exc:  # noqa: BLE001 — safe fallback for storage errors
        passkeys.log_failure("registration complete", exc)
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Could not add the passkey. Try again."
        ) from exc
    security_alerts.spawn_credential_alert(user, "passkey_added")
    return PasskeyOut(
        id=cred.id,
        name=cred.name,
        created_at=cred.created_at.isoformat(),
        last_used_at=None,
    )


@router.get("", response_model=list[PasskeyOut])
async def list_passkeys(
    request: Request,
    redis=Depends(get_redis),
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[PasskeyOut]:
    reservation = await admit_authenticated(redis, current, request, "security_read")
    if not await auth_finish(redis, reservation, outcome="passed"):
        raise security_store_unavailable()
    rows = (
        await session.execute(
            select(WebauthnCredential)
            .where(WebauthnCredential.user_id == current.user_id)
            .order_by(WebauthnCredential.created_at.desc())
        )
    ).scalars()
    return [
        PasskeyOut(
            id=c.id,
            name=c.name,
            created_at=c.created_at.isoformat(),
            last_used_at=c.last_used_at.isoformat() if c.last_used_at else None,
        )
        for c in rows
    ]


@router.delete(
    "/{passkey_id}", status_code=status.HTTP_204_NO_CONTENT, responses=SECURITY_HOLD_RESPONSES
)
async def delete_passkey(
    request: Request,
    passkey_id: uuid.UUID,
    req: PasskeyRegisterBeginRequest,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> None:
    await require_settled_device(session, current)
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "passkey_enroll",
        req.current_password,
        req.totp_code,
        enrollment=False,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )
    user = await lock_credential_user(session, current.user_id, token_version=current.token_version)
    await recheck_owner_session(session, current, proof)
    link_epoch = auth_links.auth_credential_epoch(user)
    await recheck_reauth(session, user, proof)
    cred = await session.get(WebauthnCredential, passkey_id)
    if cred is None or cred.user_id != current.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "passkey not found")
    await session.delete(cred)
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=current.principal.actor_id,
        action=AuditAction.passkey_delete,
        resource=str(cred.id),
        reason="passkey removed",
    )
    await session.commit()
    await auth_links.invalidate_changed_auth_links(redis, user, link_epoch)
    security_alerts.spawn_credential_alert(user, "passkey_removed")


@router.post("/login/begin", response_model=LoginOptions)
async def login_begin(
    req: LoginBegin,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> LoginOptions:
    handle, options = await passkeys.begin_authentication(
        session, redis, req.email, identity=client_identity(request)
    )
    return LoginOptions(handle=handle, options=options)


@router.post(
    "/login/complete",
    response_model=LoginResult | SessionOut | TwofaChallengeOut,
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_issuer_guard)],
    response_description="Successful sign-in flow result.",
)
async def login_complete(
    req: LoginComplete,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> Any:
    try:
        passkeys._check_authentication_payload(await request.body(), request_body=True)
        user = await passkeys.complete_authentication(
            session,
            redis,
            req.handle,
            json.dumps(req.credential),
            identity=client_identity(request),
        )
    except HTTPException:
        raise
    except RESTORE_REFUSALS:
        raise
    except passkeys.AuthenticationError as exc:
        emit(SignalKind.PASSKEY_FAILED, request=request)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, exc.detail) from exc
    except Exception as exc:  # noqa: BLE001 — never expose verifier/store details
        # An outage must not read as a spray.
        if not isinstance(exc, SQLAlchemyError | OSError):
            emit(SignalKind.PASSKEY_FAILED, request=request)
        passkeys.log_failure("sign-in complete", exc)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Could not sign in with that passkey. Try again."
        ) from exc
    return await _signin_result(session, redis, request, user, response)
