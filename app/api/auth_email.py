"""Verify-first signup and email-change endpoints.

Every refusal here is a 4xx that is NOT 401/403: the mobile clients end the session and
wipe the offline vault on a DossierMD JSON 401/403 (OfflinePolicy.kt / OfflinePolicy.swift).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse

from app.api.auth import (
    _create_account,
    _spawn_change_mail,
    _spawn_email_changed_notices,
    admit_request,
    reserve_auth_email,
)
from app.api.legacy_capabilities import RETIRED_RESPONSES, legacy_link_retired
from app.audit.log import record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import CurrentUser, get_current_user, get_redis
from app.models.audit import ActorType, AuditAction
from app.models.email_challenge import EmailChallenge
from app.models.family import Membership
from app.models.user import User
from app.realtime import publish_change, publish_user_change
from app.schemas import (
    AccountAcceptanceRequest,
    ConfirmEmailRequest,
    EmailLinkResult,
    PasswordPolicyErrorOut,
    RegisterResponse,
    ResendSignupRequest,
    VerificationSentOut,
    VerifySignupRequest,
)
from app.schemas.sessions import (
    SESSION_ERROR_RESPONSES,
    BrowserRegisterResponse,
    BrowserSignupLinkOut,
    EmailNonIssuingOut,
    NativeRegisterResponse,
    NativeSignupLinkOut,
)
from app.security import recovery
from app.security.boundary import recovery_preparation_engine
from app.security.browser_transport import patient_issuer_guard
from app.security.locks import acquire_family_crypto_lock
from app.security.passwords import verify_password_async
from app.security.principal import Principal
from app.services import email_verification as ev
from app.services import password_reset_hold as reset_hold
from app.services import sessions as core
from app.services.account_acceptance import require_open_signup, validate_account_acceptance
from app.services.account_rescue import email_reserved, issue_rescue_link
from app.services.api_key import lock_credential_user, revoke_all_for_user
from app.services.email import MailIntent
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.password_screening import screen_new_password
from app.services.ratelimit import auth_recipient_admit, auth_store_transaction
from app.services.retry_errors import AUTH_RESPONSES

router = APIRouter(prefix="/auth", tags=["auth"], responses=AUTH_RESPONSES)

CODE_INVALID = ev.CODE_INVALID
_PASSWORD_REQUIRED = {
    "code": "password_required",
    "message": "Enter the password you chose when you signed up.",
}
_PASSWORD_MISMATCH = {
    "code": "password_mismatch",
    "message": "That password doesn't match this sign-up. Check it, or start the sign-up "
    "again to get a new code.",
}
_SIGNUP_UNAVAILABLE = {
    "code": "signup_unavailable",
    "message": "This sign-up can no longer be completed. Sign in, or reset your password.",
}


def _require_enabled() -> None:
    if not ev.verification_enabled():
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            {
                "code": "verification_disabled",
                "message": "Email verification is turned off on this server.",
            },
        )


async def _email_taken(
    session: AsyncSession, email: str, *, exclude_user_id: uuid.UUID | None = None
) -> bool:
    stmt = select(User).where(User.email == email)
    if exclude_user_id is not None:
        stmt = stmt.where(User.id != exclude_user_id)
    taken = (await session.execute(stmt)).scalar_one_or_none() is not None
    return taken or await email_reserved(session, email, holder=exclude_user_id)


async def _consume_after_rollback(
    session: AsyncSession,
    challenge_id: uuid.UUID,
    code_hmac: str,
    *,
    user_id: uuid.UUID | None = None,
) -> None:
    """Burn the challenge this request proved. A start or resend that re-armed the row since
    keeps its own code: ``code_hmac`` names the one that was proven."""
    await session.rollback()
    if user_id is not None:
        try:
            await lock_user_inbound_families(session, user_id)
        except LookupError:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID) from None
    await session.execute(
        update(EmailChallenge)
        .where(
            EmailChallenge.id == challenge_id,
            EmailChallenge.code_hmac == code_hmac,
            EmailChallenge.consumed_at.is_(None),
        )
        .values(consumed_at=datetime.now(UTC), payload=None)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


def _signup_revision(ch: EmailChallenge) -> tuple[Any, ...]:
    return (
        ch.id,
        ch.email,
        ch.code_hmac,
        ch.link_hash,
        ch.expires_at,
        dict(ch.payload or {}),
        ch.consumed_at,
    )


async def _prepare_signup(
    session: AsyncSession,
    ch: EmailChallenge,
    password: str,
) -> tuple[tuple[Any, ...], bool, recovery.PreparedRecoveryWrap]:
    revision = _signup_revision(ch)
    payload = dict(ch.payload or {})
    verified = await verify_password_async(password, payload["password_hash"])
    if verified:
        await screen_new_password(
            password, email=ch.email, display_name=payload["display_name"], field="password"
        )
    engine = recovery_preparation_engine(session)
    await session.rollback()
    prepared = await recovery.prepare_recovery_wrap(uuid4(), family_engine=engine)
    return revision, verified, prepared


async def _complete_signup(
    session: AsyncSession,
    request: Request,
    ch: EmailChallenge,
    password: str | None,
    *,
    prepared: recovery.PreparedRecoveryWrap,
    password_verified: bool,
    response: Response,
) -> RegisterResponse | NativeRegisterResponse | BrowserRegisterResponse:
    """Turn a proven signup challenge into an account. Re-checks the address: an invite
    signup or another user's address change may have claimed it since the code was sent."""
    require_open_signup()
    if not password:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, _PASSWORD_REQUIRED)
    if not ev.apply_signup_password_result(ch, password_verified):
        await session.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, _PASSWORD_MISMATCH)
    payload = dict(ch.payload or {})
    ev.consume(ch)
    if await _email_taken(session, ch.email):
        await session.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, _SIGNUP_UNAVAILABLE)
    acceptance = AccountAcceptanceRequest.model_validate(payload["acceptance"])
    try:
        # A policy published since the code was sent was never shown to this person: the
        # account must not record it as accepted. A terminal 400 like signup_unavailable,
        # so every client shows the message.
        validate_account_acceptance(acceptance)
    except HTTPException as exc:
        await session.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.detail) from None
    challenge_id, proven_hmac = ch.id, ch.code_hmac
    try:
        return await _create_account(
            session,
            request,
            email=ch.email,
            password_hash=payload["password_hash"],
            display_name=payload["display_name"],
            family_name=payload["family_name"],
            country=payload["country"],
            acceptance=acceptance,
            # The attestation is when the boxes were ticked, not when the code was typed.
            accepted_at=datetime.fromisoformat(payload["submitted_at"]),
            verified=True,
            prepared=prepared,
            response=response,
        )
    except IntegrityError:
        await _consume_after_rollback(session, challenge_id, proven_hmac)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, _SIGNUP_UNAVAILABLE) from None


@router.post(
    "/register/verify",
    response_model=RegisterResponse
    | Annotated[NativeRegisterResponse | BrowserRegisterResponse, Field(discriminator="transport")],
    status_code=status.HTTP_201_CREATED,
    responses={
        **SESSION_ERROR_RESPONSES,
        422: {
            "model": PasswordPolicyErrorOut,
            "description": "Refused: password policy, account policy or request validation",
        },
    },
    dependencies=[Depends(patient_issuer_guard)],
    response_description="Successful sign-in flow result.",
)
async def verify_signup(
    req: VerifySignupRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> RegisterResponse | NativeRegisterResponse | BrowserRegisterResponse:
    """Finish a verify-first signup with the mailed code: creates the account and returns the
    first session plus the one-time recovery phrase."""
    _require_enabled()
    await admit_request(redis, request, "signup_confirm")
    if not req.password:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, _PASSWORD_REQUIRED)
    ch = await ev.pending_signup(session, req.email, lock=False)
    if ch is None or not ev.is_live(ch):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
    revision, verified, prepared = await _prepare_signup(session, ch, req.password)
    with prepared:
        await acquire_family_crypto_lock(session, prepared.family_id, blocking=True)
        ch = await ev.pending_signup(session, req.email)
        if ch is None or _signup_revision(ch) != revision:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
        if not ev.check_code(ch, req.code):
            await session.commit()
            raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
        return await _complete_signup(
            session,
            request,
            ch,
            req.password,
            prepared=prepared,
            password_verified=verified,
            response=response,
        )


@router.post(
    "/register/resend",
    response_model=VerificationSentOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def resend_signup(
    req: ResendSignupRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> VerificationSentOut:
    """Send a fresh code for a pending signup. Always 202, same body: says nothing about
    whether the address has an account or a pending signup. A closed server refuses it: a
    fresh code could no longer finish, and the refusal names only the server's mode."""
    _require_enabled()
    require_open_signup()
    async with auth_store_transaction():
        try:
            await admit_request(redis, request, "signup_resend", email=req.email)
            reservation = await reserve_auth_email(
                MailIntent("verification", req.email, str(uuid4())), redis=redis
            )
        except HTTPException as exc:
            if (
                exc.status_code == 429
                and isinstance(exc.detail, dict)
                and exc.detail.get("code") == "mail_rate_limited"
            ):
                return VerificationSentOut()
            raise
    ch = await ev.pending_signup(session, req.email)
    if ch is not None and ev.is_resendable(ch):
        issued = ev.rotate_challenge(ch, reservation)
        await session.commit()
        ev.spawn_code_mail(issued)
    return VerificationSentOut()


_EMAIL_UNAVAILABLE = {
    "code": "email_unavailable",
    "message": "That address can no longer be used. Try a different one.",
}


async def _apply_user_challenge(
    session: AsyncSession, user: User, ch: EmailChallenge, redis: Any
) -> Literal["change", "verify"]:
    """Apply a proven change/verify challenge and commit. A change switches the sign-in
    address, marks it verified, bumps token_version (every session signs in again with the
    new address), clears pending elevations and sends today's notices to both addresses
    after the commit."""
    from app.services.auth_links import auth_credential_epoch, invalidate_auth_links

    link_epoch, link_email = auth_credential_epoch(user), user.email
    now = datetime.now(UTC)
    bound_epoch = (ch.payload or {}).get("credential_epoch")
    rebind_payload = (ch.payload or {}).get("opaque_rebind")
    ev.consume(ch)
    if ch.purpose == ev.ChallengePurpose.change.value:
        # A password, factor or session change since the start voids the change.
        if bound_epoch is not None and bound_epoch != link_epoch:
            await session.commit()
            raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
        if await _email_taken(session, ch.email, exclude_user_id=user.id):
            await session.commit()
            raise HTTPException(status.HTTP_400_BAD_REQUEST, _EMAIL_UNAVAILABLE)
        # An account whose password is never sent switches its login record with the address
        # (``ChangeEmailRequest.opaque_rebind``); the epoch check above kept it current.
        from app.api.opaque_auth import apply_email_rebind, email_rebind, mark_owner_escrow_stale

        if (user.opaque_record is not None) != (rebind_payload is not None):
            await session.commit()
            raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
        rebind = email_rebind(rebind_payload, user) if rebind_payload is not None else None
        if rebind is not None and rebind.cred_version != user.opaque_cred_version + 1:
            await session.commit()
            raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
        old_email = user.email
        challenge_id, proven_hmac = ch.id, ch.code_hmac
        user_id = user.id
        try:
            family_ids = await ev.clear_pending_elevations(session, user.id)
            # Sealed emergency grants name this login's address; they need new keys now.
            from app.services.breakglass import mark_creator_grants_for_rekey

            await mark_creator_grants_for_rekey(session, user.id)
            await mark_owner_escrow_stale(session, user.id)
            user.email = ch.email
            if rebind is not None:
                apply_email_rebind(user, rebind)
            user.email_verified_at = now
            await reset_hold.cancel_hold(
                session, user.id, reason=reset_hold.CANCELLED_BY_EMAIL_CHANGE
            )
            rescue_token = await issue_rescue_link(
                session, user, "email_change", restore_email=old_email
            )
            if get_settings().session_mode == "enforce":
                # Retire every chain and retry envelope, with the one version bump.
                await core.revoke_user_sessions_locked(
                    session, user=user, now=now, reason="email_change"
                )
            else:
                user.token_version += 1
            await revoke_all_for_user(
                session, user.id, principal=Principal.user(str(user.id)), reason="email change"
            )
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=str(user.id),
                action=AuditAction.email_change,
                reason="email changed (verified)",
            )
            await session.commit()
        except IntegrityError:
            await _consume_after_rollback(session, challenge_id, proven_hmac, user_id=user_id)
            raise HTTPException(status.HTTP_400_BAD_REQUEST, _EMAIL_UNAVAILABLE) from None
        await invalidate_auth_links(redis, email=link_email, credential_epoch=link_epoch)
        _spawn_email_changed_notices(old_email, user.email, user.id, rescue_token)
        for family_id in family_ids:
            await publish_change(redis, family_id, "memberships")
        await publish_user_change(redis, user.id, "profile")
        return "change"
    if ch.email.lower() != user.email.lower():
        await session.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
    user.email_verified_at = now
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.email_verify,
        reason="email verified",
    )
    family_ids = list(
        await session.scalars(select(Membership.family_id).where(Membership.user_id == user.id))
    )
    await session.commit()
    await invalidate_auth_links(redis, email=link_email, credential_epoch=link_epoch)
    for family_id in family_ids:
        await publish_change(redis, family_id, "memberships")
    await publish_user_change(redis, user.id, "profile")
    return "verify"


async def _freeze_email_user(session: AsyncSession, current: CurrentUser) -> User:
    try:
        await lock_user_inbound_families(session, current.user_id)
    except LookupError:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "session expired, sign in again"
        ) from None
    return await lock_credential_user(session, current.user_id, token_version=current.token_version)


@router.post(
    "/email/verify", response_model=VerificationSentOut, status_code=status.HTTP_202_ACCEPTED
)
async def start_email_verify(
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> VerificationSentOut:
    """Send a code to the CURRENT address so it can be marked verified (accounts created
    while verification was off)."""
    _require_enabled()
    async with auth_store_transaction():
        await admit_request(
            redis, request, "email_verify", email=current.user.email, current=current
        )
        reservation = await reserve_auth_email(
            MailIntent("verification", current.user.email, str(uuid4()), current.user_id),
            redis=redis,
        )
    user = await _freeze_email_user(session, current)
    if user.email_verified_at is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "already_verified", "message": "Your email address is already verified."},
        )
    issued = await ev.issue_challenge(
        session,
        purpose=ev.ChallengePurpose.verify,
        reservation=reservation,
        email=user.email,
        user_id=current.user_id,
    )
    await session.commit()
    ev.spawn_code_mail(issued)
    return VerificationSentOut()


@router.post("/email/confirm", status_code=status.HTTP_204_NO_CONTENT)
async def confirm_email(
    req: ConfirmEmailRequest,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> None:
    """Apply the user's pending change (204, then every session signs in again) or verify
    (204, session kept) with the mailed code."""
    _require_enabled()
    await admit_request(redis, request, "email_confirm", current=current)
    user = await _freeze_email_user(session, current)
    ch = await ev.pending_for_user(session, current.user_id)
    if ch is None or not ev.check_code(ch, req.code):
        await session.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
    await _apply_user_challenge(session, user, ch, redis)


@router.post(
    "/email/resend", response_model=VerificationSentOut, status_code=status.HTTP_202_ACCEPTED
)
async def resend_email_code(
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> VerificationSentOut:
    _require_enabled()
    async with auth_store_transaction():
        await admit_request(redis, request, "email_resend", current=current)
        # Discover recipient without locks. Recheck the exact pending challenge after freeze.
        pending = await session.scalar(
            select(EmailChallenge)
            .where(EmailChallenge.user_id == current.user_id, EmailChallenge.consumed_at.is_(None))
            .order_by(EmailChallenge.created_at.desc())
            .limit(1)
        )
        if pending is None or not ev.is_resendable(pending):
            return VerificationSentOut()
        before = (pending.id, pending.email, pending.link_hash)
        await auth_recipient_admit(redis, purpose="email_resend", email=pending.email)
        reservation = await reserve_auth_email(
            MailIntent("verification", pending.email, str(uuid4()), current.user_id), redis=redis
        )
    await _freeze_email_user(session, current)
    ch = await ev.pending_for_user(session, current.user_id)
    if ch is not None and ev.is_resendable(ch):
        if (ch.id, ch.email, ch.link_hash) != before:
            raise HTTPException(409, "Your verification changed. Please try again.")
        issued = ev.rotate_challenge(ch, reservation)
        await session.commit()
        if ch.purpose == ev.ChallengePurpose.change.value:
            await _spawn_change_mail(session, issued)
        else:
            ev.spawn_code_mail(issued)
    return VerificationSentOut()


@router.post(
    "/email/verify-link",
    status_code=410,
    response_model=None,
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
@router.post(
    "/email/verify-link/",
    status_code=410,
    response_model=None,
    responses=RETIRED_RESPONSES,
    deprecated=True,
)
async def verify_link() -> JSONResponse:
    """The retired raw-token verification; use POST /capabilities/verify_email/confirm.
    The body is never read."""
    return legacy_link_retired()


async def verify_email_link_action(
    session: AsyncSession,
    request: Request,
    response: Response,
    redis: Any,
    ch: EmailChallenge | None,
    *,
    link_hash: str,
    password: str | None,
) -> EmailLinkResult | NativeSignupLinkOut | BrowserSignupLinkOut | EmailNonIssuingOut:
    """Apply a discovered signup/change/verify link challenge. Shared by the raw-token POST
    and the capability handle; the CURRENT link hash is re-read under the final locks and the
    challenge is consumed only in the successful transaction."""
    if ch is None or ch.purpose not in {"signup", "change", "verify"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
    if ch.purpose == ev.ChallengePurpose.signup.value:
        if not password:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, _PASSWORD_REQUIRED)
        email = ch.email
        revision, verified, prepared = await _prepare_signup(session, ch, password)
        with prepared:
            await acquire_family_crypto_lock(session, prepared.family_id, blocking=True)
            ch = await ev.challenge_for_link_hash(session, link_hash)
            if ch is None or _signup_revision(ch) != revision:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
            reg = await _complete_signup(
                session,
                request,
                ch,
                password,
                prepared=prepared,
                password_verified=verified,
                response=response,
            )
        if isinstance(reg, NativeRegisterResponse):
            return NativeSignupLinkOut(email=email, **reg.model_dump())
        if isinstance(reg, BrowserRegisterResponse):
            return BrowserSignupLinkOut(email=email, **reg.model_dump())
        return EmailLinkResult(purpose="signup", email=email, **reg.model_dump())
    user_id = ch.user_id
    if user_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
    try:
        await lock_user_inbound_families(session, user_id)
        user = await lock_credential_user(session, user_id)
    except (LookupError, HTTPException):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID) from None
    ch = await ev.challenge_for_link_hash(session, link_hash)
    if ch is None or ch.user_id != user_id or user.is_demo:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_INVALID)
    purpose = await _apply_user_challenge(session, user, ch, redis)
    if get_settings().session_mode == "enforce":
        return EmailNonIssuingOut(purpose=purpose, email=user.email)
    return EmailLinkResult(purpose=purpose, email=user.email)
