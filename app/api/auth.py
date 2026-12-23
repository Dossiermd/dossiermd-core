"""Registration, login, and token refresh."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import Annotated, Any, Literal, cast
from uuid import uuid4

import jwt
from fastapi import (
    APIRouter,
    Body,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.browser_sessions import browser_logout, browser_refresh, patient_refresh_guard
from app.api.erasure_errors import shared_choice_http_error
from app.api.legacy_capabilities import (
    RETIRED_RESPONSES,
    legacy_link_retired_error,
    reject_legacy_body_authority,
)
from app.audit.log import audit_subject_key, record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_dispatcher,
    get_redis,
    get_redis_degraded,
    get_signed_device,
    recheck_current_session,
    refresh_current_user,
    session_refused,
)
from app.extensions import demo_user_resolver, signup_country_refusal
from app.models.audit import ActorType, AuditAction
from app.models.auth_session import (
    AuthSession,
    BrowserAuthContext,
    LegacyRefreshExchange,
    RefreshCredential,
)
from app.models.device import UserDevice
from app.models.email_challenge import EmailChallenge
from app.models.family import FamilyMember, Invitation, InvitationStatus, Membership, Role
from app.models.family_key import FamilyKey
from app.models.passkey import WebauthnCredential
from app.models.password_reset_hold import PasswordResetHold
from app.models.schedule import Notification
from app.models.user import User
from app.realtime import publish_change, publish_user_change
from app.schemas import (
    AccountAcceptanceRequest,
    AccountPolicyOut,
    AccountRescueOut,
    AccountRescueRequest,
    AttemptGrantOut,
    ChangeEmailRequest,
    ChangeEmailStartOut,
    ChangePasswordRequest,
    CloseAccountConflictOut,
    CloseAccountErrorOut,
    CloseAccountRequest,
    CloseAccountResponse,
    CloseAccountValidationErrorOut,
    CountryAvailabilityCheckOut,
    CountryCode,
    InvitationAcceptedOut,
    InvitationGraduatedOut,
    InvitationProofSentOut,
    InvitationVerifiedOut,
    InvitationVerifyRequest,
    LoginRequest,
    LoginResult,
    OwnerProofRequest,
    PasswordPolicyErrorOut,
    PasswordResetHeldOut,
    RecoverAccountRequest,
    RecoveryCodesReplacedError,
    RefreshRequest,
    RegisterAndAcceptRequest,
    RegisterAndGraduateRequest,
    RegisterRequest,
    RegisterResponse,
    RequestResetRequest,
    ResetHoldCancelRequest,
    ResetPasswordRequest,
    SigninLinkExchangeRequest,
    SigninLinkRequest,
    TokenPair,
    TwoFACodeRequest,
    TwoFADisableResponse,
    TwoFAEnableRequest,
    TwoFAEnableResponse,
    TwoFARecoveryAcknowledgeRequest,
    TwoFASetupRequest,
    TwoFASetupResponse,
    TwoFAStatus,
    TwoFAVerifyRequest,
    VerificationSentOut,
)
from app.schemas.recent_auth import (
    STEP_UP_RESPONSES,
    StepUpOut,
    StepUpPasskeyBeginOut,
    StepUpPasskeyBeginRequest,
    StepUpRequest,
)
from app.schemas.sessions import (
    SESSION_ERROR_RESPONSES,
    BrowserInvitationAcceptedOut,
    BrowserInvitationGraduatedOut,
    BrowserLogoutRequest,
    BrowserRefreshRequest,
    BrowserRegisterResponse,
    BrowserSessionOut,
    NativeInvitationAcceptedOut,
    NativeInvitationGraduatedOut,
    NativeLogoutRequest,
    NativeRefreshRequest,
    NativeRegisterResponse,
    NativeSessionOut,
    PasskeyFactorBeginRequest,
    PasskeyFactorChallengeOut,
    PasskeyFactorCompleteRequest,
    PasskeyFactorOptionsOut,
    SessionInvitationVerifiedOut,
    SessionOut,
    TwofaChallengeOut,
)
from app.security import recovery
from app.security import recovery as recovery_lib
from app.security import totp as totp_lib
from app.security.boundary import prepared_recovery_wrap
from app.security.browser_transport import (
    context_epoch,
    context_secret,
    patient_issuer_guard,
    patient_replacement_guard,
    select_session_transport,
    serialize_session,
    session_error,
)
from app.security.kms import KMSBusy, get_kms, is_integrity_failure
from app.security.locks import acquire_family_crypto_lock
from app.security.password_policy import PASSWORD_POLICY_VERSION
from app.security.passwords import (
    hash_password,
    hash_password_async,
    needs_rehash,
    verify_password,
    verify_password_async,
)
from app.security.principal import Principal
from app.security.tokens import TokenBindings, create_token, decode_token
from app.services import auth_links, legacy_sessions, passkeys, password_reset, security_alerts
from app.services import capabilities as caps
from app.services import email_verification as ev
from app.services import invitation_proof as ip
from app.services import password_reset_hold as reset_hold
from app.services import ratelimit as admission
from app.services import sessions as core
from app.services.account_acceptance import (
    UNDERAGE_SIGNUP_MESSAGE,
    current_account_policy,
    record_account_acceptance,
    require_adult_account,
    require_open_signup,
    validate_account_acceptance,
)
from app.services.account_rescue import (
    email_reserved,
    issue_rescue_link,
    redeem_rescue_link,
    rescue_url,
)
from app.services.api_key import lock_credential_user, revoke_all_for_user
from app.services.cost_admission import family_kdf_engine, run_kdf
from app.services.device_hold import require_settled_device
from app.services.email import (
    MailIntent,
    MailReservation,
    reserve_email,
    send_email,
    spawn_email,
)
from app.services.erasure.cut import (
    MembershipChangedError,
    NewOwnerRequiredError,
    SharedChoiceError,
    cut_person,
    has_active_successor,
    validate_shared_choice,
    validate_successor,
)
from app.services.erasure.login import LoginErasurePendingError, erase_login
from app.services.factors import (
    FACTOR_CHANGED,
    RECOVERY_USED,
    FactorProof,
    FactorSource,
    check_factor,
    clear_factor,
    consume_factor,
    pending_live,
)
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.invitations import (
    apply_acceptance,
    get_valid_invitation_by_hash,
)
from app.services.members import get_member
from app.services.moveout import (
    MoveOutError,
    PreparedMoveOut,
    dispatch_move_out_scans,
    move_out_member,
    prepare_move_out,
    validate_move_out_source,
)
from app.services.passkeys import (
    VerifiedStepUpPasskey,
    passkey_is_only_factor,
    revoke_all_passkeys,
)
from app.services.password_screening import check_new_password, screen_new_password
from app.services.ratelimit import (
    _REDIS_TIMEOUT_S,
    AuthPurpose,
    AuthReservation,
    StoreBudget,
    _twofa_unavailable,
    auth_account_admit,
    auth_account_key,
    auth_admit,
    auth_enrollment_start,
    auth_factor_alert,
    auth_finish,
    auth_key,
    auth_mail_cooldown,
    auth_recipient_admit,
    auth_store_transaction,
    client_identity,
    identity_ip_line,
    invitation_attempt_limit,
    network_guess_admit,
    network_rate_limit,
    require_auth_admission,
    security_store_unavailable,
)
from app.services.retry_errors import (
    AUTH_RESPONSES,
    SECURITY_HOLD_RESPONSES,
    SecurityHoldError,
)
from app.services.secops import SignalKind, emit
from app.services.secops.response import unusable_password_hash
from app.services.sharing import revoke_shares_by_user
from app.services.units import create_unit, has_surviving_owner
from app.tasks import TaskDispatcher, wake_erasure_safely

logger = logging.getLogger("dossiermd.auth")


async def _send_signin_email(
    to: str, *, label: str, ip_line: str, when: str, secure_url: str, user_id: object | None = None
) -> None:
    """Best-effort new-device sign-in alert emailed to the account holder."""
    try:
        await send_email(
            MailIntent("security", to, str(uuid4()), user_id, None),
            subject="New sign-in to DossierMD",
            text=(
                f"Your DossierMD account was just signed in from a device we haven't seen "
                f"before.\n\nTime: {when}\nDevice: {label}\n{ip_line}\n\n"
                f"If this was you, no action is needed.\n\n"
                f"If this wasn't you, secure your account: {secure_url}"
            ),
        )
    except Exception:  # noqa: BLE001 - sign-in notifications must never block login
        logger.warning("mail purpose=security outcome=failed")


# Strong refs for fire-and-forget alert emails, so the tasks aren't GC'd mid-send.
_BG_EMAIL_TASKS: set[asyncio.Task] = set()


def _spawn_signin_email(
    user: User, request: Request, device: UserDevice | None, rescue_token: str
) -> None:
    """Send the new-device alert WITHOUT holding up the login response (SMTP can take
    seconds; the send is best-effort either way). Request-derived values are captured
    here, before the request context ends."""
    task = asyncio.get_running_loop().create_task(
        _send_signin_email(
            user.email,
            user_id=user.id,
            label=device.label if device is not None else "an unrecognised device",
            ip_line=identity_ip_line(client_identity(request)),
            when=datetime.now(tz=UTC).strftime("%Y-%m-%d %H:%M UTC"),
            secure_url=rescue_url(rescue_token),
        )
    )
    _BG_EMAIL_TASKS.add(task)
    task.add_done_callback(_BG_EMAIL_TASKS.discard)


async def _finalize_signin(
    session: AsyncSession, redis, request: Request, user: User
) -> UserDevice | None:
    """Shared tail of every interactive sign-in (password, 2FA verify, passkey):
    upsert the calling device, audit the login, alert when the device is new (or no
    device id was sent — absence must not dodge the alert), then commit and publish.
    Demo sessions never reach here (/auth/demo-session mints tokens directly).

    Returns the device row so the caller mints tokens carrying its ``did`` claim."""
    if not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")
    device, is_new, unfamiliar = await security_alerts.resolve_signin_device(
        session,
        user,
        device_id=request.headers.get("x-device-id", ""),
        device_name=request.headers.get("x-device-name", ""),
        platform=request.headers.get("x-client", ""),
        user_agent=request.headers.get("user-agent", ""),
        identity=client_identity(request),
    )
    if device is None:
        device = await security_alerts.unknown_device(session, user)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.login,
        resource=f"device:{device.id}" if device is not None else None,
        reason="new device" if is_new else None,
    )
    family_id = None
    rescue_token = None
    if is_new:
        family_id = await security_alerts.notify_new_device_login(session, user, device)
        rescue_token = await issue_rescue_link(session, user, "new_device")
    await session.commit()
    emit(
        SignalKind.LOGIN_SUCCESS,
        request=request,
        user_id=user.id,
        attrs={"new_device": int(unfamiliar)},
    )
    if family_id is not None:
        with contextlib.suppress(Exception):  # realtime is best-effort, never breaks login
            await publish_change(redis, family_id, "notifications")
    if rescue_token is not None:
        _spawn_signin_email(user, request, device, rescue_token)
    return device


def _emit_first_session(request: Request, user_id: uuid.UUID) -> None:
    """The sign-up device, so never new. Without this row the first network reads as first seen
    to every rule that asks, on the account's second device. Call it after the commit.

    Untagged: anyone can register from a listed network, and `ato.threat_network_login` means an
    existing account was reached from one."""
    emit(
        SignalKind.LOGIN_SUCCESS,
        request=request,
        user_id=user_id,
        attrs={"new_device": 0},
        threat_match=False,
    )


async def _signin_result(
    session: AsyncSession,
    redis,
    request: Request,
    user: User,
    response: Response | None = None,
    *,
    password_path: bool = False,
) -> (
    LoginResult
    | TwofaChallengeOut
    | PasskeyFactorChallengeOut
    | NativeSessionOut
    | BrowserSessionOut
):
    """Password and passkey sign-in share the enrolled-factor gate and session tail. On the
    password path a passkey with no TOTP is the enrolled factor; a passkey sign-in has just
    proved it, so that path never takes this branch."""
    if password_path and await passkey_is_only_factor(session, user):
        await session.commit()  # persist a rehash
        return PasskeyFactorChallengeOut(challenge=_passkey_factor_challenge(user))
    if user.totp_enabled:
        await session.commit()  # persist a rehash or the passkey's signature counter
        challenge = create_token(
            str(user.id), "twofa", token_version=user.token_version, jti=uuid.uuid4().hex
        )
        # Enforce: before second-factor completion, a challenge only, never a session.
        if _enforced():
            return TwofaChallengeOut(challenge=challenge)
        return LoginResult(totp_required=True, challenge=challenge)
    if _enforced():
        snapshot = (user.id, user.token_version, user.password_hash, user.totp_secret)
        # Persist a rehash or the passkey's counter, releasing every lock, so finalization
        # takes context → account → device → session in the shared order.
        await session.commit()
        async with _session_refusals(session):
            context = await _signin_context(session, request, purpose="signin")
            locked = await lock_credential_user(session, snapshot[0], token_version=snapshot[1])
            if (
                (locked.password_hash, locked.totp_secret) != snapshot[2:]
                or locked.totp_enabled
                or locked.is_demo
                or (password_path and await passkey_is_only_factor(session, locked))
            ):
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")
            return await _enforced_signin(
                session, redis, request, cast(Response, response), locked, context
            )
    device = await _finalize_signin(session, redis, request, user)
    pair = _issue_tokens(user, device)
    return LoginResult(access_token=pair.access_token, refresh_token=pair.refresh_token)


def _passkey_factor_challenge(user: User, *, owner_attempt: bool = False) -> str:
    """Same lifetime and jti rules as the TOTP challenge; only a correct password mints it."""
    claims: dict[str, Any] = {"owner_attempt": True} if owner_attempt else {}
    return create_token(
        str(user.id),
        "passkey_factor",
        token_version=user.token_version,
        jti=uuid.uuid4().hex,
        **claims,
    )


_pw_fingerprint = reset_hold.password_fingerprint
_email_fingerprint = reset_hold.email_fingerprint


router = APIRouter(prefix="/auth", tags=["auth"], responses=AUTH_RESPONSES)
_HELD_SESSION_RESPONSES = {
    **SESSION_ERROR_RESPONSES,
    403: {
        **SESSION_ERROR_RESPONSES[403],
        "model": SESSION_ERROR_RESPONSES[403]["model"] | SecurityHoldError,
    },
}


def _issue_tokens(user: User, device: UserDevice | None = None) -> TokenPair:
    # Embed the user's token_version so a later bump (password change/reset/close)
    # invalidates these tokens — checked in get_current_user and /refresh. When the
    # sign-in resolved a device row, its id rides as ``did``: /auth/refresh rejects a
    # revoked device, which is what makes per-device sign-out effective.
    # Prepare only: enforce issuance is the rotating session core (create_session_locked).
    version = user.token_version
    bindings = (
        TokenBindings(device_id=device.id, device_epoch=device.auth_epoch)
        if device is not None
        else None
    )
    return TokenPair(
        access_token=create_token(str(user.id), "access", token_version=version, bindings=bindings),
        refresh_token=create_token(
            str(user.id), "refresh", token_version=version, bindings=bindings
        ),
    )


def _enforced() -> bool:
    return get_settings().session_mode == "enforce"


def _refusal_error(refusal: core.SessionRefusal) -> HTTPException:
    failure = refusal.failure
    return session_error(failure.status, failure.code, failure.retry_after)


@contextlib.asynccontextmanager
async def _session_refusals(session: AsyncSession):
    """Render a locked composition step's refusal only after its transaction rolls back."""
    try:
        yield
    except core.SessionRefusal as refusal:
        with contextlib.suppress(Exception):
            await session.rollback()
        raise _refusal_error(refusal) from None


async def _signin_context(
    session: AsyncSession, request: Request, *, purpose: Literal["signin", "replace"]
) -> BrowserAuthContext | None:
    """Browser issuance locks this tab's context BEFORE the account (context → account →
    device → session → credential); native has none. Raises SessionRefusal."""
    if request.headers.get("x-session-transport", "native") != "browser":
        return None
    secret = context_secret(request, realm="user")
    epoch = context_epoch(request)
    if secret is None or core._decode_random(secret) is None:
        raise core.SessionRefusal(409, "auth_context_superseded")
    context_id = await session.scalar(
        select(BrowserAuthContext.id).where(
            BrowserAuthContext.secret_hash == core.hash_browser_secret(secret, "user")
        )
    )
    if context_id is None:
        raise core.SessionRefusal(409, "auth_context_superseded")
    return await core.lock_session_context(
        session,
        browser=core.BrowserBinding(context_id, epoch, secret),
        realm="user",
        purpose=purpose,
        now=datetime.now(UTC),
    )


async def _issue_session(
    session: AsyncSession,
    request: Request,
    response: Response,
    *,
    user: User,
    context: BrowserAuthContext | None,
    device: UserDevice | None,
    replaces: uuid.UUID | None = None,
    change_id: str | None = None,
) -> tuple[NativeSessionOut | BrowserSessionOut, uuid.UUID]:
    """Enforce tail of every patient issuer. The caller holds its family → context →
    account locks and has staged its own writes (account, audit, device, proof). Create
    the session, commit ONCE, then mint access from the committed row and serialize.
    Nothing credential-bearing leaves before that commit; any failure rolls all of it back.
    Returns the response and the session's device (absent installs get a fresh one)."""
    now = datetime.now(UTC)
    result = await core.create_session_locked(
        session,
        principal=user,
        device_id=device.id if device is not None else None,
        context=context,
        policy=core.session_policy(get_settings(), "user"),
        now=now,
    )
    if replaces is not None and change_id is not None:
        await core.record_change_locked(
            session, replaced_id=replaces, change_id=change_id, result=result
        )
    try:
        await session.commit()
    except (OperationalError, InterfaceError, PoolTimeoutError, OSError, TimeoutError):
        with contextlib.suppress(Exception):
            await session.rollback()
        raise session_error(503, "session_unavailable", 5) from None
    row = cast(
        AuthSession, await session.get(AuthSession, result.session_id, populate_existing=True)
    )
    access = core.access_for_session(row, now=now)
    device_id = cast(uuid.UUID, row.device_id)
    # End the read without expiring the caller's committed objects (a rollback would,
    # and post-commit work such as the graduation hand-off still reads them).
    await session.commit()
    out = serialize_session(
        request, response, result=result, access_token=access, realm="user", now=now
    )
    return out, device_id


async def _after_new_device(
    session: AsyncSession,
    redis: Any,
    request: Request,
    user_id: uuid.UUID,
    device_id: uuid.UUID,
    rescue_token: str,
) -> None:
    """Post-commit, outside every authority lock: the family-scoped bell row (its family FK
    must never be taken under account/device/session locks), the hint and the mail."""
    user = await session.get(User, user_id, populate_existing=True)
    device = await session.get(UserDevice, device_id, populate_existing=True)
    if user is None:
        return
    family_id = None
    try:
        family_id = await security_alerts.notify_new_device_login(session, user, device)
        await session.commit()
    except Exception:  # noqa: BLE001 - the alert never undoes the committed sign-in
        with contextlib.suppress(Exception):
            await session.rollback()
        family_id = None
    if family_id is not None:
        with contextlib.suppress(Exception):  # realtime is best-effort, never breaks login
            await publish_change(redis, family_id, "notifications")
    _spawn_signin_email(user, request, device, rescue_token)


async def _enforced_signin(
    session: AsyncSession,
    redis: Any,
    request: Request,
    response: Response,
    user: User,
    context: BrowserAuthContext | None,
) -> NativeSessionOut | BrowserSessionOut:
    """Interactive sign-in (password, factor, passkey) under context → account locks."""
    if not user.is_active or user.is_demo:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")
    device, is_new, unfamiliar = await security_alerts.resolve_signin_device(
        session,
        user,
        device_id=request.headers.get("x-device-id", ""),
        device_name=request.headers.get("x-device-name", ""),
        platform=request.headers.get("x-client", ""),
        user_agent=request.headers.get("user-agent", ""),
        identity=client_identity(request),
    )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.login,
        resource=f"device:{device.id}" if device is not None else None,
        reason="new device" if is_new else None,
    )
    user_id = user.id
    # The link row commits with the sign-in; the mail that carries it goes after.
    rescue_token = await issue_rescue_link(session, user, "new_device") if is_new else None
    out, device_id = await _issue_session(
        session, request, response, user=user, context=context, device=device
    )
    emit(
        SignalKind.LOGIN_SUCCESS,
        request=request,
        user_id=user_id,
        attrs={"new_device": int(unfamiliar)},
    )
    if rescue_token is not None:
        await _after_new_device(session, redis, request, user_id, device_id, rescue_token)
    return out


async def _enc_totp(secret: str, user_id: uuid.UUID) -> str:
    """KMS-wrap the TOTP secret under the master key (AAD-bound to the user), base64 for storage.

    Async because a REMOTE KMS is a network round trip — a sync call here would block
    the event loop for every other request on the worker while 2FA is enrolled or verified."""
    wrapped = await get_kms().wrap_async(secret.encode(), aad=f"totp:{user_id}".encode())
    return base64.b64encode(wrapped).decode()


async def _dec_totp_or_cancel(
    redis: Any, reservation: AuthReservation, stored: str, user_id: uuid.UUID
) -> str:
    """``_dec_totp`` inside an admitted factor ceremony. A key-service refusal is no
    attempt at all: cancel the pending lease so a retry after the wait never counts toward the
    ceremony's cap, then let the 503 + Retry-After propagate."""
    try:
        return await _dec_totp(stored, user_id)
    except KMSBusy:
        await auth_finish(redis, reservation, outcome="cancelled")
        raise


async def _dec_totp(stored: str, user_id: uuid.UUID) -> str:
    """Decrypt a stored TOTP secret; tolerate legacy plaintext (pre-encryption enrolments).

    ONLY a value that is not base64, or an envelope the key service authenticated and
    refused (``is_integrity_failure``: InvalidTag / its 400 on unwrap), is legacy plaintext.
    A busy, unreachable or misconfigured key service propagates: returning the ciphertext as
    the "secret" turned an outage into an incorrect-factor 401 and a spent attempt."""
    try:
        raw = base64.b64decode(stored, validate=True)
    except (binascii.Error, ValueError):
        return stored
    try:
        return (await get_kms().unwrap_async(raw, aad=f"totp:{user_id}".encode())).decode()
    except Exception as exc:
        if is_integrity_failure(exc):
            return stored
        raise


@dataclass(frozen=True)
class VerifiedReauth:
    user_id: uuid.UUID
    token_version: int
    password_hash: str
    factor_enabled: bool
    factor_secret: str | None
    recovery_hash: str | None = None
    mail_reservation: MailReservation | None = None
    completion_deadline: float | None = None
    credential_epoch: str | None = None
    owner_reservation: AuthReservation | None = None
    factor_proof: FactorProof | None = field(default=None, repr=False)
    passkey: VerifiedStepUpPasskey | None = field(default=None, repr=False)
    # An OPAQUE account's password_hash never changes, so its credential is the record and
    # its version. None (a proof built before these were captured) skips that comparison.
    opaque_record: bytes | None = field(default=None, repr=False)
    opaque_cred_version: int | None = None


# The factor of a passkey-only account, asked for like a TOTP code.
PASSKEY_REQUIRED = {"code": "passkey_required", "message": "Use your passkey to confirm it's you."}


@dataclass(frozen=True)
class ReauthPasskey:
    """An assertion from ``/auth/step-up/passkey/begin`` with purpose ``reauth``."""

    handle: str
    credential: dict[str, Any] = field(repr=False)


def reauth_passkey(req: Any) -> ReauthPasskey | None:
    handle = getattr(req, "passkey_handle", None)
    credential = getattr(req, "passkey_assertion", None)
    if handle is None or credential is None:
        return None
    return ReauthPasskey(handle, credential)


# A zero-knowledge account has no password the server could check: it proves the current
# credential with the KE3 of a ceremony from ``POST /auth/opaque/reauth/start``.
OPAQUE_PROOF_REQUIRED = {
    "code": "opaque_proof_required",
    "message": "Confirm your password to continue.",
}
OPAQUE_REBIND_REQUIRED = {
    "code": "opaque_rebind_required",
    "message": "Update the app to change the email of this account.",
}


@dataclass(frozen=True)
class ReauthOpaque:
    """The ``opaque_ceremony_id`` + ``opaque_ke3`` pair riding a re-auth body."""

    ceremony_id: str
    ke3: str = field(repr=False)


def reauth_opaque(req: Any) -> ReauthOpaque | None:
    ceremony_id = getattr(req, "opaque_ceremony_id", None)
    ke3 = getattr(req, "opaque_ke3", None)
    if ceremony_id is None or ke3 is None:
        return None
    return ReauthOpaque(ceremony_id, ke3)


async def spend_reauth_passkey(session: AsyncSession, user_id: uuid.UUID, proof: Any) -> None:
    """Under the mutation's account lock: the passkey that proved it is unchanged, and its
    signature counter moves, exactly as ``POST /auth/step-up`` does."""
    used = getattr(proof, "passkey", None)
    if used is None:
        return
    credential = await session.scalar(
        select(WebauthnCredential)
        .where(WebauthnCredential.id == used.credential_id, WebauthnCredential.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if credential is None or (credential.public_key, credential.sign_count) != (
        used.public_key,
        used.previous_sign_count,
    ):
        raise HTTPException(409, "Your sign-in settings changed. Please try again.")
    credential.sign_count = used.new_sign_count
    credential.last_used_at = datetime.now(UTC)


async def recheck_reauth(
    session: AsyncSession, user: User, proof: VerifiedReauth, *, now: datetime | None = None
) -> None:
    """Recheck the preflight under the mutation's family → credential locks, then spend its
    factor proof once with the mutation (``factors.consume_factor``)."""
    if (
        proof.credential_epoch is not None
        and auth_links.auth_credential_epoch(user) != proof.credential_epoch
    ):
        raise auth_links.unavailable()
    if not user.is_active or (
        user.id,
        user.token_version,
        user.password_hash,
        user.totp_enabled,
        user.totp_secret,
    ) != (
        proof.user_id,
        proof.token_version,
        proof.password_hash,
        proof.factor_enabled,
        proof.factor_secret,
    ):
        raise HTTPException(409, "Your sign-in settings changed. Please try again.")
    if proof.opaque_cred_version is not None and (
        user.opaque_record,
        user.opaque_cred_version,
    ) != (proof.opaque_record, proof.opaque_cred_version):
        raise HTTPException(409, "Your sign-in settings changed. Please try again.")
    if proof.factor_proof is not None:
        await consume_factor(
            session, user=user, proof=proof.factor_proof, now=now or datetime.now(UTC)
        )
    elif proof.recovery_hash is not None:
        # An older stored ceremony carries only the hash: spend it the old way.
        hashes = json.loads(user.totp_recovery or "[]")
        if proof.recovery_hash not in hashes:
            raise HTTPException(400, "That recovery code has already been used. Try another code.")
        hashes.remove(proof.recovery_hash)
        user.totp_recovery = json.dumps(hashes)
    await spend_reauth_passkey(session, user.id, proof)


async def recheck_owner_session(
    session: AsyncSession, current: CurrentUser, proof: VerifiedReauth
) -> None:
    if proof.credential_epoch is None:
        return
    await auth_links.recheck_owner_session(session, current)


def kdf_family_options(session: AsyncSession, family_id: uuid.UUID | None) -> dict[str, Any]:
    # SQLite is process-only test execution; only PG can claim a cross-process lease.
    engine = family_kdf_engine(session)
    if family_id is not None and engine is not None:
        return {"family_id": family_id, "family_engine": engine}
    return {}


async def admit_authenticated(
    redis: Any,
    current: CurrentUser,
    request: Request,
    purpose: AuthPurpose,
    *,
    enrollment: bool = False,
    owner_proof: OwnerProofRequest | None = None,
) -> AuthReservation:
    async with auth_store_transaction():
        if owner_proof is not None and owner_proof.attempt_grant is not None:
            await admission._admit_global(redis)
            owner = await auth_links.claim_attempt_grant(
                redis,
                grant=owner_proof.attempt_grant,
                nonce=owner_proof.preauth_nonce,
                user=current.user,
                stage="reauth",
                purpose=purpose,
                session_key=auth_links.owner_session_key(
                    current, request.headers.get("authorization", "")
                ),
            )
            if enrollment:
                await auth_enrollment_start(redis, account_key=auth_account_key(current.user.email))
            return owner.reservation
        # The access token was validated by get_current_user, including its epoch/device.
        session_identity = (
            f"{current.user_id}:{current.token_version}:{current.device_id}"
            if current.device_id
            else request.headers.get("authorization", "").partition(" ")[2]
        )
        reservation = require_auth_admission(
            await auth_admit(
                redis,
                purpose=purpose,
                identity=client_identity(request),
                account_key=auth_account_key(current.user.email),
                session_key=auth_key("access-session", session_identity),
            )
        )
        if enrollment:
            await auth_enrollment_start(redis, account_key=auth_account_key(current.user.email))
        return reservation


async def verify_reauth(
    redis: Any,
    user: User,
    password: str | None,
    factor_code: str | None,
    *,
    reservation: AuthReservation,
    require_password: bool = True,
    refusal_status: int = 400,
    require_factor: bool | None = None,
    enrollment: bool = False,
    family_id: uuid.UUID | None = None,
    family_engine: AsyncEngine | None = None,
    mail_intent: MailIntent | None = None,
    factor_source: FactorSource = "enabled",
    opaque: ReauthOpaque | None = None,
) -> VerifiedReauth:
    """Read-only verification; confirmed completion precedes every mutation lock.

    ``factor_source="pending"`` checks the code against an unexpired pending setup (initial
    enable) instead of the enabled factor; recovery codes never prove a pending one.

    On a zero-knowledge account the password requirement is met by ``opaque`` (never by
    ``password``, which no server-side hash can check). Its start already charged the
    account's failure budget for this ceremony: a bad proof adds no second failure, and a
    good one clears the ledger as a completed sign-in does."""
    opaque_account = user.opaque_record is not None
    factor_needed = user.totp_enabled if require_factor is None else require_factor
    if reservation.protected and user.totp_enabled:
        factor_needed = True
    now = datetime.now(UTC)
    source_secret = (
        user.totp_secret
        if factor_source == "enabled"
        else (user.totp_pending_secret if pending_live(user, now) else None)
    )
    if require_factor and not source_secret:
        if not await auth_finish(redis, reservation, outcome="cancelled"):
            raise security_store_unavailable()
        raise HTTPException(400, "start setup first")
    proof = VerifiedReauth(
        user.id,
        user.token_version,
        user.password_hash,
        user.totp_enabled,
        user.totp_secret,
        opaque_record=user.opaque_record,
        opaque_cred_version=user.opaque_cred_version,
    )
    if require_password and opaque_account and opaque is None:
        if not await auth_finish(redis, reservation, outcome="cancelled"):
            raise security_store_unavailable()
        raise HTTPException(400, OPAQUE_PROOF_REQUIRED)
    opaque_proof = opaque if require_password and opaque_account else None
    missing = (require_password and not password and opaque_proof is None) or (
        factor_needed and not factor_code
    )
    if missing:
        if not await auth_finish(redis, reservation, outcome="cancelled"):
            raise security_store_unavailable()
        raise HTTPException(
            400,
            "two-factor code is required"
            if factor_needed and not factor_code
            else "current password is required",
        )
    valid_password = True
    if opaque_proof is not None:
        from app.api.opaque_auth import check_credential_proof

        try:
            valid_password = await check_credential_proof(
                redis, user, opaque_proof.ceremony_id, opaque_proof.ke3, prefix="reauth"
            )
        except HTTPException:
            await auth_finish(redis, reservation, outcome="cancelled")
            raise
    elif require_password:
        valid_password = await verify_password_async(
            password or "", proof.password_hash, family_id=family_id, family_engine=family_engine
        )
    valid_factor, recovery_hash, factor_proof = (True, None, None)
    if valid_password and factor_needed:
        factor_proof = check_factor(
            user,
            factor_code or "",
            decrypted_secret=await _dec_totp_or_cancel(redis, reservation, source_secret, user.id)
            if source_secret
            else None,
            source=factor_source,
            now=now,
        )
        valid_factor = factor_proof is not None
        recovery_hash = factor_proof.recovery_hash if factor_proof is not None else None
    mail_reservation = None
    async with auth_store_transaction() as completion_deadline:
        if valid_password and valid_factor and mail_intent is not None:
            mail_reservation = await reserve_auth_email(mail_intent, redis=redis)
        if valid_password and valid_factor and enrollment:
            await auth_enrollment_start(redis, account_key=auth_account_key(user.email))
        outcome: Literal["failed", "passed", "complete", "cancelled"] = (
            "passed" if valid_password and valid_factor else "failed"
        )
        if opaque_proof is not None:
            if not valid_password:
                outcome = "cancelled"  # charged once, at /auth/opaque/reauth/start
            elif valid_factor and not reservation.protected:
                outcome = "complete"
        if not await auth_finish(redis, reservation, outcome=outcome):
            raise security_store_unavailable()
    if not valid_password:
        raise HTTPException(refusal_status, "current password is incorrect")
    if not valid_factor:
        raise HTTPException(refusal_status, "invalid two-factor code")
    return VerifiedReauth(
        proof.user_id,
        proof.token_version,
        proof.password_hash,
        proof.factor_enabled,
        proof.factor_secret,
        recovery_hash,
        mail_reservation,
        completion_deadline,
        reservation.credential_epoch,
        reservation if reservation.protected else None,
        factor_proof,
        opaque_record=proof.opaque_record,
        opaque_cred_version=proof.opaque_cred_version,
    )


def _is_totp_used(exc: HTTPException) -> bool:
    return isinstance(exc.detail, dict) and exc.detail.get("code") == "totp_used"


async def admit_request(
    redis: Any,
    request: Request,
    purpose: AuthPurpose,
    *,
    email: str | None = None,
    current: CurrentUser | None = None,
) -> None:
    async with auth_store_transaction():
        reservation = require_auth_admission(
            await auth_admit(
                redis,
                purpose=purpose,
                identity=client_identity(request),
                account_key=auth_account_key(current.user.email) if current else None,
            )
        )
        if email is not None:
            await auth_recipient_admit(redis, purpose=purpose, email=email)
        if not await auth_finish(redis, reservation, outcome="passed"):
            raise security_store_unavailable()


async def reserve_auth_email(intent: MailIntent, *, redis: Any) -> MailReservation:
    try:
        async with auth_store_transaction():
            if intent.purpose == "verification":
                await auth_mail_cooldown(redis, email=intent.to)
            return await reserve_email(intent)
    except HTTPException as exc:
        if exc.status_code == 503:
            raise security_store_unavailable() from None
        raise


async def prepare_reauth(
    redis: Any,
    current: CurrentUser,
    request: Request,
    session: AsyncSession,
    purpose: AuthPurpose,
    password: str | None,
    factor_code: str | None,
    *,
    family_id: uuid.UUID | None = None,
    enrollment: bool = False,
    require_password: bool = True,
    require_factor: bool | None = None,
    degraded: bool = False,
    owner_proof: OwnerProofRequest | None = None,
    factor_source: FactorSource = "enabled",
    passkey: ReauthPasskey | None = None,
    passkey_factor: bool = False,
    mail_intent: MailIntent | None = None,
) -> VerifiedReauth:
    """``passkey_factor``: on a passkey-only account a ``reauth`` assertion is required,
    as a TOTP code is on a TOTP account. A supplied ``passkey`` is verified either way and
    rides the proof for ``spend_reauth_passkey``."""
    if degraded:
        raise security_store_unavailable()
    reservation = await admit_authenticated(
        redis, current, request, purpose, owner_proof=owner_proof
    )
    if reservation.protected:
        require_password = True
        password = password or getattr(owner_proof, "current_password", None)
        factor_code = factor_code or getattr(owner_proof, "totp_code", None)
    verified_passkey = None
    if passkey is None and passkey_factor and await passkey_is_only_factor(session, current.user):
        if not await auth_finish(redis, reservation, outcome="cancelled"):
            raise security_store_unavailable()
        raise HTTPException(400, PASSKEY_REQUIRED)
    if passkey is not None:
        verified_passkey = await _verify_reauth_passkey(
            session, redis, current, request, reservation, passkey
        )
    if (
        not reservation.protected  # protection needs the password proof on every account
        and current.user.opaque_record is not None
        and verified_passkey is not None
        and reauth_opaque(owner_proof) is None
    ):
        require_password = False  # a KE3 that is sent is always checked
    family = kdf_family_options(session, family_id)
    proof = await verify_reauth(
        redis,
        current.user,
        password,
        factor_code,
        reservation=reservation,
        require_password=require_password,
        require_factor=require_factor,
        enrollment=enrollment,
        family_id=family.get("family_id"),
        family_engine=family.get("family_engine"),
        factor_source=factor_source,
        opaque=reauth_opaque(owner_proof),
        mail_intent=mail_intent,
    )
    return proof if verified_passkey is None else replace(proof, passkey=verified_passkey)


async def prepare_second_factor(
    redis: Any,
    current: CurrentUser,
    request: Request,
    session: AsyncSession,
    purpose: AuthPurpose,
    totp_code: str | None,
    passkey: ReauthPasskey | None,
) -> VerifiedReauth | None:
    """The enrolled second factor of a route whose password is proved by its own OPAQUE
    ceremony (a password change, strict mode): that KE3 proves the password, never the
    factor. A TOTP account sends its code, a passkey-only account a ``reauth`` assertion.
    None when no factor is enrolled. Spend the proof under the mutation's account lock with
    ``recheck_reauth``, before the credential it was checked against changes."""
    user = current.user
    if not user.totp_enabled and not await passkey_is_only_factor(session, user):
        return None
    reservation = await admit_authenticated(redis, current, request, purpose)
    proof = VerifiedReauth(
        user.id,
        user.token_version,
        user.password_hash,
        user.totp_enabled,
        user.totp_secret,
        credential_epoch=reservation.credential_epoch,
        opaque_record=user.opaque_record,
        opaque_cred_version=user.opaque_cred_version,
    )
    if not user.totp_enabled:
        if passkey is None:
            if not await auth_finish(redis, reservation, outcome="cancelled"):
                raise security_store_unavailable()
            raise HTTPException(400, PASSKEY_REQUIRED)
        verified = await _verify_reauth_passkey(
            session, redis, current, request, reservation, passkey
        )
        async with auth_store_transaction():
            if not await auth_finish(redis, reservation, outcome="passed"):
                raise security_store_unavailable()
        return replace(proof, passkey=verified)
    if not totp_code:
        if not await auth_finish(redis, reservation, outcome="cancelled"):
            raise security_store_unavailable()
        raise HTTPException(400, "two-factor code is required")
    factor = check_factor(
        user,
        totp_code,
        decrypted_secret=await _dec_totp_or_cancel(
            redis, reservation, user.totp_secret or "", user.id
        ),
        source="enabled",
        now=datetime.now(UTC),
    )
    async with auth_store_transaction():
        outcome: Literal["passed", "failed"] = "passed" if factor is not None else "failed"
        if not await auth_finish(redis, reservation, outcome=outcome):
            raise security_store_unavailable()
    if factor is None:
        raise HTTPException(400, "invalid two-factor code")
    return replace(proof, recovery_hash=factor.recovery_hash, factor_proof=factor)


async def _verify_reauth_passkey(
    session: AsyncSession,
    redis: Any,
    current: CurrentUser,
    request: Request,
    reservation: AuthReservation,
    passkey: ReauthPasskey,
) -> VerifiedStepUpPasskey:
    """A wrong or replayed assertion spends the reservation as a failed proof."""
    from app.services import passkeys as passkey_service

    try:
        return await passkey_service.verify_step_up(
            session,
            redis,
            current,
            request,
            None,
            "reauth",
            passkey.handle,
            json.dumps(passkey.credential),
        )
    except HTTPException as exc:
        if exc.status_code == 400:
            async with auth_store_transaction():
                if not await auth_finish(redis, reservation, outcome="failed"):
                    raise security_store_unavailable() from None
        raise


@dataclass(frozen=True)
class MutationReauthProof:
    user_id: uuid.UUID
    token_version: int
    purpose: Literal["claim_grant", "close_account"]
    password_hash: str = field(repr=False)
    totp_enabled: bool
    totp_secret: str | None = field(repr=False)
    verified_at: datetime
    recovery_hash: str | None = field(repr=False)
    credential_epoch: str | None = None
    factor_proof: FactorProof | None = field(default=None, repr=False)
    passkey: VerifiedStepUpPasskey | None = field(default=None, repr=False)
    opaque_record: bytes | None = field(default=None, repr=False)
    opaque_cred_version: int | None = None


async def prepare_mutation_reauthentication(
    session: AsyncSession,
    current: CurrentUser,
    *,
    request: Request,
    password: str | None,
    totp_code: str | None,
    purpose: Literal["claim_grant", "close_account"],
    redis: Any,
    redis_degraded: bool,
    family_id: uuid.UUID | None = None,
    owner_proof: OwnerProofRequest | None = None,
    passkey: ReauthPasskey | None = None,
) -> MutationReauthProof:
    """Request-local password/factor proof; bulk-egress receipts never authorize mutations.
    A passkey-only account sends a ``reauth`` assertion too, spent with the mutation."""
    user = current.user
    if user.id != current.user_id or user.token_version != current.token_version:
        raise session_refused("revoked", "session expired, please sign in again")
    if redis_degraded:
        raise security_store_unavailable()
    reservation = await admit_authenticated(
        redis,
        current,
        request,
        "claim_grant" if purpose == "claim_grant" else "account_close",
        owner_proof=owner_proof,
    )
    opaque_proof = reauth_opaque(owner_proof) if user.opaque_record is not None else None
    # Outside protection a passkey stands in for an unsent KE3; protection needs the proof.
    passkey_for_proof = (
        not reservation.protected
        and user.opaque_record is not None
        and passkey is not None
        and opaque_proof is None
    )
    if not password and opaque_proof is None and not passkey_for_proof:
        if not await auth_finish(redis, reservation, outcome="cancelled"):
            raise security_store_unavailable()
        raise HTTPException(
            400,
            "password_required"
            if purpose == "close_account"
            else "password_required: send your current password to confirm",
        )
    verified_passkey = None
    if passkey is None and await passkey_is_only_factor(session, user):
        if not await auth_finish(redis, reservation, outcome="cancelled"):
            raise security_store_unavailable()
        raise HTTPException(400, PASSKEY_REQUIRED)
    if passkey is not None:
        verified_passkey = await _verify_reauth_passkey(
            session, redis, current, request, reservation, passkey
        )
    verified = await verify_reauth(
        redis,
        user,
        password,
        totp_code,
        reservation=reservation,
        require_password=not passkey_for_proof,
        **kdf_family_options(session, family_id),
        opaque=opaque_proof,
    )
    return MutationReauthProof(
        verified.user_id,
        verified.token_version,
        purpose,
        verified.password_hash,
        verified.factor_enabled,
        verified.factor_secret,
        datetime.now(UTC),
        verified.recovery_hash,
        verified.credential_epoch,
        verified.factor_proof,
        verified_passkey,
        opaque_record=verified.opaque_record,
        opaque_cred_version=verified.opaque_cred_version,
    )


async def consume_mutation_reauthentication(
    user: User,
    proof: MutationReauthProof,
    *,
    session: AsyncSession,
    purpose: Literal["claim_grant", "close_account"],
    redis: Any,
    redis_degraded: bool,
) -> None:
    """Revalidate under family → credential locks; recovery consumption rolls back with writes."""
    if (
        proof.purpose != purpose
        or proof.user_id != user.id
        or proof.token_version != user.token_version
        or not user.is_active
        or proof.password_hash != user.password_hash
        or proof.totp_enabled != user.totp_enabled
        or proof.totp_secret != user.totp_secret
        or not 0 <= (datetime.now(UTC) - proof.verified_at).total_seconds() <= 300
    ):
        raise HTTPException(409, "reauthentication_required: confirm this action again")
    await recheck_reauth(
        session,
        user,
        VerifiedReauth(
            proof.user_id,
            proof.token_version,
            proof.password_hash,
            proof.totp_enabled,
            proof.totp_secret,
            proof.recovery_hash,
            credential_epoch=proof.credential_epoch,
            factor_proof=proof.factor_proof,
            passkey=proof.passkey,
            opaque_record=proof.opaque_record,
            opaque_cred_version=proof.opaque_cred_version,
        ),
    )


async def _twofa_challenge_used(redis, key: str, *, claim: bool = False, ttl: int = 300) -> bool:
    """SET NX admits one successful verifier; configured Redis outages refuse sign-in."""
    if redis is None:
        return False
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            if claim:
                return not await redis.set(key, "1", nx=True, ex=max(1, ttl))
            return bool(await redis.get(key))
    except Exception as exc:  # noqa: BLE001 — replay prevention is a second-factor control
        raise _twofa_unavailable() from exc


def _maybe_promote_superuser(user: User) -> None:
    """Promote configured operator emails to site admin (idempotent) — only for an address
    proven by a verification code. Never ``trusted_email``: with DM_EMAIL_VERIFICATION=false
    that trusts every address, so anyone could sign up as a listed address and be promoted."""
    if user.email_verified_at is None:
        return
    allow = {e.strip().lower() for e in get_settings().superuser_emails if e.strip()}
    if not user.is_superuser and user.email.lower() in allow:
        user.is_superuser = True


@router.get("/country-availability", response_model=CountryAvailabilityCheckOut)
async def country_availability_check(
    request: Request,
    country: Annotated[CountryCode, Query(description="ISO-3166 alpha-2, e.g. 'DE'.")],
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> CountryAvailabilityCheckOut:
    """Whether someone declaring ``country`` may create an account.

    Lets the signup form say so the moment a country is picked, instead of after the
    user has filled in a password and a family name. It publishes only what an operator
    has chosen to state about where the product is offered — and the answer is trivially
    enumerable anyway (249 codes), so this is not treated as a secret. Rate-limited per
    IP all the same, and deliberately NOT folded into ``/instance-info``, whose docstring
    forbids growing that response. The markets come from an extension
    (``Extension.signup_country_refusal``); with none, every country is available.
    """
    await admit_request(redis, request, "country_availability")
    refusal = await signup_country_refusal(session, country)
    return CountryAvailabilityCheckOut(country=country, available=refusal is None, message=refusal)


@router.get("/account-policy", response_model=AccountPolicyOut)
async def account_policy() -> AccountPolicyOut:
    """Public policy used by every patient account-creation form."""
    return current_account_policy()


async def _create_account(
    session: AsyncSession,
    request: Request,
    *,
    email: str,
    password_hash: str,
    display_name: str,
    family_name: str,
    country: str,
    acceptance: AccountAcceptanceRequest,
    accepted_at: datetime | None = None,
    verified: bool,
    prepared: recovery.PreparedRecoveryWrap | None = None,
    response: Response,
) -> RegisterResponse | NativeRegisterResponse | BrowserRegisterResponse:
    """Create the User, their personal unit and device, and mint the first session. Shared
    by instant signup (verification off) and every verify-first completion (code or link),
    so the two can never drift. Commits before the tokens are minted."""
    family_id = prepared.family_id if prepared else uuid4()
    async with prepared_recovery_wrap(session, family_id, prepared) as prepared:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        context = None
        if _enforced():
            # Family lock, then this tab's context, then the new account.
            async with _session_refusals(session):
                context = await _signin_context(session, request, purpose="signin")
        user = User(
            email=email,
            password_hash=password_hash,
            display_name=display_name,
            country=country,
            email_verified_at=datetime.now(UTC) if verified else None,
            date_style="auto",
            time_style="auto",
        )
        _maybe_promote_superuser(user)
        session.add(user)
        await session.flush()  # assign user.id

        # The personal unit is a family of one: it includes the user as their own
        # "self" person record (their node in the future health tree).
        _family, recovery_code = await create_unit(
            session,
            owner=user,
            name=family_name,
            is_personal=True,
            self_member_name=display_name,
            family_id=family_id,
            prepared=prepared,
        )
        await record_account_acceptance(session, user, acceptance, accepted_at=accepted_at)
        # Commit BEFORE handing out the token. get_session otherwise commits in dependency
        # teardown, leaving a brief window where the client has a valid token but the user row
        # isn't yet visible to an immediate GET /me (→ a spurious 401 / "registered then bounced
        # to login"). Committing here makes the account durable before the token is usable.
        # Seed the registering install as a KNOWN device without alerting — the user's
        # first login on the device they just signed up from is not news.
        device, _ = await security_alerts.resolve_device(
            session,
            user,
            device_id=request.headers.get("x-device-id", ""),
            device_name=request.headers.get("x-device-name", ""),
            platform=request.headers.get("x-client", ""),
            user_agent=request.headers.get("user-agent", ""),
            identity=client_identity(request),
        )
        if _enforced():
            async with _session_refusals(session):
                out, _ = await _issue_session(
                    session, request, response, user=user, context=context, device=device
                )
            _emit_first_session(request, user.id)
            return _with_recovery(out, recovery_code)
        await session.commit()
        _emit_first_session(request, user.id)
        tokens = _issue_tokens(user, device)
        return RegisterResponse(
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            recovery_code=recovery_code,
        )


_RECOVERY_MESSAGE = cast(str, RegisterResponse.model_fields["recovery_message"].default)


def _with_recovery(
    out: NativeSessionOut | BrowserSessionOut, recovery_code: str
) -> NativeRegisterResponse | BrowserRegisterResponse:
    """The first session plus the one-time recovery phrase, in the transport's envelope."""
    envelope = (
        BrowserRegisterResponse if isinstance(out, BrowserSessionOut) else NativeRegisterResponse
    )
    return envelope(
        **out.model_dump(), recovery_code=recovery_code, recovery_message=_RECOVERY_MESSAGE
    )


type _InvitationSessionOut = (
    NativeInvitationAcceptedOut
    | BrowserInvitationAcceptedOut
    | NativeInvitationGraduatedOut
    | BrowserInvitationGraduatedOut
)


async def _invitation_context(session: AsyncSession, request: Request) -> BrowserAuthContext | None:
    """Enforce: after the family/invitation/challenge locks, before the new account."""
    if not _enforced():
        return None
    async with _session_refusals(session):
        return await _signin_context(session, request, purpose="signin")


def _session_json(response: Response, out: BaseModel, *, status_code: int) -> JSONResponse:
    """Render an enforce session envelope as itself. A route whose response union pairs two
    root models would coerce it to the first (prepare) shape and drop the session fields.
    Keeps every cookie the transport set on the injected response."""
    reply = JSONResponse(out.model_dump(mode="json"), status_code=status_code)
    reply.raw_headers.extend(h for h in response.raw_headers if h[0] == b"set-cookie")
    return reply


@router.post(
    "/register",
    response_model=RegisterResponse
    | Annotated[NativeRegisterResponse | BrowserRegisterResponse, Field(discriminator="transport")],
    status_code=status.HTTP_201_CREATED,
    responses={
        **SESSION_ERROR_RESPONSES,
        422: {
            "model": PasswordPolicyErrorOut,
            "description": "Refused: password policy, account policy or request validation",
        },
        202: {
            "model": VerificationSentOut,
            "description": (
                "Verification on: a code was sent if the address can register; "
                "identical either way."
            ),
        },
    },
    dependencies=[Depends(patient_issuer_guard)],
    response_description="Successful sign-in flow result.",
)
async def register(
    req: RegisterRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> RegisterResponse | NativeRegisterResponse | BrowserRegisterResponse | JSONResponse:
    if get_settings().tno_mode == "enforce":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "opaque_required",
                "message": "OPAQUE registration is required.",
            },
        )
    require_open_signup()
    validate_account_acceptance(req.acceptance)
    async with auth_store_transaction():
        await admit_request(redis, request, "register", email=req.email)
        reservation = None
        if ev.verification_enabled():
            try:
                reservation = await reserve_auth_email(
                    MailIntent("verification", req.email, str(uuid4())), redis=redis
                )
            except HTTPException as exc:
                if exc.status_code != 429:
                    raise
                return JSONResponse(status_code=202, content=VerificationSentOut().model_dump())
    # Market availability is checked BEFORE the duplicate-email lookup. Answering "that
    # email is taken" to someone we won't serve anyway would turn the gate into an
    # account-existence oracle for any country we happen to block.
    refusal = await signup_country_refusal(session, req.country)
    if refusal is not None:
        # 451, deliberately not 403: the mobile clients treat 401/403 as "the server
        # ended this session" and clear tokens + wipe the offline vault
        # (OfflinePolicy.kt / OfflinePolicy.swift). A signup refusal must never do that.
        raise HTTPException(
            status.HTTP_451_UNAVAILABLE_FOR_LEGAL_REASONS,
            {
                "code": "country_unavailable",
                "country": req.country,
                "message": refusal,
            },
        )
    if ev.verification_enabled():
        await screen_new_password(
            req.password, email=req.email, display_name=req.display_name, field="password"
        )
        # Always hash: the taken-address branch must cost the same as the new one.
        password_hash = await hash_password_async(req.password)
        existing = (
            await session.execute(select(User).where(User.email == req.email))
        ).scalar_one_or_none()
        if existing is None and not await email_reserved(session, req.email):
            issued = await ev.issue_challenge(
                session,
                purpose=ev.ChallengePurpose.signup,
                reservation=reservation,
                email=req.email,
                payload={
                    "password_hash": password_hash,
                    "password_policy_version": PASSWORD_POLICY_VERSION,
                    "display_name": req.display_name,
                    "family_name": req.family_name,
                    "country": req.country,
                    # Recorded when the account is created; re-checked against the policy
                    # then, so a superseded policy is never stored as accepted.
                    "acceptance": req.acceptance.model_dump(),
                    "submitted_at": datetime.now(UTC).isoformat(),
                },
            )
            await session.commit()
            ev.spawn_code_mail(issued)
        elif existing is not None and not existing.is_demo:
            ev.spawn_already_registered_mail(existing.email, reservation=reservation)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED, content=VerificationSentOut().model_dump()
        )
    await screen_new_password(
        req.password, email=req.email, display_name=req.display_name, field="password"
    )
    exists = (
        await session.execute(select(User).where(User.email == req.email))
    ).scalar_one_or_none()
    if exists is not None or await email_reserved(session, req.email):
        raise HTTPException(status.HTTP_409_CONFLICT, "email already registered")
    return await _create_account(
        session,
        request,
        email=req.email,
        password_hash=await hash_password_async(req.password),
        display_name=req.display_name,
        family_name=req.family_name,
        country=req.country,
        acceptance=req.acceptance,
        verified=False,
        response=response,
    )


_INVITE_RESPONSES: dict[int | str, dict[str, Any]] = {
    code: {"description": description}
    for code, description in {
        400: "Invalid or expired invitation proof",
        409: "Invitation cannot currently be completed",
        413: "Invitation request or record exceeds the size limit",
        422: "Invalid request",
        429: "Invitation attempt limit reached",
        503: "Invitation checks temporarily unavailable",
    }.items()
}
_INVITE_PASSWORD_RESPONSES = {
    **_INVITE_RESPONSES,
    422: {
        "model": PasswordPolicyErrorOut,
        "description": "Refused: password policy, account policy or request validation",
    },
}
_INVITE_SENT = "If the invitation is available, inbox proof has been requested"
OPAQUE_REQUIRED = {
    "code": "opaque_required",
    "message": "OPAQUE registration is required.",
}
CEREMONY_MISMATCH = {
    "code": "ceremony_mismatch",
    "message": "This code belongs to a sign-up started somewhere else. Start again.",
}


@dataclass(frozen=True)
class OpaqueAccount:
    """A new login's zero-knowledge credential, in place of a password hash: the OPAQUE
    record, the public keys, and the private keys wrapped under the password-derived key.
    ``user_id`` is the id the OPRF key and the wraps were bound to at the ceremony's start."""

    user_id: uuid.UUID
    record: bytes = field(repr=False)
    has_secret_key: bool
    pub_user_kem: bytes
    pub_user_sign: bytes
    wrapped_user_keys: bytes = field(repr=False)
    wrapped_vk_journal: bytes | None = field(default=None, repr=False)

    def columns(self) -> dict[str, Any]:
        return {
            "id": self.user_id,
            "password_hash": unusable_password_hash(),
            "opaque_record": self.record,
            "opaque_cred_version": 1,
            "has_secret_key": self.has_secret_key,
            "pub_user_kem": self.pub_user_kem,
            "pub_user_sign": self.pub_user_sign,
            "wrapped_user_keys": self.wrapped_user_keys,
            "wrapped_vk_journal": self.wrapped_vk_journal,
        }


def _new_login_credential(password_hash: str, opaque: OpaqueAccount | None) -> dict[str, Any]:
    return opaque.columns() if opaque is not None else {"password_hash": password_hash}


def _require_legacy_password_signup() -> None:
    """Enforce custody: a password never reaches the server, so no route that would hash
    one creates an account. The ``/auth/opaque/...`` twin is the only way in."""
    if get_settings().tno_mode == "enforce":
        raise HTTPException(status.HTTP_409_CONFLICT, OPAQUE_REQUIRED)


_INVITE_UNAVAILABLE = {
    "code": "invitation_unavailable",
    "message": (
        "This invitation is no longer available. Ask the person who invited you for a new link."
    ),
}
_SIGN_IN_REQUIRED = {
    "code": "sign_in_required",
    "message": "You already have an account. Sign in to accept this invitation.",
}

_GRADUATION_SIGN_IN_REQUIRED = {
    "code": "sign_in_required",
    "message": (
        "This email address already has an account, so it can't receive a handover. "
        "Ask the person who invited you to send the handover to a different email address."
    ),
}


_INVITATION_REQUIRED = {
    "code": "invitation_required",
    "message": "Open the invitation link from your email again.",
}
_CAPABILITY_CONFLICT = {
    "code": "capability_conflict",
    "message": "Send the invitation either in the body or as an opened link, not both.",
}
_CAPABILITY_MISMATCH = {
    "code": "capability_mismatch",
    "message": "This step needs the invitation link, not the confirmation link.",
}
CapabilityHandle = Annotated[
    str | None,
    Header(
        alias="X-Capability-Handle",
        description="An opened capability (POST /capabilities/open) instead of a raw token.",
    ),
]


async def invitation_offer_input(redis: Any, *, handle: str | None) -> caps.OfferReference | None:
    """The offer authority: an opened OFFER handle (the raw body token is retired, and
    ``reject_legacy_body_authority`` refuses it before this runs). An unavailable handle is None."""
    if handle is None:
        raise HTTPException(422, _INVITATION_REQUIRED)
    try:
        reference = await caps.resolve_capability(redis, handle=handle, purpose="invite")
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise
    if reference.kind != "invite_offer":
        raise HTTPException(400, _CAPABILITY_MISMATCH)
    return caps.offer_reference(reference)


async def _start_invite_registration(
    req: RegisterAndAcceptRequest | RegisterAndGraduateRequest,
    request: Request,
    session: AsyncSession,
    redis: Any,
    *,
    kind: Literal["join", "graduation"],
    handle: str | None = None,
) -> InvitationProofSentOut:
    _require_legacy_password_signup()
    budget = StoreBudget()
    async with auth_store_transaction(budget=budget):
        await network_rate_limit(
            redis, request, "invitation", limit=60, window_seconds=60, fail_closed=True
        )
        await admit_request(
            redis, request, "register_accept" if kind == "join" else "register_graduate"
        )
    validate_account_acceptance(req.acceptance)
    offer = await invitation_offer_input(redis, handle=handle)
    try:
        if offer is None:
            raise HTTPException(404, "invitation not found or already used")
        invitation = await get_valid_invitation_by_hash(
            session, offer.token_hash, invitation_id=offer.invitation_id, lock=False
        )
    except HTTPException:
        return InvitationProofSentOut(challenge_id=uuid.uuid4())
    if invitation.kind != kind:
        return InvitationProofSentOut(challenge_id=uuid.uuid4())
    display_name = getattr(req, "display_name", None)
    if invitation.member_id is not None:
        try:
            member = await get_member(session, invitation.family_id, invitation.member_id)
        except HTTPException:
            return InvitationProofSentOut(challenge_id=uuid.uuid4())
        display_name = member.display_name
    if kind == "join" and not (display_name or "").strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "a name is required")
    await screen_new_password(
        req.password, email=invitation.email, display_name=display_name or "", field="password"
    )
    async with auth_store_transaction(budget=budget):
        await auth_recipient_admit(
            redis,
            purpose="register_accept" if kind == "join" else "register_graduate",
            email=invitation.email,
        )
        await invitation_attempt_limit(redis, invitation.id, stage="start", email=invitation.email)
    registration = {
        "display_name": getattr(req, "display_name", None),
        "country": req.country,
        "acceptance": req.acceptance.model_dump(mode="json"),
        "submitted_at": datetime.now(UTC).isoformat(),
    }
    try:
        issued = await ip.issue_invite_challenge(
            session,
            invitation,
            password=req.password,
            registration=registration,
            admission_deadline=budget.deadline(),
            offer_hash=offer.token_hash,
        )
    except HTTPException as exc:
        if exc.status_code not in (429, 503):
            raise
        # The caller sees the same 202 either way, so the log is the only trace of a start that
        # mailed nothing. Status and code only: no address, token or invitation id.
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        logger.warning(
            "invite start suppressed status=%s code=%s kind=%s",
            exc.status_code,
            detail.get("code"),
            kind,
        )
        return InvitationProofSentOut(
            challenge_id=await ip.pending_invite_challenge_id(session, invitation)
        )
    inviter, family_id = invitation.invited_by_user_id, invitation.family_id
    await session.commit()
    ip.spawn_invite_proof_mail(
        issued,
        inviter_user_id=cast(uuid.UUID, inviter),
        family_id=family_id,
    )
    return InvitationProofSentOut(challenge_id=issued.challenge.id)


@router.post(
    "/register-and-accept",
    response_model=InvitationProofSentOut,
    status_code=202,
    response_description=_INVITE_SENT,
    responses={**_INVITE_PASSWORD_RESPONSES, **RETIRED_RESPONSES},
    dependencies=[Depends(reject_legacy_body_authority)],
)
async def register_and_accept(
    req: RegisterAndAcceptRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    x_capability_handle: CapabilityHandle = None,
) -> InvitationProofSentOut:
    return await _start_invite_registration(
        req, request, session, redis, kind="join", handle=x_capability_handle
    )


@router.post(
    "/register-and-graduate",
    response_model=InvitationProofSentOut,
    status_code=202,
    response_description=_INVITE_SENT,
    responses={**_INVITE_PASSWORD_RESPONSES, **RETIRED_RESPONSES},
    dependencies=[Depends(reject_legacy_body_authority)],
)
async def register_and_graduate(
    req: RegisterAndGraduateRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    x_capability_handle: CapabilityHandle = None,
) -> InvitationProofSentOut:
    return await _start_invite_registration(
        req, request, session, redis, kind="graduation", handle=x_capability_handle
    )


@dataclass(frozen=True)
class InviteProofInput:
    """One inbox proof: a body code, or the link hash of an internally resolved proof handle.
    Never a caller-supplied hash (the raw body link proof is retired)."""

    challenge_id: uuid.UUID
    code: str | None = field(default=None, repr=False)
    proof_hash: str | None = field(default=None, repr=False)

    def presented_hash(self) -> str | None:
        return self.proof_hash


async def _proof_invitation(
    session: AsyncSession, offer: caps.OfferReference, *, lock: bool
) -> Invitation:
    try:
        return await get_valid_invitation_by_hash(
            session, offer.token_hash, invitation_id=offer.invitation_id, lock=lock
        )
    except HTTPException:
        raise HTTPException(400, _INVITE_UNAVAILABLE) from None


async def invitation_proof_inputs(
    redis: Any,
    *,
    handle: str | None,
    challenge_id: uuid.UUID | None,
    code: str | None,
    mode: Literal["create", "existing"],
) -> tuple[caps.OfferReference, InviteProofInput | None]:
    """Completion inputs. An offer handle keeps the body's challenge and its emailed code; a
    proof handle supplies both, so the body must not add a code and a ``challenge_id`` hint
    must match. None means no proof was sent (a 409). The raw body offer
    and link proof are retired (refused by ``reject_legacy_body_authority``)."""
    if handle is None:
        raise HTTPException(422, _INVITATION_REQUIRED)
    try:
        reference = await caps.resolve_capability(redis, handle=handle, purpose="invite")
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(400, _INVITE_UNAVAILABLE) from None
        raise
    offer = caps.offer_reference(reference)
    if reference.kind == "invite_proof":
        if code is not None:
            raise HTTPException(400, _CAPABILITY_CONFLICT)
        bound = uuid.UUID(cast(str, reference.challenge_id))
        if (challenge_id is not None and challenge_id != bound) or reference.mode != mode:
            raise HTTPException(400, ev.CODE_INVALID)
        return offer, InviteProofInput(bound, proof_hash=reference.proof_hash)
    if challenge_id is None:
        return offer, None
    if code is None:
        raise HTTPException(
            422, {"code": "invalid_request", "message": "Send either the emailed code or the link."}
        )
    return offer, InviteProofInput(challenge_id, code=code)


async def _check_registration_proof(
    session: AsyncSession,
    invitation: Invitation,
    proof: InviteProofInput,
    password: str,
    *,
    opaque: bool = False,
) -> EmailChallenge:
    """``opaque``: the zero-knowledge ceremony. ``password`` is then the client-held
    ceremony secret the start committed to, and only a challenge that start issued (it
    names the new login's id) is accepted; a password ceremony never accepts one of those."""
    ch = await session.scalar(
        select(EmailChallenge)
        .where(
            EmailChallenge.id == proof.challenge_id,
            EmailChallenge.purpose.in_(ev._INVITE_PURPOSES),
            EmailChallenge.payload["invite_id"].as_string() == str(invitation.id),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if ch is None:
        raise HTTPException(400, ev.CODE_INVALID)
    # A once-bound offer that changed is unavailable, rather than a code hint.
    if isinstance(ch.payload, dict) and not ip.offer_matches(ch.payload, invitation):
        ip._expire(ch)
        await session.commit()
        raise HTTPException(400, _INVITE_UNAVAILABLE)
    # Classify credential copy only after a live matching inbox secret. The proof core
    # still validates every binding and persists the same shared five-guess budget.
    inbox_matches = (
        ev.is_live(ch)
        and ch.attempts < ev.MAX_CODE_ATTEMPTS
        and ch.purpose == ("invite" if invitation.kind == "join" else "invite_graduate")
        and (
            ev.code_matches(ch, proof.code)
            if proof.code is not None
            else ev.link_matches(ch, cast(str, proof.presented_hash()))
        )
    )
    if isinstance(ch.payload, dict) and ("opaque_user_id" in ch.payload) != opaque:
        raise HTTPException(400, ev.CODE_INVALID)
    proved = (
        ip.check_invite_proof_reference(
            ch, invitation, password=password, user=None, code=None, proof_hash=proof.proof_hash
        )
        if proof.proof_hash is not None
        else ip.check_invite_proof(
            ch,
            invitation,
            password=password,
            user=None,
            code=proof.code,
            proof_token=None,
        )
    )
    if not proved:
        mismatch = (
            inbox_matches
            and isinstance(ch.payload, dict)
            and ch.payload.get("mode") == "create"
            and ch.user_id is None
        )
        await session.commit()
        if mismatch and opaque:
            raise HTTPException(400, CEREMONY_MISMATCH)
        if mismatch:
            raise HTTPException(
                400,
                {
                    "code": "password_mismatch",
                    "message": (
                        "That password doesn't match this invitation. "
                        "Check it, or start again to get a new code."
                    ),
                },
            )
        raise HTTPException(400, ev.CODE_INVALID)
    return ch


async def _finish_proved_invitation(
    session: AsyncSession,
    request: Request,
    offer: str | caps.OfferReference,
    proof: InviteProofInput,
    password: str,
    *,
    password_hash: str,
    prepared: PreparedMoveOut | None,
    redis: Any,
    dispatcher: TaskDispatcher,
    subject_proof: tuple[object, ...] | None = None,
    screening_policy: tuple[bool, str] | None = None,
    response: Response | None = None,
    opaque: OpaqueAccount | None = None,
) -> InvitationVerifiedOut | JSONResponse:
    """``opaque`` (the zero-knowledge ceremony): ``password`` is the ceremony secret and the
    login is created from ``opaque`` instead of ``password_hash``."""
    try:
        if screening_policy is not None and screening_policy != (
            get_settings().password_hibp_enabled,
            get_settings().deployment_kind,
        ):
            raise HTTPException(409, "Password settings changed. Please try again.")
        if prepared is not None:
            # Include the prepared destination before invitation/credential row locks.
            from app.services.inbound_mail.retention import lock_user_inbound_families

            invitation = await _proof_invitation(session, offer, lock=False)
            await lock_user_inbound_families(
                session,
                None,
                additional_family_ids=(invitation.family_id, prepared.wrapping.family_id),
            )
        invitation = await _proof_invitation(session, offer, lock=True)
        # Domain families and credential rows precede target, invitation, then challenge.
        if invitation.member_id is not None:
            member = await session.scalar(
                select(FamilyMember)
                .where(FamilyMember.id == invitation.member_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                member is None
                or member.family_id != invitation.family_id
                or member.erasure_requested_at is not None
                or member.user_id is not None
            ):
                raise HTTPException(400, _INVITE_UNAVAILABLE)
            if subject_proof is not None and subject_proof != (
                member.id,
                member.display_name,
                member.user_id,
                member.birth_date,
                member.birth_year,
            ):
                raise HTTPException(409, "This person's details changed. Please try again.")
        locked_invitation = await session.scalar(
            select(Invitation)
            .where(Invitation.id == invitation.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked_invitation is None:
            raise HTTPException(400, _INVITE_UNAVAILABLE)
        invitation = locked_invitation
        ch = await _check_registration_proof(
            session, invitation, proof, password, opaque=opaque is not None
        )
        existing = await session.scalar(select(User).where(User.email == invitation.email))
        if existing is not None or await email_reserved(session, invitation.email):
            ev.consume(ch)
            await session.commit()
            raise HTTPException(
                409,
                _GRADUATION_SIGN_IN_REQUIRED
                if invitation.kind == "graduation"
                else _SIGN_IN_REQUIRED,
            )
        payload = cast(dict[str, Any], ch.payload)
        if opaque is not None and payload.get("opaque_user_id") != str(opaque.user_id):
            raise HTTPException(400, ev.CODE_INVALID)
        # The completion consumes the resolved invitation; no raw offer is reconstructed.
        registration: dict[str, Any] = {
            "password": password,
            "country": payload["country"],
            "acceptance": payload["acceptance"],
        }
        validate_account_acceptance(AccountAcceptanceRequest.model_validate(payload["acceptance"]))
        result: InvitationAcceptedOut | InvitationGraduatedOut | _InvitationSessionOut
        if invitation.kind == "join":
            result = await _complete_invite_join(
                session,
                invitation,
                request=request,
                challenge=ch,
                registration=RegisterAndAcceptRequest(
                    **registration, display_name=payload["display_name"]
                ),
                password_hash=password_hash,
                response=response,
                opaque=opaque,
            )
        else:
            if prepared is None:
                raise HTTPException(400, ev.CODE_INVALID)
            result = await _complete_invite_graduation(
                session,
                invitation,
                request=request,
                redis=redis,
                dispatcher=dispatcher,
                challenge=ch,
                registration=RegisterAndGraduateRequest(**registration),
                password_hash=password_hash,
                prepared=prepared,
                response=response,
                opaque=opaque,
            )
        if isinstance(result, InvitationAcceptedOut | InvitationGraduatedOut):
            return InvitationVerifiedOut(result)
        return _session_json(cast(Response, response), result, status_code=201)
    except IntegrityError:
        await session.rollback()
        # A concurrent ordinary registration can win the unique email constraint.
        # Recheck the real proof under the same locks before terminally consuming it.
        invitation = await _proof_invitation(session, offer, lock=True)
        ch = await _check_registration_proof(
            session, invitation, proof, password, opaque=opaque is not None
        )
        if await session.scalar(select(User.id).where(User.email == invitation.email)) is None:
            raise
        ev.consume(ch)
        await session.commit()
        raise HTTPException(
            409,
            _GRADUATION_SIGN_IN_REQUIRED if invitation.kind == "graduation" else _SIGN_IN_REQUIRED,
        ) from None
    except (HTTPException, MoveOutError) as exc:
        await session.rollback()
        if isinstance(exc, MoveOutError):
            raise HTTPException(exc.status_code, exc.detail) from exc
        if exc.status_code in (401, 403):
            raise HTTPException(409, exc.detail) from exc
        raise


async def _invitation_kdf[T](
    operation: Callable[[], T],
    *,
    family_id: uuid.UUID,
    engine: AsyncEngine,
) -> T:
    return await run_kdf(operation, family_id=family_id, family_engine=engine)


@router.post(
    "/invitations/verify",
    response_model=InvitationVerifiedOut | SessionInvitationVerifiedOut,
    status_code=201,
    responses={
        **SESSION_ERROR_RESPONSES,
        **{
            code: {**SESSION_ERROR_RESPONSES.get(code, SESSION_ERROR_RESPONSES[400]), **declaration}
            for code, declaration in _INVITE_PASSWORD_RESPONSES.items()
        },
        **RETIRED_RESPONSES,
    },
    dependencies=[Depends(reject_legacy_body_authority), Depends(patient_issuer_guard)],
    response_description="Invitation completed after inbox proof",
)
async def verify_invitation(
    req: InvitationVerifyRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    x_capability_handle: CapabilityHandle = None,
) -> InvitationVerifiedOut | JSONResponse:
    # Enforce custody: this route would create a password-hash login nobody could sign in
    # to. ``/auth/opaque/invitations/finish`` completes the same invitation.
    _require_legacy_password_signup()
    budget = StoreBudget()
    async with auth_store_transaction(budget=budget):
        await network_rate_limit(
            redis, request, "invitation", limit=60, window_seconds=60, fail_closed=True
        )
        await admit_request(redis, request, "invitation_verify")
    offer, proof = await invitation_proof_inputs(
        redis,
        handle=x_capability_handle,
        challenge_id=req.challenge_id,
        code=req.code,
        mode="create",
    )
    if proof is None:
        raise HTTPException(400, ev.CODE_INVALID)
    invitation = await _proof_invitation(session, offer, lock=False)
    async with auth_store_transaction(budget=budget):
        await invitation_attempt_limit(redis, invitation.id, stage="verify", email=invitation.email)
    ch = await _check_registration_proof(session, invitation, proof, req.password)
    # No account lookup before valid independent proof and its password commitment.
    if await session.scalar(select(User.id).where(User.email == invitation.email)) is not None:
        ev.consume(ch)
        await session.commit()
        raise HTTPException(
            409,
            _GRADUATION_SIGN_IN_REQUIRED if invitation.kind == "graduation" else _SIGN_IN_REQUIRED,
        )
    subject_proof = None
    display_name = cast(dict[str, Any], ch.payload).get("display_name")
    if invitation.member_id is not None:
        try:
            member = await get_member(session, invitation.family_id, invitation.member_id)
        except HTTPException:
            raise HTTPException(400, _INVITE_UNAVAILABLE) from None
        display_name = member.display_name
        subject_proof = (
            member.id,
            member.display_name,
            member.user_id,
            member.birth_date,
            member.birth_year,
        )
    await screen_new_password(
        req.password, email=invitation.email, display_name=display_name or "", field="password"
    )
    screening_policy = (get_settings().password_hibp_enabled, get_settings().deployment_kind)
    family_id, member_id, kind = invitation.family_id, invitation.member_id, invitation.kind
    await session.commit()  # Release the short challenge-only transaction before any KDF.
    engine = ip.invitation_engine(session)
    kdf = partial(_invitation_kdf, family_id=family_id, engine=engine)
    if kind == "graduation":
        if member_id is None:
            raise HTTPException(400, _INVITE_UNAVAILABLE)
        async with ip.invitation_graduation_slot(engine, family_id):
            password_hash = await _invitation_kdf(
                lambda: hash_password(req.password), family_id=family_id, engine=engine
            )
            try:
                async with prepare_move_out(
                    session,
                    family_id=family_id,
                    member_id=member_id,
                    principal=Principal.worker("graduation"),
                    lock_families=None,
                    recovery_kdf=kdf,
                ) as prepared:
                    await ip.check_graduation_lease()
                    return await _finish_proved_invitation(
                        session,
                        request,
                        offer,
                        proof,
                        req.password,
                        password_hash=password_hash,
                        prepared=prepared,
                        redis=redis,
                        dispatcher=dispatcher,
                        subject_proof=subject_proof,
                        screening_policy=screening_policy,
                        response=response,
                    )
            except (ValueError, MoveOutError) as exc:
                if (
                    isinstance(exc, ValueError)
                    and str(exc) == "archive is too large when decompressed"
                ) or (isinstance(exc, MoveOutError) and exc.status_code == 413):
                    raise HTTPException(
                        413,
                        {
                            "code": "invitation_record_too_large",
                            "message": (
                                "This record is too large to hand over in one step. "
                                "Ask the person who invited you for help."
                            ),
                        },
                    ) from None
                if isinstance(exc, MoveOutError):
                    raise HTTPException(exc.status_code, exc.detail) from exc
                raise
    password_hash = await _invitation_kdf(
        lambda: hash_password(req.password), family_id=family_id, engine=engine
    )
    return await _finish_proved_invitation(
        session,
        request,
        offer,
        proof,
        req.password,
        password_hash=password_hash,
        prepared=None,
        redis=redis,
        dispatcher=dispatcher,
        subject_proof=subject_proof,
        screening_policy=screening_policy,
        response=response,
    )


async def _complete_invite_join(
    session: AsyncSession,
    invitation: Invitation,
    *,
    request: Request,
    challenge: EmailChallenge,
    registration: RegisterAndAcceptRequest,
    password_hash: str,
    response: Response | None = None,
    opaque: OpaqueAccount | None = None,
) -> InvitationAcceptedOut | NativeInvitationAcceptedOut | BrowserInvitationAcceptedOut:
    payload = cast(dict[str, Any], challenge.payload)
    # When the invite claims a managed person, that person already has a name — the
    # invitee inherits it rather than setting their own. Otherwise a name is required.
    display_name: str | None = registration.display_name
    if invitation.member_id is not None:
        member = await get_member(session, invitation.family_id, invitation.member_id)
        display_name = member.display_name
    if not display_name or not display_name.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "a name is required")
    if opaque is None:
        check_new_password(
            registration.password,
            email=invitation.email,
            display_name=display_name,
            field="password",
        )
    context = await _invitation_context(session, request)
    user = User(
        email=invitation.email,
        **_new_login_credential(password_hash, opaque),
        email_verified_at=datetime.now(UTC),
        display_name=display_name.strip(),
        # Recorded, never gated: an invitee joining an existing customer's family is a
        # cross-border family, not a new market.
        country=registration.country,
        date_style="auto",
        time_style="auto",
    )
    _maybe_promote_superuser(user)
    session.add(user)
    await session.flush()  # assign user.id
    # The stored-age check runs inside, under the claim's member lock and only for a person
    # this login will actually claim; a refusal rolls back the user created above.
    await apply_acceptance(
        session,
        invitation,
        user,
        tz=registration.acceptance.timezone,
        underage_message=UNDERAGE_SIGNUP_MESSAGE,
    )
    await record_account_acceptance(
        session,
        user,
        registration.acceptance,
        accepted_at=datetime.fromisoformat(payload["submitted_at"]),
    )
    # Seed the accepting install as a known device (no alert — this IS their first device).
    device, _ = await security_alerts.resolve_device(
        session,
        user,
        device_id=request.headers.get("x-device-id", ""),
        device_name=request.headers.get("x-device-name", ""),
        platform=request.headers.get("x-client", ""),
        user_agent=request.headers.get("user-agent", ""),
        identity=client_identity(request),
    )
    user.email_verified_at = datetime.now(UTC)
    ev.consume(challenge)
    if _enforced():
        # The proof consumption, account and first session commit together, or not at all.
        async with _session_refusals(session):
            out, _ = await _issue_session(
                session,
                request,
                cast(Response, response),
                user=user,
                context=context,
                device=device,
            )
        _emit_first_session(request, user.id)
        accepted = (
            BrowserInvitationAcceptedOut
            if isinstance(out, BrowserSessionOut)
            else NativeInvitationAcceptedOut
        )
        return accepted(**out.model_dump())
    await session.commit()
    _emit_first_session(request, user.id)
    return InvitationAcceptedOut(**_issue_tokens(user, device).model_dump())


async def _complete_invite_graduation(
    session: AsyncSession,
    invitation: Invitation,
    *,
    request: Request,
    redis: Any,
    dispatcher: TaskDispatcher,
    challenge: EmailChallenge,
    registration: RegisterAndGraduateRequest,
    password_hash: str,
    prepared: PreparedMoveOut,
    response: Response | None = None,
    opaque: OpaqueAccount | None = None,
) -> InvitationGraduatedOut | NativeInvitationGraduatedOut | BrowserInvitationGraduatedOut:
    payload = cast(dict[str, Any], challenge.payload)
    if invitation.member_id is None:
        raise HTTPException(400, _INVITE_UNAVAILABLE)
    member = await get_member(session, invitation.family_id, invitation.member_id)
    require_adult_account(member, tz=registration.acceptance.timezone)
    if opaque is None:
        check_new_password(
            registration.password,
            email=invitation.email,
            display_name=member.display_name,
            field="password",
        )
    await validate_move_out_source(session, invitation.family_id, prepared)
    context = await _invitation_context(session, request)
    user = User(
        email=invitation.email,
        **_new_login_credential(password_hash, opaque),
        email_verified_at=datetime.now(UTC),
        display_name=member.display_name,
        # Recorded, never gated: refusing a graduate would strand them from records that
        # are already theirs.
        country=registration.country,
        date_style="auto",
        time_style="auto",
    )
    _maybe_promote_superuser(user)
    session.add(user)
    await session.flush()  # assign user.id
    from contextlib import nullcontext

    from app.security.capability_wrap import open_graduation_bundle
    from app.security.grant_context import current_graduation_key, with_vault_bundle

    grad_bundle = None
    gk = current_graduation_key() or request.headers.get("x-graduation-key", "").strip()
    if invitation.wrapped_graduation_bundle is not None and gk:
        try:
            grad_bundle = open_graduation_bundle(
                gk,
                invitation_id=invitation.id,
                expected_family_id=invitation.family_id,
                wrapped=invitation.wrapped_graduation_bundle,
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid graduation key") from exc
    grad_scope = with_vault_bundle(grad_bundle) if grad_bundle is not None else nullcontext()
    try:
        with grad_scope:
            outcome = await move_out_member(
                session,
                family_id=invitation.family_id,
                member_id=member.id,
                # Family A's export runs under a capability-authorized worker principal (the
                # intake-link precedent) — the graduate has no access to that family's key.
                principal=Principal.worker("graduation"),
                actor_id=str(invitation.invited_by_user_id),
                dispatcher=dispatcher,
                create_connection=invitation.moveout_connect,
                bridge_proposer_user_id=invitation.invited_by_user_id,
                retention="full_copy",
                target_user=user,
                prepared=prepared,
            )
    except MoveOutError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    await record_account_acceptance(
        session,
        user,
        registration.acceptance,
        accepted_at=datetime.fromisoformat(payload["submitted_at"]),
    )
    # Mark this handoff terminal before the cut revokes live invitation capabilities.
    invitation.status = InvitationStatus.accepted
    invitation.wrapped_graduation_bundle = None
    retention = invitation.moveout_retention or "full_copy"
    if retention != "full_copy":
        try:
            await cut_person(
                session,
                invitation.family_id,
                member_id=member.id,
                stays=retention,
                new_owner_user_id=None,
                via="owner",
                actor_id=str(invitation.invited_by_user_id),
                detach=False,
            )
        except LookupError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "person not found") from exc
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(invitation.invited_by_user_id),
        action=AuditAction.member_moveout,
        family_id=invitation.family_id,
        resource=str(member.id),
        reason=f"retention={retention}",
    )
    # Void any other pending invite naming this person — a stale "give them a login here"
    # invite would otherwise let someone claim a placeholder they've already left. Locked
    # for the same reason as the mint-side sweep in ``invite_member_to_graduate``: the
    # revoke flushes as an unconditioned ``UPDATE … WHERE id=:id``, so without re-evaluating
    # `pending` under the lock a sibling invite that was accepted mid-flight would be
    # silently flipped back to `revoked`.
    stale = (
        await session.execute(
            select(Invitation)
            .where(
                Invitation.member_id == member.id,
                Invitation.id != invitation.id,
                Invitation.status == InvitationStatus.pending,
            )
            .with_for_update()
        )
    ).scalars()
    for other in stale:
        other.status = InvitationStatus.revoked
    # Tell the old family, exactly as the move-out endpoint does (the placeholder sweep
    # retains this text-free departure announcement).
    session.add(
        Notification(
            family_id=invitation.family_id,
            kind="moved_out",
            member_id=member.id,
            due_on=datetime.now(UTC).date(),
        )
    )
    # Seed the accepting install as a known device (no alert — this IS their first device).
    device, _ = await security_alerts.resolve_device(
        session,
        user,
        device_id=request.headers.get("x-device-id", ""),
        device_name=request.headers.get("x-device-name", ""),
        platform=request.headers.get("x-client", ""),
        user_agent=request.headers.get("user-agent", ""),
        identity=client_identity(request),
    )
    # Commit before handing out the token AND the recovery phrase: both are shown once, so
    # the family they unlock must be durable first (the /auth/register rule).
    user.email_verified_at = datetime.now(UTC)
    ev.consume(challenge)
    await ip.check_graduation_lease()
    out: NativeSessionOut | BrowserSessionOut | None = None
    if _enforced():
        async with _session_refusals(session):
            out, _ = await _issue_session(
                session,
                request,
                cast(Response, response),
                user=user,
                context=context,
                device=device,
            )
    else:
        await session.commit()
    _emit_first_session(request, user.id)
    await dispatch_move_out_scans(session, prepared, dispatcher)
    await wake_erasure_safely(dispatcher)
    for fid in (invitation.family_id, outcome.new_family_id):
        for resource in ("members", "tree", "connections", "links", "notifications"):
            with contextlib.suppress(Exception):  # realtime is best-effort
                await publish_change(redis, fid, resource)
    if out is not None:
        graduated = (
            BrowserInvitationGraduatedOut
            if isinstance(out, BrowserSessionOut)
            else NativeInvitationGraduatedOut
        )
        return graduated(
            **out.model_dump(),
            recovery_code=outcome.recovery_phrase,
            recovery_message=_RECOVERY_MESSAGE,
        )
    tokens = _issue_tokens(user, device)
    return InvitationGraduatedOut(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        recovery_code=outcome.recovery_phrase,
    )


@router.post(
    "/signin-link/request",
    status_code=202,
    responses={202: {"description": "Sign-in mail requested, if eligible."}},
)
async def signin_link_request(
    req: SigninLinkRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    async with auth_store_transaction():
        await admit_request(redis, request, "signin_request")
        delivery = await auth_links.request_signin_link(session, redis, req.email)
    if delivery is not None:
        # Spawn outside the request's deadline context; the store write has its own budget.
        spawn_email(delivery(), label="owner-signin")


async def signin_owner_context(
    request: Request, session: AsyncSession, stage: Literal["primary", "reauth"]
) -> tuple[CurrentUser | None, str | None]:
    """A reauth exchange binds to the validated current session; primary binds to none."""
    if stage != "reauth":
        return None, None
    try:
        current = await get_current_user(request, request.headers.get("authorization", ""), session)
    except HTTPException as exc:
        if exc.status_code in (401, 403):
            raise auth_links.unavailable() from None
        raise
    return current, auth_links.owner_session_key(current, request.headers.get("authorization", ""))


@router.post(
    "/signin-link/exchange",
    response_model=AttemptGrantOut,
    responses={400: {"description": "Sign-in proof unavailable."}, **RETIRED_RESPONSES},
    dependencies=[Depends(reject_legacy_body_authority)],
)
async def signin_link_exchange(
    req: SigninLinkExchangeRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> AttemptGrantOut:
    current, session_key = await signin_owner_context(request, session, req.stage)
    return await auth_links.exchange_signin_link(
        session,
        redis,
        req,
        identity=client_identity(request),
        current=current,
        session_key=session_key,
    )


async def _record_auth_signal(
    session: AsyncSession,
    action: Literal[AuditAction.login_failed, AuditAction.password_reset_requested],
    user_id: uuid.UUID | None,
    *,
    email: str | None = None,
) -> None:
    """Commit the failure evidence now: the route's refusal rolls its session back. A known and
    an unknown account do the same work, so latency says nothing about which this was. The
    session holds only the route's account read. Losing the row never changes the answer."""
    try:
        await record_audit(
            session,
            actor_type=ActorType.user if user_id is not None else ActorType.system,
            actor_id=str(user_id) if user_id is not None else "anonymous",
            action=action,
            subject_key=audit_subject_key(email) if email is not None else None,
        )
        await session.commit()
    except Exception as exc:  # noqa: BLE001 - the audit row must not change the response
        logger.warning("auth signal not recorded: %s %s", action.value, type(exc).__name__)
        with contextlib.suppress(Exception):
            await session.rollback()


@router.post(
    "/login",
    response_model=LoginResult | SessionOut | TwofaChallengeOut | PasskeyFactorChallengeOut,
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_issuer_guard)],
    response_description="Successful sign-in flow result.",
)
async def login(
    req: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> (
    LoginResult
    | TwofaChallengeOut
    | PasskeyFactorChallengeOut
    | NativeSessionOut
    | BrowserSessionOut
):
    if get_settings().tno_mode == "enforce":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "opaque_required",
                "message": "OPAQUE login is required.",
            },
        )
    owner = None
    if req.attempt_grant is not None:
        async with auth_store_transaction():
            await admission._admit_global(redis)
            if not await auth_links.lookup_primary_grant(
                redis, email=req.email, grant=req.attempt_grant, nonce=req.preauth_nonce
            ):
                await admission.network_guess_admit(
                    redis, purpose="login", identity=client_identity(request)
                )
                raise auth_links.unavailable()
            user = await session.scalar(select(User).where(User.email == req.email))
            try:
                if user is None:
                    raise auth_links.unavailable()
                owner = await auth_links.claim_attempt_grant(
                    redis,
                    grant=req.attempt_grant,
                    nonce=req.preauth_nonce,
                    user=user,
                    stage="primary",
                )
            except HTTPException as exc:
                if exc.status_code == 400:
                    await admission.network_guess_admit(
                        redis, purpose="login", identity=client_identity(request)
                    )
                raise
            reservation = owner.reservation
    else:
        reservation = require_auth_admission(
            await auth_admit(
                redis,
                purpose="login",
                identity=client_identity(request),
                account_key=auth_account_key(req.email),
            )
        )
        user = await session.scalar(select(User).where(User.email == req.email))
    account_id = user.id if user is not None else None
    is_demo = user is not None and user.is_demo
    # Missing, inactive, demo and OPAQUE accounts spend the same bounded dummy verification.
    if user is not None and (user.is_demo or not user.is_active or user.opaque_record is not None):
        user = None
    placeholder = "$argon2id$v=19$m=65536,t=3,p=4$" + "A" * 22 + "$" + "A" * 43
    valid = await run_kdf(
        lambda: verify_password(req.password, user.password_hash if user else placeholder)
    )
    if user is None or not valid:
        if not is_demo:
            emit(
                SignalKind.LOGIN_FAILED,
                request=request,
                user_id=account_id,
                subject=None if account_id else req.email,
            )
        finished = await auth_finish(redis, reservation, outcome="failed")
        await _record_auth_signal(
            session, AuditAction.login_failed, user.id if user else None, email=req.email
        )
        if not finished:
            raise security_store_unavailable()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")
    password_before, version_before = user.password_hash, user.token_version
    factor_before = (user.totp_enabled, user.totp_secret)
    # Decided once here for the ledger and the owner lane; ``_signin_result`` rechecks it
    # under the account lock, so a passkey added meanwhile still gates the session.
    passkey_factor = await passkey_is_only_factor(session, user)
    second_factor = user.totp_enabled or passkey_factor
    replacement = (
        await run_kdf(lambda: hash_password(req.password))
        if needs_rehash(password_before) and not (owner and second_factor)
        else None
    )
    owner_challenge = None
    if owner is not None and second_factor:
        if passkey_factor:
            owner_challenge = _passkey_factor_challenge(user, owner_attempt=True)
            claims = decode_token(owner_challenge, expected_type="passkey_factor")
        else:
            owner_challenge = create_token(
                str(user.id),
                "twofa",
                token_version=user.token_version,
                jti=uuid.uuid4().hex,
                owner_attempt=True,
            )
            claims = decode_token(owner_challenge, expected_type="twofa")
        await auth_links.advance_owner_factor(redis, owner, claims["jti"], int(claims["exp"]))
    elif not await auth_finish(
        redis, reservation, outcome="passed" if second_factor else "complete"
    ):
        raise security_store_unavailable()
    user = await lock_credential_user(session, user.id, token_version=version_before)
    if owner is not None:
        auth_links.recheck_owner(user, owner)
    if (
        user.password_hash != password_before
        or not user.is_active
        or user.is_demo
        or (user.totp_enabled, user.totp_secret) != factor_before
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")
    link_epoch = auth_links.auth_credential_epoch(user)
    if replacement is not None:
        user.password_hash = replacement
    _maybe_promote_superuser(user)
    if owner_challenge is not None:
        await session.commit()
        if passkey_factor:
            return PasskeyFactorChallengeOut(challenge=owner_challenge)
        if _enforced():
            return TwofaChallengeOut(challenge=owner_challenge)
        return LoginResult(totp_required=True, challenge=owner_challenge)
    user_id = user.id
    result = await _signin_result(session, redis, request, user, response, password_path=True)
    await auth_links.invalidate_changed_auth_links(
        redis, cast(User, await session.get(User, user_id, populate_existing=True)), link_epoch
    )
    return result


@router.post(
    "/demo-session",
    response_model=TokenPair | SessionOut,
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_issuer_guard)],
    response_description="Successful sign-in flow result.",
)
async def demo_session(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> TokenPair | NativeSessionOut | BrowserSessionOut:
    """Public demo entry: mint a normal token pair for the shared
    read-only demo account. 404 unless demo mode is enabled AND seeded — an un-enabled
    instance reveals nothing. Deliberately skips ``_notify_signin`` and the per-visitor
    login audit row: thousands of anonymous visitors must not spam the operator or the
    audit log. Token farming here is bounded and harmless — the tokens carry a
    write-denied principal (see app/deps.py). Prepare has no refresh rotation; enforce
    issues each visitor an isolated rotating session."""
    await admit_request(redis, request, "demo")
    # The demo itself is an extension's: with none loaded this operation is declared but
    # answers "not available", like a server whose demo is switched off.
    resolve = demo_user_resolver()
    user: User | None = await resolve(session) if resolve is not None else None
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "demo is not available")
    if not _enforced():
        return _issue_tokens(user)
    # Enforce: one isolated rotating session per visitor, on its own anonymous device, so
    # signing one visitor out leaves the others reading. No sign-in audit, alert, device
    # resolution or visitor identity on the shared account; writes stay denied in deps.
    user_id = user.id
    await session.rollback()
    async with _session_refusals(session):
        context = await _signin_context(session, request, purpose="signin")
        locked = await lock_credential_user(session, user_id)
        if not locked.is_demo or not locked.is_active:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "demo is not available")
        device = UserDevice(
            id=uuid4(),
            user_id=locked.id,
            client_device_id=secrets.token_urlsafe(32),
            label="Demo visitor",
            last_seen_at=datetime.now(UTC),
        )
        session.add(device)
        await session.flush()
        out, _ = await _issue_session(
            session, request, response, user=locked, context=context, device=device
        )
    return out


async def _refresh_admission_subject(
    session: AsyncSession, presented: str, opaque: bool, settings: Any, now: datetime
) -> tuple[str, str] | None:
    """Locate a presented refresh credential's account and session WITHOUT consuming or
    locking anything, for the account/session admission budgets. Only a credential the
    server issued (a stored opaque hash, or a signature-valid historical JWT) names a
    subject, so a random input cannot spend another account's budget."""
    try:
        if opaque:
            row = (
                await session.execute(
                    select(User.email, AuthSession.id)
                    .join(AuthSession, AuthSession.user_id == User.id)
                    .join(RefreshCredential, RefreshCredential.session_id == AuthSession.id)
                    .where(RefreshCredential.secret_hash == core.hash_refresh(presented))
                )
            ).one_or_none()
            subject = (row[0], f"session:{row[1]}") if row is not None else None
        else:
            try:
                user_id, device_id, *_ = legacy_sessions._historical_claims(
                    presented, settings, core.session_policy(settings, "user"), now
                )
            except core.SessionRefusal:
                return None
            email = await session.scalar(select(User.email).where(User.id == user_id))
            scope = device_id or legacy_sessions._legacy_digest(presented)
            subject = (email, f"legacy:{scope}") if email is not None else None
        # The core requires a clean session; this read must not hold a snapshot.
        await session.rollback()
    except (OperationalError, InterfaceError, PoolTimeoutError, OSError, TimeoutError):
        with contextlib.suppress(Exception):
            await session.rollback()
        raise session_error(503, "session_unavailable", 5) from None
    return subject


async def _native_refresh_response(
    session: AsyncSession,
    request: Request,
    response: Response,
    outcome: core.SessionOutcome,
    now: datetime,
) -> NativeSessionOut | BrowserSessionOut:
    """Render a committed rotation/exchange outcome; refusals carry their Retry-After."""
    if outcome.failure is not None:
        failure = outcome.failure
        raise session_error(failure.status, failure.code, failure.retry_after)
    result = cast(core.SessionResult, outcome.result)
    row = await session.get(AuthSession, result.session_id, populate_existing=True)
    try:
        if row is None:
            raise ValueError("session gone")
        access = core.access_for_session(row, now=now)
    except ValueError:
        if (
            row is not None
            and row.revoked_at is None
            and min(core._utc(row.idle_expires_at), core._utc(row.absolute_expires_at)) <= now
        ):
            # The session ran out between rotation and rendering: sign in, keep data.
            raise session_error(401, "refresh_expired") from None
        # A reuse revocation committed after this rotation: its authority is already dead.
        raise session_error(401, "revoked") from None
    demo = await session.scalar(select(User.is_demo).where(User.id == row.user_id))
    if row.device_id is not None and not demo:
        # The verified client identity on the device row, advisory after commit.
        # Never on the shared demo account: every visitor would see the others' addresses.
        try:
            await security_alerts.touch_device_on_refresh(
                session,
                row.device_id,
                identity=client_identity(request),
                user_agent=request.headers.get("user-agent", ""),
            )
            await session.commit()
        except SQLAlchemyError:
            with contextlib.suppress(Exception):
                await session.rollback()
    return serialize_session(
        request, response, result=result, access_token=access, realm="user", now=now
    )


@router.post(
    "/refresh",
    response_model=TokenPair | SessionOut,
    response_description="Session refreshed.",
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_refresh_guard)],
)
async def refresh(
    req: BrowserRefreshRequest | NativeRefreshRequest | RefreshRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> TokenPair | NativeSessionOut | BrowserSessionOut:
    if select_session_transport(request, realm="user", issuing=True) == "browser":
        return await browser_refresh(req, request, response, session, redis, "user")
    if isinstance(req, BrowserRefreshRequest):
        raise session_error(400, "ambiguous_credentials")
    if get_settings().session_mode == "enforce":
        settings, now = get_settings(), datetime.now(UTC)
        presented = req.refresh_token
        opaque = presented.startswith("dmr1.")
        operation = req.request_id if isinstance(req, NativeRefreshRequest) else None
        if operation is None:
            body = await request.json()
            if isinstance(body, dict) and "request_id" in body:
                # A malformed explicit ID never falls back to old-build compatibility.
                raise session_error(422, "invalid_request_id")
            if settings.legacy_refresh_until is None or now >= settings.legacy_refresh_until:
                # The old-build window is closed: nothing is consumed or cleaned up. A
                # historical JWT gets explicit sign-in; a configuration gap keeps the
                # native vault and queue (refresh_expired).
                if opaque:
                    raise session_error(426, "client_upgrade_required")
                gap = settings.legacy_refresh_until is None
                raise session_error(401, "refresh_expired" if gap else "invalid")
            # Old native builds: a fresh server ID per request coalesces concurrent retries
            # inside the 30 s grace, and cannot claim durable same-operation recovery.
            operation = secrets.token_urlsafe(32)
        # Refresh admission before any credential lock: network, then the located
        # account/session budgets. A refusal spends no credential.
        async with auth_store_transaction():
            reservation = require_auth_admission(
                await auth_admit(redis, purpose="refresh", identity=client_identity(request))
            )
            subject = await _refresh_admission_subject(session, presented, opaque, settings, now)
            if subject is not None:
                reservation = require_auth_admission(
                    await auth_account_admit(
                        redis,
                        reservation,
                        account_key=auth_account_key(subject[0]),
                        session_key=auth_key("refresh-session", subject[1]),
                    )
                )
        if not await auth_finish(redis, reservation, outcome="passed"):
            raise security_store_unavailable()
        policy = core.session_policy(settings, "user")
        if opaque:
            outcome = await core.rotate(
                session,
                presented=presented,
                request_id=operation,
                realm="user",
                transport="native",
                browser=None,
                policy=policy,
                now=now,
                write_reuse_notice=security_alerts.notify_refresh_reuse,
                change_id=req.change_id if isinstance(req, NativeRefreshRequest) else None,
            )
        else:
            outcome = await legacy_sessions.exchange_legacy(
                session,
                presented=presented,
                request_id=operation,
                realm="user",
                transport="native",
                browser=None,
                policy=policy,
                now=now,
            )
        return await _native_refresh_response(session, request, response, outcome, now)
    async with auth_store_transaction():
        reservation = require_auth_admission(
            await auth_admit(
                redis,
                purpose="refresh",
                identity=client_identity(request),
            )
        )
        # Expiry remains last so an expired revoked session cannot retain a vault.
        try:
            payload = decode_token(req.refresh_token, expected_type="refresh", verify_exp=False)
            subject = uuid.UUID(payload["sub"])
            version = int(payload.get("tv", 0))
        except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
            raise session_refused("invalid", "invalid refresh token") from exc
        exp = payload.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, int | float):
            raise session_refused("invalid", "invalid refresh token")
        user = await session.get(User, subject)
        if user is None or not user.is_active:
            raise session_refused("revoked", "inactive or unknown user")
        if version != user.token_version:
            raise session_refused("revoked", "session expired, please sign in again")
        device: UserDevice | None = None
        if payload.get("did"):
            try:
                device_uuid = uuid.UUID(str(payload["did"]))
            except ValueError as exc:
                raise session_refused("invalid", "invalid refresh token") from exc
            # The signed epoch too: a re-sign-in on this install never revives a refresh
            # token copied before its sign-out.
            device = await get_signed_device(session, user.id, device_uuid, payload.get("de"))
        if exp <= datetime.now(tz=UTC).timestamp():
            raise session_refused("refresh_expired", "session expired, please sign in again")
        session_identity = (
            f"{user.id}:{user.token_version}:{device.id}" if device else req.refresh_token
        )
        reservation = require_auth_admission(
            await auth_account_admit(
                redis,
                reservation,
                account_key=auth_account_key(user.email),
                session_key=auth_key("refresh-session", session_identity),
            )
        )
    if not await auth_finish(redis, reservation, outcome="passed"):
        raise security_store_unavailable()
    if device is not None:
        device = await security_alerts.touch_device_on_refresh(
            session,
            device.id,
            identity=client_identity(request),
            user_agent=request.headers.get("user-agent", ""),
        )
        if device is None:
            raise session_refused("device_revoked", "session expired, please sign in again")
    return _issue_tokens(user, device)


# --- Two-factor authentication (TOTP) -------------------------------------


@router.get("/2fa/status", response_model=TwoFAStatus)
async def twofa_status(
    request: Request, current: CurrentUser = Depends(get_current_user), redis=Depends(get_redis)
) -> TwoFAStatus:
    await admit_request(redis, request, "security_read", current=current)
    user = current.user
    return TwoFAStatus(
        enabled=user.totp_enabled,
        recovery_acknowledged=bool(
            user.totp_enabled
            and user.totp_recovery_generation is not None
            and user.totp_recovery_acknowledged_at is not None
        ),
        recovery_codes_remaining=len(json.loads(user.totp_recovery or "[]"))
        if user.totp_enabled
        else 0,
    )


@router.post(
    "/2fa/setup",
    response_model=TwoFASetupResponse,
    responses={
        **SECURITY_HOLD_RESPONSES,
        200: {"description": "A pending secret for 10 minutes; two-factor is not on yet."},
    },
)
async def twofa_setup(
    request: Request,
    req: TwoFASetupRequest | None = None,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> TwoFASetupResponse:
    """Begin enrolment: mint a PENDING secret (ten minutes) + an otpauth URI to scan.

    The enabled factor is never written here; ``/2fa/enable`` promotes the pending secret.
    Enforce requires the current password; prepare still accepts an old client's empty body.
    """
    await require_settled_device(session, current)
    password = req.current_password if req is not None else None
    proof = None
    if _enforced() or password:
        proof = await prepare_reauth(
            redis,
            current,
            request,
            session,
            "factor_setup",
            password,
            None,
            require_factor=False,
            enrollment=True,
            degraded=redis_degraded,
            owner_proof=req,
        )
    else:
        reservation = await admit_authenticated(
            redis, current, request, "factor_setup", enrollment=True
        )
        if not await auth_finish(redis, reservation, outcome="passed"):
            raise security_store_unavailable()
    user = await lock_credential_user(session, current.user_id, token_version=current.token_version)
    if proof is not None:
        await recheck_owner_session(session, current, proof)
        await recheck_reauth(session, user, proof)
    if user.totp_enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "two-factor auth is already enabled")
    secret = totp_lib.generate_secret()
    user.totp_pending_secret = await _enc_totp(secret, user.id)
    user.totp_pending_created_at = datetime.now(UTC)
    await session.commit()
    return TwoFASetupResponse(secret=secret, uri=totp_lib.provisioning_uri(secret, user.email))


def _new_recovery_codes(user: User) -> list[str]:
    """Ten fresh codes replace the whole set; a new generation clears acknowledgement."""
    codes = totp_lib.generate_recovery_codes()
    user.totp_recovery = json.dumps([totp_lib.hash_recovery_code(c) for c in codes])
    user.totp_recovery_generation = uuid.uuid4()
    user.totp_recovery_acknowledged_at = None
    return codes


def _promote_pending(user: User) -> None:
    """Initial enable: the proven pending secret becomes the enabled factor."""
    if user.totp_enabled or user.totp_pending_secret is None:
        raise HTTPException(status.HTTP_409_CONFLICT, FACTOR_CHANGED)
    user.totp_secret = user.totp_pending_secret
    user.totp_pending_secret = None
    user.totp_pending_created_at = None
    user.totp_enabled = True
    user.totp_enabled_at = datetime.now(UTC)


async def _deliver_factor_notice(session: AsyncSession, redis: Any, notice_id: uuid.UUID) -> None:
    """Post-commit, outside every authority lock: project the durable notice to the bell.
    Best-effort; the minute cron retries anything left pending."""
    from app.services import auth_security_notices as notices

    try:
        delivered = await notices.project_security_notice(session, notice_id, now=datetime.now(UTC))
        if delivered is None:
            await session.rollback()
            return
        await session.commit()
    except Exception:  # noqa: BLE001 - delivery never undoes the committed factor change
        with contextlib.suppress(Exception):
            await session.rollback()
        return
    with contextlib.suppress(Exception):
        await notices.after_notice_delivered(session, delivered, redis=redis)


_FACTOR_AUDIT = {
    "twofa_enable": AuditAction.twofa_enable,
    "twofa_disable": AuditAction.twofa_disable,
    "twofa_recovery_reissue": AuditAction.twofa_recovery_reissue,
}


async def _enforced_factor_replacement(
    session: AsyncSession,
    redis: Any,
    request: Request,
    response: Response,
    current: CurrentUser,
    proof: VerifiedReauth,
    *,
    kind: Literal["twofa_enable", "twofa_disable", "twofa_recovery_reissue"],
    apply: Callable[[User], list[str] | None],
    change_id: str | None,
) -> tuple[NativeSessionOut | BrowserSessionOut, list[str] | None, uuid.UUID | None]:
    """Enforce factor change: KMS/password/factor checks ran before any lock. Then this
    tab's context → the account; recheck the caller's session and spend the factor proof
    once; apply the factor change; retire every chain with ONE version bump; enqueue the
    durable notice + audit; publish one replacement session for the calling device. One
    commit; nothing leaves before it. PATs and passkeys are not touched."""
    from app.services import auth_security_notices as notices

    await session.rollback()  # release the reads above; locks start in the shared order
    async with _session_refusals(session):
        context = await _signin_context(session, request, purpose="replace")
        if (context.id if context is not None else None) != current.browser_context_id:
            raise core.SessionRefusal(409, "auth_context_superseded")
        user = await lock_credential_user(
            session, current.user_id, token_version=current.token_version
        )
        await recheck_current_session(session, current)
        await core.refuse_abandoned_change(
            session, session_id=current.session_id, change_id=change_id
        )
        link_epoch = auth_links.auth_credential_epoch(user)
        await recheck_owner_session(session, current, proof)
        now = datetime.now(UTC)
        await recheck_reauth(session, user, proof, now=now)
        codes = apply(user)
        await core.revoke_user_sessions_locked(
            session,
            user=user,
            now=now,
            reason=kind,
            replacement_device_id=current.device_id,
        )
        notice_id = await notices.enqueue_security_notice(
            session,
            user_id=user.id,
            session_id=None,
            kind=kind,
            event_key=notices.factor_event_key(kind, user.id, user.token_version),
            now=now,
        )
        await record_audit(
            session, actor_type=ActorType.user, actor_id=str(user.id), action=_FACTOR_AUDIT[kind]
        )
        email, generation = user.email, user.totp_recovery_generation
        device = (
            await session.get(UserDevice, current.device_id)
            if current.device_id is not None
            else None
        )
        out, _ = await _issue_session(
            session,
            request,
            response,
            user=user,
            context=context,
            device=device,
            replaces=current.session_id,
            change_id=change_id,
        )
    await auth_links.invalidate_auth_links(redis, email=email, credential_epoch=link_epoch)
    await _deliver_factor_notice(session, redis, notice_id)
    return out, codes, generation


@router.post(
    "/2fa/enable",
    response_model=TwoFAEnableResponse,
    responses={
        **_HELD_SESSION_RESPONSES,
        200: {
            "description": (
                "Two-factor on, or recovery codes replaced: ten codes, their generation and "
                "the caller's replacement session: in enforce always, in prepare a fresh "
                "token pair on the initial enable."
            )
        },
    },
    dependencies=[Depends(patient_replacement_guard)],
)
async def twofa_enable(
    req: TwoFAEnableRequest,
    request: Request,
    response: Response,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> TwoFAEnableResponse | JSONResponse:
    """Initial enable (pending secret + password) or, on an enabled account, the explicit
    "Get new recovery codes" reissue (password + current factor). Returns codes once.

    Enforce: one transaction spends the proof, retires every session with one version bump,
    enqueues the notice and returns the caller's replacement ``session``. Prepare, initial
    enable: the same retirement of every other session and the same notice, then a fresh token
    pair for the calling device as ``session``; the reissue returns no session."""
    initial = not current.user.totp_enabled
    if not initial:
        await require_settled_device(session, current)  # the recovery-code reissue
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "factor_change",
        req.current_password,
        req.code,
        require_factor=True,
        degraded=redis_degraded,
        owner_proof=req,
        factor_source="pending" if initial else "enabled",
    )

    def apply(user: User) -> list[str]:
        if initial:
            _promote_pending(user)
        elif not user.totp_enabled:
            raise HTTPException(status.HTTP_409_CONFLICT, FACTOR_CHANGED)
        return _new_recovery_codes(user)

    if _enforced():
        out, codes, generation = await _enforced_factor_replacement(
            session,
            redis,
            request,
            response,
            current,
            proof,
            kind="twofa_enable" if initial else "twofa_recovery_reissue",
            apply=apply,
            change_id=req.change_id,
        )
        return _session_json(
            response,
            TwoFAEnableResponse(
                recovery_codes=cast(list[str], codes),
                recovery_generation=cast(uuid.UUID, generation),
                session=out,
            ),
            status_code=status.HTTP_200_OK,
        )
    # get_current_user already checked the device. Load it only to bind the new pair.
    device: UserDevice | None = None
    if initial and current.device_id is not None:
        device = await session.get(UserDevice, current.device_id)
    user = await lock_credential_user(session, current.user_id, token_version=current.token_version)
    link_epoch = auth_links.auth_credential_epoch(user)
    await recheck_owner_session(session, current, proof)
    await recheck_reauth(session, user, proof)
    codes = apply(user)
    notice_id: uuid.UUID | None = None
    if initial:
        from app.services import auth_security_notices as notices

        # As in enforce: turning the factor on ends every other session. One version
        # bump, and every other device is signed out with its epoch raised; the session-state
        # locks follow the credential-user lock, the shared order. PATs and passkeys stay.
        now = datetime.now(UTC)
        await core.revoke_user_sessions_locked(
            session,
            user=user,
            now=now,
            reason="twofa_enable",
            replacement_device_id=current.device_id,
        )
        # And the same durable notice, in the cut's transaction, so the owner's other
        # devices learn why they were signed out.
        notice_id = await notices.enqueue_security_notice(
            session,
            user_id=user.id,
            session_id=None,
            kind="twofa_enable",
            event_key=notices.factor_event_key("twofa_enable", user.id, user.token_version),
            now=now,
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.twofa_enable if initial else AuditAction.twofa_recovery_reissue,
    )
    # Commit BEFORE handing out the pair (as change_password does): a pair carrying the new
    # token_version is refused until the bump is durable.
    await session.commit()
    out = TwoFAEnableResponse(
        recovery_codes=codes,
        recovery_generation=cast(uuid.UUID, user.totp_recovery_generation),
        # The bump ended the caller's own pair too; a fresh one keeps this device signed in.
        session=_issue_tokens(user, device) if initial else None,
    )
    await auth_links.invalidate_auth_links(redis, email=user.email, credential_epoch=link_epoch)
    if notice_id is not None:
        await _deliver_factor_notice(session, redis, notice_id)
    return out


@router.post(
    "/2fa/recovery/acknowledge",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        204: {"description": "Recovery-code saving acknowledged"},
        409: {"model": RecoveryCodesReplacedError, "description": "Recovery codes replaced"},
        422: {
            "description": "Invalid acknowledgement",
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/HTTPValidationError"}}
            },
        },
    },
)
async def twofa_recovery_acknowledge(
    req: TwoFARecoveryAcknowledgeRequest,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Record the owner's acknowledgement of this generation, not proof of safe storage."""
    await admit_request(redis, request, "recovery_acknowledge", current=current)
    user = await lock_credential_user(session, current.user_id, token_version=current.token_version)
    if not user.totp_enabled or user.totp_recovery_generation != req.recovery_generation:
        raise HTTPException(status.HTTP_409_CONFLICT, "recovery_codes_replaced")
    if user.totp_recovery_acknowledged_at is None:
        user.totp_recovery_acknowledged_at = datetime.now(UTC)
    await session.commit()


@router.post(
    "/2fa/disable",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    responses={
        **_HELD_SESSION_RESPONSES,
        200: {
            "model": TwoFADisableResponse,
            "description": "Enforce: two-factor is off; the caller's replacement session.",
        },
        204: {"description": "Prepare: two-factor is off."},
    },
    dependencies=[Depends(patient_replacement_guard)],
)
async def twofa_disable(
    req: TwoFACodeRequest,
    request: Request,
    response: Response,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> JSONResponse | None:
    """Turn off 2FA with a current code (or a recovery code). Enforce also requires the
    current password and answers 200 with the caller's replacement ``session``."""
    await require_settled_device(session, current)
    if _enforced() and not current.user.totp_enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "two-factor auth is not turned on")
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "factor_change",
        req.current_password,
        req.code,
        require_password=_enforced(),
        degraded=redis_degraded,
        owner_proof=req,
    )

    def apply(user: User) -> None:
        if _enforced() and not user.totp_enabled:
            raise HTTPException(status.HTTP_409_CONFLICT, FACTOR_CHANGED)
        clear_factor(user)

    if _enforced():
        out, _, _ = await _enforced_factor_replacement(
            session,
            redis,
            request,
            response,
            current,
            proof,
            kind="twofa_disable",
            apply=apply,
            change_id=req.change_id,
        )
        return _session_json(
            response, TwoFADisableResponse(session=out), status_code=status.HTTP_200_OK
        )
    user = await lock_credential_user(session, current.user_id, token_version=current.token_version)
    link_epoch = auth_links.auth_credential_epoch(user)
    await recheck_owner_session(session, current, proof)
    await recheck_reauth(session, user, proof)
    had_factor = user.totp_enabled
    apply(user)
    # Prepare answers 204 with no factor to clear, and that is no credential change.
    if had_factor:
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(user.id),
            action=AuditAction.twofa_disable,
        )
    await session.commit()
    await auth_links.invalidate_auth_links(redis, email=user.email, credential_epoch=link_epoch)
    return None


@router.post(
    "/2fa/verify",
    response_model=TokenPair | SessionOut,
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_issuer_guard)],
    response_description="Successful sign-in flow result.",
)
async def twofa_verify(
    req: TwoFAVerifyRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> TokenPair | NativeSessionOut | BrowserSessionOut:
    """Second login step: exchange the password-step challenge + an OTP for tokens."""
    user = None
    owner = None
    context = None
    try:
        signed_owner = (
            decode_token(req.challenge, expected_type="twofa").get("owner_attempt") is True
        )
    except (jwt.PyJWTError, ValueError, TypeError):
        signed_owner = False
    admitted = False
    alert = False
    try:
        async with auth_store_transaction():
            if signed_owner:
                await admission._admit_global(redis)
            else:
                reservation = require_auth_admission(
                    await auth_admit(redis, purpose="factor", identity=client_identity(request))
                )
            admitted = True
            try:
                payload = decode_token(req.challenge, expected_type="twofa")
                subject = uuid.UUID(payload["sub"])
                jti = payload["jti"]
                if not isinstance(jti, str) or len(jti) != 32 or uuid.UUID(hex=jti).hex != jti:
                    raise ValueError("invalid jti")
                version = int(payload.get("tv", 0))
                remaining = min(300, int(payload["exp"] - datetime.now(tz=UTC).timestamp()))
                if remaining < 1:
                    raise ValueError("expired challenge")
            except (jwt.PyJWTError, ValueError, TypeError, KeyError):
                raise HTTPException(400, "challenge expired, sign in again") from None
            user = await session.get(User, subject)
            if user is None or not user.totp_enabled or not user.is_active:
                raise HTTPException(400, "invalid challenge")
            if version != user.token_version:
                raise HTTPException(400, "session expired, sign in again")
            if redis_degraded:
                raise security_store_unavailable()
            if signed_owner:
                owner = await auth_links.claim_owner_factor(
                    redis, user=user, jti=jti, remaining=remaining
                )
                reservation = owner.reservation
            else:
                reservation = require_auth_admission(
                    await auth_account_admit(
                        redis,
                        reservation,
                        account_key=auth_account_key(user.email),
                        ceremony_key=auth_key("factor-jti", jti),
                        ceremony_ttl=remaining,
                    )
                )
        before = (user.password_hash, user.totp_secret)
        factor_proof = check_factor(
            user,
            req.code,
            decrypted_secret=await _dec_totp_or_cancel(
                redis, reservation, user.totp_secret, user.id
            )
            if user.totp_secret
            else None,
            source="enabled",
            now=datetime.now(UTC),
        )
        valid = factor_proof is not None
        async with auth_store_transaction():
            if not await auth_finish(redis, reservation, outcome="complete" if valid else "failed"):
                raise security_store_unavailable()
            if not valid:
                alert = await auth_factor_alert(redis, reservation)
        if not valid:
            raise HTTPException(400, "invalid code")
        if _enforced():
            # Context before account; a refusal here is SessionRefusal, not a factor failure.
            context = await _signin_context(session, request, purpose="signin")
        user = await lock_credential_user(session, subject, token_version=version)
        if owner is not None:
            auth_links.recheck_owner(user, owner)
        if (
            not user.is_active
            or not user.totp_enabled
            or (user.password_hash, user.totp_secret) != before
        ):
            raise HTTPException(400, "challenge expired, sign in again")
        link_epoch = auth_links.auth_credential_epoch(user)
        # Spend the proof once, with the sign-in (enforce: the TOTP step too). Another
        # proof may have spent this recovery code while we waited for the lock.
        try:
            await consume_factor(
                session, user=user, proof=cast(FactorProof, factor_proof), now=datetime.now(UTC)
            )
        except HTTPException as exc:
            if exc.status_code == 409 or exc.detail == RECOVERY_USED:
                raise HTTPException(400, "invalid code") from None
            raise
    except core.SessionRefusal as refusal:
        # A superseded browser context is not a failed factor: no failure audit, nothing
        # consumed; render only after rollback.
        await session.rollback()
        raise _refusal_error(refusal) from None
    except HTTPException as exc:
        if not admitted:
            raise
        audit_user_id = user.id if user is not None else None
        if exc.status_code == 400 and exc.detail == "invalid code":
            emit(SignalKind.TWOFA_FAILED, request=request, user_id=audit_user_id)
        if exc.status_code == 503:
            # An admission timeout may cancel its bounded SQL lookup too. Recover
            # that read transaction before auditing, preserving the retryable refusal.
            await session.rollback()
        await record_audit(
            session,
            actor_type=ActorType.user if audit_user_id is not None else ActorType.system,
            actor_id=str(audit_user_id) if audit_user_id is not None else "unauthenticated",
            action=AuditAction.twofa_verify_failed,
        )
        await session.commit()
        if alert and user is not None:
            security_alerts.spawn_credential_alert(user, "twofa_failed")
        raise
    if _enforced():
        # The recovery-hash consumption above commits with the session, or not at all.
        user_id = user.id
        async with _session_refusals(session):
            out = await _enforced_signin(session, redis, request, response, user, context)
        await auth_links.invalidate_changed_auth_links(
            redis, cast(User, await session.get(User, user_id, populate_existing=True)), link_epoch
        )
        return out
    device = await _finalize_signin(session, redis, request, user)
    await auth_links.invalidate_changed_auth_links(redis, user, link_epoch)
    return _issue_tokens(user, device)


@router.post(
    "/change-password",
    response_model=TokenPair | SessionOut,
    responses={
        **SESSION_ERROR_RESPONSES,
        422: {
            "model": PasswordPolicyErrorOut,
            "description": "Refused: password policy, account policy or request validation",
        },
    },
    dependencies=[Depends(patient_replacement_guard)],
    response_description="Successful sign-in flow result.",
)
async def change_password(
    req: ChangePasswordRequest,
    request: Request,
    response: Response,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> TokenPair | NativeSessionOut | BrowserSessionOut:
    """Change the signed-in user's password after verifying the current one.

    Auth-only: the password is not part of the key hierarchy, so nothing
    encrypted is re-wrapped. Bumping token_version invalidates every existing
    access & refresh token, so a password change logs out all other sessions.

    The CALLER gets a fresh pair to keep this signed-in session: the bump kills its own
    tokens too, and its next 401 would otherwise read as the server ending the session —
    which on mobile signs out and wipes the offline vault and queue.
    """
    # get_current_user already checked the device. Load it only to bind the new pair;
    # legacy tokens keep getting a device-less pair.
    if get_settings().tno_mode == "enforce" or current.user.opaque_record is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "opaque_required",
                "message": "This account uses OPAQUE authentication.",
            },
        )
    device: UserDevice | None = None
    if current.device_id is not None:
        device = await session.get(UserDevice, current.device_id)
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "credential_change",
        req.current_password,
        None,
        require_factor=False,
        owner_proof=req,
    )
    await screen_new_password(
        req.new_password,
        email=current.user.email,
        display_name=current.user.display_name,
        field="new_password",
    )
    password_hash = await hash_password_async(req.new_password)
    if _enforced():
        return await _enforced_password_replacement(
            session, redis, request, response, current, proof, req, password_hash
        )
    user = await lock_credential_user(session, current.user_id, token_version=current.token_version)
    link_epoch = auth_links.auth_credential_epoch(user)
    await recheck_owner_session(session, current, proof)
    await recheck_reauth(session, user, proof)
    check_new_password(
        req.new_password, email=user.email, display_name=user.display_name, field="new_password"
    )
    user.password_hash = password_hash
    user.token_version += 1  # invalidate all existing tokens
    await reset_hold.cancel_hold(session, user.id, reason=reset_hold.CANCELLED_BY_PASSWORD_CHANGE)
    await ev.discard_user_challenges(session, user.id)  # a pending email change ends
    # A password change is a security event that must also kill any personal access
    # tokens (PATs aren't covered by token_version).
    await revoke_all_for_user(
        session, user.id, principal=current.principal, reason="password change"
    )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.password_change,
    )
    # The new pair keeps the calling device's binding (``device`` above): a pair without
    # ``did`` would refresh until it expires, dodging "sign out this device".
    # Commit BEFORE handing out the pair (as register does): get_session commits in dependency
    # teardown, and a pair carrying the new token_version is refused until the bump is durable.
    await session.commit()
    await auth_links.invalidate_auth_links(redis, email=user.email, credential_epoch=link_epoch)
    return _issue_tokens(user, device)


async def _enforced_password_replacement(
    session: AsyncSession,
    redis: Any,
    request: Request,
    response: Response,
    current: CurrentUser,
    proof: VerifiedReauth,
    req: ChangePasswordRequest,
    password_hash: str,
) -> NativeSessionOut | BrowserSessionOut:
    """Enforce password replacement: the KDF ran before any lock. Then this tab's active
    context → the account; recheck the proof and the caller's own session; retire every
    chain and envelope with ONE version bump; publish one replacement session for the
    calling device. One commit; nothing credential-bearing leaves before it."""
    await session.rollback()  # release the reads above; locks start in the shared order
    async with _session_refusals(session):
        context = await _signin_context(session, request, purpose="replace")
        if (context.id if context is not None else None) != current.browser_context_id:
            raise core.SessionRefusal(409, "auth_context_superseded")
        user = await lock_credential_user(
            session, current.user_id, token_version=current.token_version
        )
        await recheck_current_session(session, current)
        await core.refuse_abandoned_change(
            session, session_id=current.session_id, change_id=req.change_id
        )
        link_epoch = auth_links.auth_credential_epoch(user)
        await recheck_owner_session(session, current, proof)
        await recheck_reauth(session, user, proof)
        check_new_password(
            req.new_password, email=user.email, display_name=user.display_name, field="new_password"
        )
        await core.revoke_user_sessions_locked(
            session,
            user=user,
            now=datetime.now(UTC),
            reason="password_change",
            replacement_device_id=current.device_id,
        )
        user.password_hash = password_hash
        await reset_hold.cancel_hold(
            session, user.id, reason=reset_hold.CANCELLED_BY_PASSWORD_CHANGE
        )
        await ev.discard_user_challenges(session, user.id)  # a pending email change ends
        # PATs aren't covered by token_version; passkeys stay.
        await revoke_all_for_user(
            session, user.id, principal=current.principal, reason="password change"
        )
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(user.id),
            action=AuditAction.password_change,
        )
        email = user.email
        device = (
            await session.get(UserDevice, current.device_id)
            if current.device_id is not None
            else None
        )
        out, _ = await _issue_session(
            session,
            request,
            response,
            user=user,
            context=context,
            device=device,
            replaces=current.session_id,
            change_id=req.change_id,
        )
    await auth_links.invalidate_auth_links(redis, email=email, credential_epoch=link_epoch)
    return out


def _spawn_email_changed_notices(
    old_email: str, new_email: str, user_id: object, rescue_token: str
) -> None:
    undo = rescue_url(rescue_token)
    for to, subject, body in (
        (
            old_email,
            "Your DossierMD email was changed",
            "The sign-in email on your DossierMD account was just changed to a new address.\n\n"
            f"If you didn't do this, undo it within 72 hours: {undo}",
        ),
        (
            new_email,
            "Your DossierMD email address",
            "This address is now the sign-in email for your DossierMD account. "
            "Please sign in with it from now on.",
        ),
    ):
        # Best-effort: spawn_email logs a failed send and never raises.
        spawn_email(
            send_email(
                MailIntent("security", to, str(uuid4()), user_id, None), subject=subject, text=body
            )
        )


async def _spawn_change_mail(session: AsyncSession, issued: ev.IssuedChallenge) -> None:
    """After commit, send a code for a free target or a notice for a taken one."""
    taken = (
        await session.execute(select(User).where(User.email == issued.challenge.email))
    ).scalar_one_or_none()
    if taken is None and not await email_reserved(
        session, issued.challenge.email, holder=issued.challenge.user_id
    ):
        ev.spawn_code_mail(issued)
    else:
        ev.spawn_change_target_taken_mail(issued.challenge.email, reservation=issued.reservation)


@router.post(
    "/change-email",
    response_model=None,
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        **SECURITY_HOLD_RESPONSES,
        202: {
            "model": ChangeEmailStartOut,
            "description": (
                "Verification on: a code was sent to the new address if it can be used; "
                "identical either way."
            ),
        },
    },
)
async def change_email(
    req: ChangeEmailRequest,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> JSONResponse | None:
    """Change the signed-in user's account (sign-in) email after verifying the current password.

    With verification on, send a code to the new address and keep the current sign-in until
    confirmation. With verification off, switch immediately and bump ``token_version`` so
    every session signs in again. Both paths notify the OLD and NEW addresses after the switch.
    """
    from app.api.opaque_auth import (
        OPAQUE_NOT_ENROLLED,
        STALE_CREDENTIAL_VERSION,
        apply_email_rebind,
        email_rebind,
        mark_owner_escrow_stale,
    )

    # The OPAQUE record proves the address with the password: it is rebuilt on the device
    # under the new address and changes with it, proved by this request's own KE3.
    rebind = None
    if current.user.opaque_record is not None:
        if req.opaque_rebind is None:
            raise HTTPException(status.HTTP_409_CONFLICT, OPAQUE_REBIND_REQUIRED)
        # The new record replaces the password, so the old one must be proved here, whatever
        # second factor comes with it: both the ceremony and its KE3.
        if reauth_opaque(req) is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, OPAQUE_PROOF_REQUIRED)
        rebind = email_rebind(req.opaque_rebind.model_dump(), current.user)
    elif req.opaque_rebind is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, OPAQUE_NOT_ENROLLED)
    await require_settled_device(session, current)
    membership_proof = set(
        await session.scalars(
            select(Membership.family_id).where(Membership.user_id == current.user_id)
        )
    )
    email_proof = current.user.email
    # The sign-in address is a way back in: the enrolled factor is asked for, a TOTP code or
    # (on a passkey-only account) a ``reauth`` assertion, as on every re-auth form.
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "credential_change",
        req.current_password,
        req.totp_code,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
        mail_intent=MailIntent("verification", req.new_email, str(uuid4()), current.user_id)
        if ev.verification_enabled()
        else None,
    )
    mail_reservation = proof.mail_reservation
    await session.rollback()
    # Freeze the entire family set before challenge writes or user/roster changes.
    try:
        await lock_user_inbound_families(session, current.user_id)
    except LookupError:
        raise session_refused("revoked", "session expired, please sign in again") from None
    await refresh_current_user(session, current)
    user = await lock_credential_user(session, current.user_id, token_version=current.token_version)
    if (
        set(
            await session.scalars(
                select(Membership.family_id).where(Membership.user_id == current.user_id)
            )
        )
        != membership_proof
    ):
        raise HTTPException(409, "Your family access changed. Please try again.")
    if user.is_demo:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "the demo account can't change its email")
    if (user.opaque_record is not None) != (rebind is not None):
        raise HTTPException(409, "Your sign-in settings changed. Please try again.")
    await recheck_owner_session(session, current, proof)
    link_epoch = auth_links.auth_credential_epoch(user)
    await recheck_reauth(session, user, proof)
    if user.email != email_proof:
        raise HTTPException(409, "Your sign-in settings changed. Please try again.")
    old_email = user.email
    new_email = req.new_email
    if new_email == old_email:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "that's already your email address")
    if rebind is not None and rebind.cred_version != user.opaque_cred_version + 1:
        raise HTTPException(status.HTTP_409_CONFLICT, STALE_CREDENTIAL_VERSION)
    if ev.verification_enabled():
        issued = await ev.issue_challenge(
            session,
            purpose=ev.ChallengePurpose.change,
            reservation=mail_reservation,
            email=new_email,
            user_id=current.user_id,
            # The link needs no session, so bind it to the credentials it started under,
            # as they stand after the proof (spending a recovery code changes them).
            payload={
                "credential_epoch": auth_links.auth_credential_epoch(user),
                **({"opaque_rebind": rebind.as_payload()} if rebind is not None else {}),
            },
        )
        await session.commit()
        await auth_links.invalidate_changed_auth_links(redis, user, link_epoch)
        await _spawn_change_mail(session, issued)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=ChangeEmailStartOut(pending_email=new_email).model_dump(mode="json"),
        )
    taken = (
        await session.execute(select(User).where(User.email == new_email))
    ).scalar_one_or_none()
    if taken is not None or await email_reserved(session, new_email, holder=user.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "that email is already in use")
    family_ids = await ev.clear_pending_elevations(session, current.user_id)
    # Sealed emergency grants name this login's address; they need new keys now.
    from app.services.breakglass import mark_creator_grants_for_rekey

    await mark_creator_grants_for_rekey(session, current.user_id)
    await mark_owner_escrow_stale(session, current.user_id)
    user.email = new_email
    if rebind is not None:
        apply_email_rebind(user, rebind)
    user.email_verified_at = None  # unproven: verification is off
    await reset_hold.cancel_hold(session, user.id, reason=reset_hold.CANCELLED_BY_EMAIL_CHANGE)
    rescue_token = await issue_rescue_link(session, user, "email_change", restore_email=old_email)
    if _enforced():
        # Retire every chain and retry envelope, with the one version bump.
        await core.revoke_user_sessions_locked(
            session, user=user, now=datetime.now(UTC), reason="email_change"
        )
    else:
        user.token_version += 1  # invalidate all sessions; re-login with the new address
    await revoke_all_for_user(
        session, current.user_id, principal=current.principal, reason="email change"
    )
    await ev.discard_user_challenges(session, current.user_id)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user_id),
        action=AuditAction.email_change,
        reason="email changed",
    )
    # Commit, THEN mail — spawned, not awaited. An awaited send held the response for as long
    # as SMTP took (15 s per socket operation), past the client's deadline, so a change that
    # had gone through (and revoked this session) was reported to the user as a failure.
    # Committing first means neither notice can announce a change that then fails to commit.
    await session.commit()
    await auth_links.invalidate_auth_links(redis, email=email_proof, credential_epoch=link_epoch)
    _spawn_email_changed_notices(old_email, new_email, user.id, rescue_token)
    for family_id in family_ids:
        await publish_change(redis, family_id, "memberships")
    await publish_user_change(redis, user.id, "profile")
    return None


@router.post("/request-reset", status_code=status.HTTP_204_NO_CONTENT)
async def request_password_reset(
    req: RequestResetRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Email a password-reset link. Always returns 204 (never reveals whether the
    email has an account). The link carries a short-lived, single-use token."""
    async with auth_store_transaction():
        has_evidence = req.prior_mail_token is not None or req.prior_signin_code is not None
        evidence = None
        user = None
        reservation = None
        user_id = None
        if has_evidence:
            await admission._admit_global(redis)
            candidate = await auth_links._lookup(
                redis,
                token=req.prior_mail_token,
                code=req.prior_signin_code,
                account_key=auth_account_key(req.email),
            )
            if candidate is not None:
                user = await session.scalar(select(User).where(User.email == req.email))
            if user is not None and user.is_active and not user.is_demo:
                evidence = await auth_links.verify_resend_evidence(
                    redis,
                    email=user.email,
                    credential_epoch=auth_links.auth_credential_epoch(user),
                    email_epoch=auth_links.auth_email_epoch(user.email),
                    prior_mail_token=req.prior_mail_token,
                    prior_signin_code=req.prior_signin_code,
                )
            if evidence is None:
                await admission.network_guess_admit(
                    redis, purpose="request_reset", identity=client_identity(request)
                )
                return
            await auth_links.protected_admit(
                redis, account_key=evidence.account_key, identity=client_identity(request)
            )
        else:
            await admit_request(redis, request, "request_reset")
        try:
            reservation = (
                await auth_links.reserve_inbox_reset(evidence, dedupe_id=uuid4().hex)
                if evidence is not None
                else await reserve_auth_email(
                    MailIntent("access", req.email, uuid4().hex), redis=redis
                )
            )
        except HTTPException as exc:
            if exc.status_code != 429:
                raise security_store_unavailable() from None
        if user is None:
            user = await session.scalar(select(User).where(User.email == req.email))
        if user is None or not user.is_demo:
            emit(
                SignalKind.RESET_REQUESTED,
                request=request,
                user_id=user.id if user else None,
                subject=None if user else req.email,
            )
        if user is not None and user.is_active and not user.is_demo:
            user_id = user.id
            epoch = auth_links.auth_credential_epoch(user)

    # Past admission: one row, whether or not the mail budget or the account lets a mail go.
    await _record_auth_signal(session, AuditAction.password_reset_requested, user_id)
    if user_id is None or reservation is None:
        return
    spawn_email(
        password_reset.deliver_reset_mail(
            redis, user_id=user_id, epoch=epoch, reservation=reservation
        ),
        label="password-reset",
    )


def held_reset_response(held: reset_hold.HeldReset) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=PasswordResetHeldOut(release_at=held.release_at).model_dump(mode="json"),
    )


async def reject_enforce_reset_body(request: Request) -> None:
    """In enforce mode a reset link is a fragment opened into a handle
    (``/capabilities/reset/confirm``); the raw body token is the retired transport and gets
    the fixed 410 before the body is parsed. Prepare mode keeps it: its reset authority is
    not hash-indexed and cannot open as a handle."""
    if _enforced():
        raise legacy_link_retired_error()


@router.post(
    "/reset-password",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    dependencies=[Depends(reject_enforce_reset_body)],
    responses={
        **RETIRED_RESPONSES,
        202: {
            "model": PasswordResetHeldOut,
            "description": "Held: nothing has changed yet (a passkey and no authenticator app).",
        },
        204: {"description": "Password replaced. No session is issued; sign in again."},
        422: {
            "model": PasswordPolicyErrorOut,
            "description": "Refused: password policy, account policy or request validation",
        },
    },
)
async def reset_password(
    req: ResetPasswordRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> JSONResponse | None:
    """Prepare mode only (enforce answers 410 first): set a new password from a reset
    token and revoke sessions; sign-in is a separate step. An inbox-only proof (a passkey
    and no TOTP) spends the link and only places a hold."""
    if get_settings().tno_mode == "enforce":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "opaque_required",
                "message": "This account uses OPAQUE authentication.",
            },
        )
    async with auth_store_transaction():
        await admission._admit_global(redis)
        user = None
        payload = {}
        record = None
        try:
            payload = decode_token(req.token, expected_type="reset")
            subject = uuid.UUID(payload["sub"])
        except (jwt.PyJWTError, ValueError, KeyError, TypeError):
            subject = None
        if subject is not None:
            user = await session.get(User, subject)
        live = (
            user is not None
            and user.is_active
            and not user.is_demo
            and payload.get("pwf") == _pw_fingerprint(user)
        )
        if live and payload.get("mail_ref") is True:
            record = await auth_links._lookup(redis, token=req.token, live=True, purpose="reset")
            live = bool(
                record
                and record["purpose"] == "reset"
                and not record.get("used")
                and record["credential_epoch"] == auth_links.auth_credential_epoch(user)
            )
        if user is None or not live:
            await network_guess_admit(
                redis, purpose="reset_password", identity=client_identity(request)
            )
            raise HTTPException(400, "this reset link is invalid or has expired")
        if user.opaque_record is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "code": "opaque_required",
                    "message": "This account uses OPAQUE authentication.",
                },
            )
    snapshot = (user.password_hash, user.token_version)
    reset_epoch = auth_links.auth_credential_epoch(user)
    await screen_new_password(
        req.new_password, email=user.email, display_name=user.display_name, field="new_password"
    )
    password_hash = await hash_password_async(req.new_password)
    # A hold leaves the password unchanged, so the fingerprint can't void this link: spend its
    # mail record, before the lock (no Redis under it). A link with no record can't be spent.
    hold_expected = await reset_hold.needs_reset_hold(session, user)
    if hold_expected and not await auth_links.consume_reset_mail(redis, record):
        raise HTTPException(400, "this reset link has already been used")
    user = await lock_credential_user(session, user.id, token_version=snapshot[1])
    if (user.password_hash, user.token_version) != snapshot or (
        payload.get("mail_ref") is True and auth_links.auth_credential_epoch(user) != reset_epoch
    ):
        raise HTTPException(400, "this reset link has already been used")
    check_new_password(
        req.new_password, email=user.email, display_name=user.display_name, field="new_password"
    )
    if await reset_hold.needs_reset_hold(session, user):
        if not hold_expected:  # a passkey arrived since the link was checked: retry
            raise HTTPException(400, "this reset link has already been used")
        user_id = user.id
        held = await reset_hold.place_hold_locked(
            session, user, password_hash=password_hash, now=datetime.now(UTC)
        )
        await session.commit()
        await reset_hold.notify_hold_placed(session, redis, user_id=user_id, held=held)
        return held_reset_response(held)
    user.password_hash = password_hash
    user.token_version += 1  # invalidate all existing tokens after a reset
    await ev.discard_user_challenges(session, user.id)  # a pending email change ends
    family_ids = []
    email_proven = user.email_verified_at is None and payload.get("em") == _email_fingerprint(
        user.email
    )
    if email_proven:
        user.email_verified_at = datetime.now(UTC)  # following the emailed link proved the inbox
        family_ids = list(
            await session.scalars(select(Membership.family_id).where(Membership.user_id == user.id))
        )
    await revoke_all_for_user(
        session, user.id, principal=Principal.user(str(user.id)), reason="password reset"
    )
    await revoke_all_passkeys(session, user.id)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.password_change,
        reason="reset",
    )
    await session.commit()
    emit(SignalKind.RESET_COMPLETED, request=request, user_id=user.id)
    await auth_links.invalidate_auth_links(redis, email=user.email, credential_epoch=reset_epoch)
    for family_id in family_ids:
        await publish_change(redis, family_id, "memberships")
    if email_proven:
        await publish_user_change(redis, user.id, "profile")
    return None


_PASSKEY_FACTOR_FAILED = "Could not verify that passkey. Try again."


RESET_HOLD_PROOF_REQUIRED = {
    "code": "reauth_required",
    "message": "Enter your password or use a passkey to cancel the reset.",
}
RESET_HOLD_PASSKEY_TOO_NEW = {
    "code": "passkey_too_new",
    "message": (
        "That passkey was added after the reset was requested. Use your password or an "
        "older passkey."
    ),
}


@router.delete(
    "/reset-hold",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={204: {"description": "No password reset is waiting."}},
)
async def cancel_reset_hold(
    request: Request,
    req: Annotated[ResetHoldCancelRequest | None, Body()] = None,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> None:
    """Cancel a waiting password reset. The password hasn't changed, and nothing else does.

    A session alone is not enough, or a passkey an attacker added
    could keep the owner's reset from ever applying. The proof must predate the hold: the
    current password (a password change cancels the hold anyway), or a passkey created
    before the reset was requested."""
    passkey = reauth_passkey(req)
    # The current credential of a zero-knowledge account, proved without sending it. The hold
    # leaves the credential unchanged, so this proof predates it like the password does.
    opaque = reauth_opaque(req) if current.user.opaque_record is not None else None
    # Fail closed: a body that names neither proof (whatever the schema let through) never
    # reaches a re-auth that requires nothing.
    if req is None or (req.current_password is None and passkey is None and opaque is None):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_HOLD_PROOF_REQUIRED)
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "credential_change",
        req.current_password,
        None,
        require_password=req.current_password is not None or opaque is not None,
        require_factor=False,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=passkey,
    )
    if req.current_password is None and proof.passkey is None and opaque is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_HOLD_PROOF_REQUIRED)
    user = await lock_credential_user(session, current.user_id, token_version=current.token_version)
    await recheck_owner_session(session, current, proof)
    await recheck_reauth(session, user, proof)
    if proof.passkey is not None:
        hold_created = await session.scalar(
            select(PasswordResetHold.created_at).where(PasswordResetHold.user_id == user.id)
        )
        used_created = await session.scalar(
            select(WebauthnCredential.created_at).where(
                WebauthnCredential.id == proof.passkey.credential_id
            )
        )
        if (
            hold_created is not None
            and used_created is not None
            and _as_utc(used_created) >= _as_utc(hold_created)
        ):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_HOLD_PASSKEY_TOO_NEW)
    # ``cancel_hold`` queues, in this transaction, the durable end of each recovery-service
    # hold it lets go of. Commit the cancel FIRST: a recovery-service outage must never roll
    # it back, or the requester could still release at hour 72 (the rescue link does the same).
    cancelled = await reset_hold.cancel_hold(
        session, current.user_id, reason=reset_hold.CANCELLED_BY_OWNER
    )
    await session.commit()
    from app.services.recovery_hold_cancels import send_hold_ends
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    # After the commit, with no transaction or lock held. Should this fail, the minute cron
    # sends the queued ends until the recovery service acknowledges them.
    await send_hold_ends(session, user_id=current.user_id)
    try:
        await get_recovery_hsm_client().cancel_user_holds(current.user_id, reason="owner_cancelled")
    except Exception as exc:  # noqa: BLE001 - best effort; the queued ends are durable
        logger.warning("recovery_hsm.cancel_user_holds_failed error=%s", type(exc).__name__)
    if cancelled:
        with contextlib.suppress(Exception):  # realtime is best-effort
            await publish_user_change(redis, current.user_id, "profile")


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


@router.post(
    "/rescue",
    response_model=AccountRescueOut,
    response_model_exclude_none=True,
    responses={
        400: {"description": "The link is invalid, consumed or expired."},
        409: {"description": "The address to restore belongs to another account."},
    },
)
async def rescue_account(
    req: AccountRescueRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> AccountRescueOut:
    """A mailed "this wasn't me" link, pressed on the /secure-account page. POST only: a mail
    scanner's GET of the page does nothing. No session is issued."""
    return await redeem_rescue_link(session, redis, request, req.token)


async def _passkey_factor_subject(session: AsyncSession, challenge: str) -> tuple[User, str, int]:
    """The live account behind a signed factor challenge, or the factor route's fixed 400s."""
    try:
        payload = decode_token(challenge, expected_type="passkey_factor")
        subject = uuid.UUID(payload["sub"])
        jti = payload["jti"]
        if not isinstance(jti, str) or len(jti) != 32 or uuid.UUID(hex=jti).hex != jti:
            raise ValueError("invalid jti")
        remaining = min(300, int(payload["exp"] - datetime.now(tz=UTC).timestamp()))
        if remaining < 1:
            raise ValueError("expired challenge")
    except (jwt.PyJWTError, ValueError, TypeError, KeyError):
        raise HTTPException(400, "challenge expired, sign in again") from None
    user = await session.get(User, subject)
    if user is None or not user.is_active or not await passkey_is_only_factor(session, user):
        raise HTTPException(400, "invalid challenge")
    if int(payload.get("tv", 0)) != user.token_version:
        raise HTTPException(400, "session expired, sign in again")
    return user, jti, remaining


@router.post("/passkey-factor/begin", response_model=PasskeyFactorOptionsOut)
async def passkey_factor_begin(
    req: PasskeyFactorBeginRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> PasskeyFactorOptionsOut:
    """Options for the passkey check a correct password asked for. Only that password's signed
    challenge opens a ceremony, and ``allowCredentials`` lists only that account's passkeys."""
    await admit_request(redis, request, "passkey_begin")
    if redis_degraded or redis is None:
        raise security_store_unavailable()
    user, jti, remaining = await _passkey_factor_subject(session, req.challenge)
    handle, options = await passkeys.begin_factor(session, redis, user, jti=jti, ttl=remaining)
    return PasskeyFactorOptionsOut(handle=handle, options=options)


@router.post(
    "/passkey-factor/complete",
    response_model=TokenPair | SessionOut,
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_issuer_guard)],
    response_description="Successful sign-in flow result.",
)
async def passkey_factor_complete(
    req: PasskeyFactorCompleteRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> TokenPair | NativeSessionOut | BrowserSessionOut:
    """Second login step for an account whose factor is a passkey: the twin of ``/2fa/verify``,
    on the same admission, jti and failure ledger, ending in the shared sign-in tail."""
    passkeys._check_authentication_payload(await request.body(), request_body=True)
    user = None
    owner = None
    context = None
    try:
        signed_owner = (
            decode_token(req.challenge, expected_type="passkey_factor").get("owner_attempt") is True
        )
    except (jwt.PyJWTError, ValueError, TypeError):
        signed_owner = False
    admitted = False
    alert = False
    try:
        async with auth_store_transaction():
            if signed_owner:
                await admission._admit_global(redis)
            else:
                reservation = require_auth_admission(
                    await auth_admit(redis, purpose="factor", identity=client_identity(request))
                )
            admitted = True
            user, jti, remaining = await _passkey_factor_subject(session, req.challenge)
            if redis_degraded:
                raise security_store_unavailable()
            if signed_owner:
                owner = await auth_links.claim_owner_factor(
                    redis, user=user, jti=jti, remaining=remaining
                )
                reservation = owner.reservation
            else:
                reservation = require_auth_admission(
                    await auth_account_admit(
                        redis,
                        reservation,
                        account_key=auth_account_key(user.email),
                        ceremony_key=auth_key("factor-jti", jti),
                        ceremony_ttl=remaining,
                    )
                )
        subject, version, before = user.id, user.token_version, user.password_hash
        try:
            verified = await passkeys.verify_factor(
                session,
                redis,
                user,
                jti=jti,
                handle=req.handle,
                credential_json=json.dumps(req.credential),
            )
        except HTTPException:
            # Capacity or store refusals are not failed credential proofs.
            await auth_finish(redis, reservation, outcome="cancelled")
            raise
        async with auth_store_transaction():
            if not await auth_finish(
                redis, reservation, outcome="complete" if verified is not None else "failed"
            ):
                raise security_store_unavailable()
            if verified is None:
                alert = await auth_factor_alert(redis, reservation)
        if verified is None:
            raise HTTPException(400, _PASSKEY_FACTOR_FAILED)
        if _enforced():
            # Context before account; a refusal here is SessionRefusal, not a factor failure.
            context = await _signin_context(session, request, purpose="signin")
        user = await lock_credential_user(session, subject, token_version=version)
        if owner is not None:
            auth_links.recheck_owner(user, owner)
        if (
            user.totp_enabled
            or user.password_hash != before
            or not await passkeys.consume_factor_assertion(session, user, verified)
        ):
            raise HTTPException(400, "challenge expired, sign in again")
        link_epoch = auth_links.auth_credential_epoch(user)
    except core.SessionRefusal as refusal:
        # A superseded browser context is not a failed factor: no failure audit, nothing
        # consumed; render only after rollback.
        await session.rollback()
        raise _refusal_error(refusal) from None
    except HTTPException as exc:
        if not admitted:
            raise
        audit_user_id = user.id if user is not None else None
        if exc.status_code == 503:
            await session.rollback()
        await record_audit(
            session,
            actor_type=ActorType.user if audit_user_id is not None else ActorType.system,
            actor_id=str(audit_user_id) if audit_user_id is not None else "unauthenticated",
            action=AuditAction.twofa_verify_failed,
        )
        await session.commit()
        if alert and user is not None:
            security_alerts.spawn_credential_alert(user, "twofa_failed")
        raise
    if _enforced():
        user_id = user.id
        async with _session_refusals(session):
            out = await _enforced_signin(session, redis, request, response, user, context)
        await auth_links.invalidate_changed_auth_links(
            redis, cast(User, await session.get(User, user_id, populate_existing=True)), link_epoch
        )
        return out
    device = await _finalize_signin(session, redis, request, user)
    await auth_links.invalidate_changed_auth_links(redis, user, link_epoch)
    return _issue_tokens(user, device)


# A fixed dummy recovery wrap spends Argon2id time on unknown/inactive/demo/malformed/no-wrap
# paths. Family attempts use their actual framing. This placeholder is well-framed (version
# byte 1), reaching the KDF then failing at GCM — matching the two
# KDFs a real *wrong-phrase* attempt burns (versioned attempt + legacy-framing fallback).
_RECOVERY_TIMING_SALT = b"\x00" * 16
_RECOVERY_TIMING_WRAP = bytes([1]) + b"\x00" * 12 + b"\x00" * 48
_RECOVERY_TIMING_FAMILY = uuid.UUID(int=0)


async def _burn_recovery_kdf(code: str, wrapped: bytes = _RECOVERY_TIMING_WRAP) -> None:
    """Spend placeholder unwrap work without authorizing a recovery request."""
    try:
        await recovery_lib.unwrap_dek_async(
            wrapped, code, _RECOVERY_TIMING_SALT, _RECOVERY_TIMING_FAMILY
        )
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001,S110 — a dummy GCM failure is expected
        pass


@router.post(
    "/recover-account",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        422: {
            "model": PasswordPolicyErrorOut,
            "description": "Refused: password policy, account policy or request validation",
        }
    },
)
async def recover_account(
    req: RecoverAccountRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> None:
    """Last-resort account recovery for a user locked out of BOTH password and email.

    The recovery phrase already wraps a second copy of each family DEK; here we use it only
    to **authenticate** the request — if its recorded holder still OWNS the family and the
    undisclosed phrase unwraps its DEK, we reset that holder's password. The DEK/data are untouched
    (password reset never re-keys), and ``token_version`` is bumped so any lingering sessions die.
    No session is issued: sign in separately with the new password and any enrolled factor.
    Uniform errors + strict rate limiting keep this from becoming a phrase-guessing oracle."""
    await admit_request(redis, request, "recover", email=req.email)
    if get_settings().tno_mode == "enforce":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "opaque_required",
                "message": "This account uses OPAQUE authentication.",
            },
        )
    fail = HTTPException(
        status.HTTP_400_BAD_REQUEST, "email and recovery phrase don't match an account"
    )
    if not recovery_lib.is_valid_recovery_code(req.recovery_code):
        await _burn_recovery_kdf("abandon " * 23 + "art")
        raise fail
    user = (await session.execute(select(User).where(User.email == req.email))).scalar_one_or_none()
    # The demo account has no password path: treat it as no account, so a
    # widely-seeded demo recovery phrase can never reset it.
    if user is not None and user.is_demo:
        user = None
    if user is None or not user.is_active:
        # Missing/inactive accounts spend one current-framing placeholder unwrap.
        await _burn_recovery_kdf(req.recovery_code)
        raise fail
    if user.opaque_record is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "opaque_required",
                "message": "This account uses OPAQUE authentication.",
            },
        )
    # Verify without locks: an incorrect phrase must never block on family mutations.
    user_id = user.id
    keys = (
        await session.scalars(
            select(FamilyKey)
            .join(Membership, Membership.family_id == FamilyKey.family_id)
            .where(Membership.user_id == user_id, Membership.role == Role.owner)
        )
    ).all()
    candidate: tuple[uuid.UUID, bytes, bytes] | None = None
    attempts = 0
    for key in keys:
        wrapped, salt = key.recovery_wrapped_dek, key.recovery_salt
        if wrapped is None or salt is None:
            continue
        attempts += 1
        try:
            # Always attempt the real wrap, including disclosed/other-holder keys, so refusals
            # spend that family's KDF framing. The result never reaches the response and
            # cannot authorize recovery unless the independent holder/disclosure checks pass.
            await recovery_lib.unwrap_dek_async(
                wrapped,
                req.recovery_code,
                salt,
                key.family_id,
                family_engine=family_kdf_engine(session),
            )
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001,S112 — GCM refusal; continue the per-family work
            continue
        if (
            candidate is None
            and not key.recovery_phrase_disclosed
            and key.recovery_holder_user_id == user_id
        ):
            candidate = (key.family_id, salt, wrapped)
    if candidate is None:
        if attempts == 0:
            await _burn_recovery_kdf(req.recovery_code)
        raise fail

    link_epoch = auth_links.auth_credential_epoch(user)
    credential_proof = (user.password_hash, user.token_version, user.email, user.display_name)
    await screen_new_password(
        req.new_password, email=user.email, display_name=user.display_name, field="new_password"
    )
    password_hash = await hash_password_async(
        req.new_password, **kdf_family_options(session, candidate[0])
    )
    screening_policy = (get_settings().password_hibp_enabled, get_settings().deployment_kind)
    await session.rollback()
    # Only a verified candidate may freeze the sorted family set, then the login row.
    # Reissue/departure while verification ran must invalidate the pre-lock snapshot.
    family_id, verified_salt, verified_wrap = candidate
    try:
        await lock_user_inbound_families(session, user_id)
        user = (
            await lock_credential_user(session, user_id)
            if _enforced()
            else await session.get(User, user_id, populate_existing=True)
        )
        locked_key = await session.scalar(
            select(FamilyKey)
            .where(FamilyKey.family_id == family_id)
            .execution_options(populate_existing=True)
        )
        membership = await session.scalar(
            select(Membership)
            .where(Membership.family_id == family_id, Membership.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        if (
            user is None
            or not user.is_active
            or user.is_demo
            or user.email != req.email
            or credential_proof
            != (user.password_hash, user.token_version, user.email, user.display_name)
            or screening_policy
            != (get_settings().password_hibp_enabled, get_settings().deployment_kind)
            or membership is None
            or membership.role != Role.owner
            or locked_key is None
            or locked_key.recovery_holder_user_id != user_id
            or locked_key.recovery_phrase_disclosed
            or locked_key.recovery_salt != verified_salt
            or locked_key.recovery_wrapped_dek != verified_wrap
        ):
            raise fail
    except (LookupError, HTTPException, SQLAlchemyError):
        await session.rollback()
        raise fail from None
    user.password_hash = password_hash
    if _enforced():
        # Families, then the account (both held), then every device/session/credential:
        # one version bump retires every chain and envelope. No session is issued.
        await core.revoke_user_sessions_locked(
            session, user=user, now=datetime.now(UTC), reason="account_recovery"
        )
    else:
        user.token_version += 1  # invalidate every existing session
    await revoke_all_for_user(
        session,
        user.id,
        principal=Principal.user(str(user.id)),
        reason="recovery-phrase reset",
    )
    await revoke_all_passkeys(session, user.id)
    await reset_hold.cancel_hold(session, user.id, reason=reset_hold.CANCELLED_BY_RECOVERY)
    await ev.discard_user_challenges(session, user.id)  # a pending email change ends
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.password_change,
        reason="recovery-phrase reset",
    )
    await session.commit()
    emit(SignalKind.RECOVERY_USED, request=request, user_id=user.id)
    await auth_links.invalidate_auth_links(redis, email=user.email, credential_epoch=link_epoch)
    # Best-effort security notification, so a malicious phrase-driven reset is visible to the owner.
    # Spawned AFTER the commit, not awaited: an awaited send held the response past the
    # client's deadline, so a recovery that had gone through read as a failure.
    email = user.email
    spawn_email(
        send_email(
            MailIntent("security", email, str(uuid4()), user.id, None),
            subject="Your DossierMD password was reset",
            text=(
                "Your DossierMD password was just reset using your account recovery phrase.\n\nIf "
                "this was you, you can ignore this email. If it wasn't, someone may have your "
                "recovery phrase — sign in now, reissue a new phrase from Settings → Security, and "
                "consider rotating your family key."
            ),
        ),
        label="recovery-reset",
    )


async def _native_refresh_logout(session: AsyncSession, request: Request, presented: str) -> None:
    """Revoke the install a native refresh credential names; 204 whatever it was."""
    now = datetime.now(UTC)
    policy = core.session_policy(get_settings(), "user")
    opaque = presented.startswith("dmr1.")
    try:
        if request.headers.get("authorization") is not None:
            # Mixed identities: the bearer must name the refresh credential's own session.
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            try:
                claims = decode_token(token, expected_type="access", verify_exp=False)
            except jwt.PyJWTError:
                claims = {}
            if opaque:
                located = await session.scalar(
                    select(RefreshCredential.session_id).where(
                        RefreshCredential.secret_hash == core.hash_refresh(presented)
                    )
                )
            else:
                located = await session.scalar(
                    select(LegacyRefreshExchange.session_id).where(
                        LegacyRefreshExchange.secret_hash
                        == legacy_sessions._legacy_digest(presented)
                    )
                )
            await session.rollback()
            if scheme.lower() != "bearer" or located is None or claims.get("sid") != str(located):
                raise session_error(400, "ambiguous_credentials")
        if opaque:
            await core.logout_from_refresh(
                session,
                presented=presented,
                realm="user",
                transport="native",
                browser=None,
                policy=policy,
                now=now,
            )
        else:
            await legacy_sessions.logout_legacy(
                session, presented=presented, policy=policy, now=now
            )
    except (OperationalError, InterfaceError, PoolTimeoutError, OSError, TimeoutError):
        with contextlib.suppress(Exception):
            await session.rollback()
        raise session_error(503, "session_unavailable", 5) from None


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_description="Logout acknowledged.",
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_refresh_guard)],
)
async def logout(
    request: Request,
    response: Response,
    req: BrowserLogoutRequest | NativeLogoutRequest | None = None,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> None:
    """Server-side sign-out of the CALLING device: revokes its device row, so access,
    refresh and SSE credentials stop working immediately. Tokens minted without a
    device id (pre-registry or scripted) have nothing to revoke server-side — still 204;
    the client discards its tokens either way. For "sign out everywhere" see
    POST /me/devices/revoke-all.

    Enforce, native: the refresh credential alone suffices (even a consumed ancestor, even
    after access expiry) and grants revocation only. A bearer sent with it must belong to
    the same session, or the request is refused before anything changes."""
    if select_session_transport(request, realm="user", issuing=False) == "browser":
        return await browser_logout(req, request, response, session, redis, "user")
    presented = req.refresh_token if isinstance(req, NativeLogoutRequest) else None
    if presented is not None and _enforced():
        await admit_request(redis, request, "refresh")
        await _native_refresh_logout(session, request, presented)
        return None
    current = await get_current_user(
        request, authorization=request.headers.get("authorization", ""), session=session
    )
    if current.device_id is None:
        return
    from app.services.sessions import revoke_device_chains

    try:
        changed = await revoke_device_chains(
            session,
            user_id=current.user.id,
            device_id=current.device_id,
            now=datetime.now(tz=UTC),
            reason="logout",
        )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            return
        raise
    if changed:
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user.id),
            action=AuditAction.logout,
            resource=f"device:{current.device_id}",
        )


@router.post(
    "/close-account",
    response_model=CloseAccountResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        400: {
            "description": "Confirmation, current password or enrolled factor missing or invalid",
            "model": CloseAccountErrorOut,
        },
        403: {"description": "Session authorization refused", "model": CloseAccountErrorOut},
        409: {
            "description": "Membership or reauthentication changed; no closure changes committed",
            "model": CloseAccountConflictOut,
        },
        422: {
            "description": "Invalid request or shared-family choice",
            "model": CloseAccountValidationErrorOut,
        },
        429: {"description": "Too many confirmation attempts", "model": CloseAccountErrorOut},
        503: {
            "description": "Two-factor checks temporarily unavailable",
            "model": CloseAccountErrorOut,
        },
    },
)
async def close_account(
    req: CloseAccountRequest,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> CloseAccountResponse:
    """Close login access immediately and queue deletion, applying the sharing choice.

    Sole-login families are erased; shared families retain the chosen data, defaulting
    to everything for older clients. What ``shared_data``
    controls is the information the user pushed to *relatives*: ``revoke`` takes it
    back (drops recipients' access), ``keep`` leaves those shared copies in place.
    """
    if not req.confirm:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "set confirm=true to close the account")

    shared: dict[uuid.UUID, tuple[str, uuid.UUID | None]] = {
        c.family_id: (c.stays, c.new_owner_user_id) for c in req.shared_families or []
    }
    if len(shared) != len(req.shared_families or []):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "duplicate shared family choice")
    from app.services.family_erase import login_memberships, membership_signature

    link_epoch = auth_links.auth_credential_epoch(current.user)
    link_email = current.user.email
    preflight = await login_memberships(session, current.user_id)
    membership_proof = membership_signature(preflight)
    proof = await prepare_mutation_reauthentication(
        session,
        current,
        password=req.password,
        totp_code=req.totp_code,
        purpose="close_account",
        request=request,
        family_id=next(iter(preflight), None),
        redis=redis,
        redis_degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
    )
    revoked = 0

    async def prepare(by_family: dict[uuid.UUID, list[Membership]]) -> str:
        nonlocal revoked
        if membership_signature(by_family) != membership_proof:
            raise MembershipChangedError
        # erase_login holds the frozen family set and refreshed credential row.
        user = await session.get(User, current.user_id, populate_existing=True)
        assert user is not None  # noqa: S101 — erase_login resolved the locked login
        await consume_mutation_reauthentication(
            user,
            proof,
            session=session,
            purpose="close_account",
            redis=redis,
            redis_degraded=redis_degraded,
        )
        current.user = user
        if proof.credential_epoch is not None:
            await auth_links.recheck_owner_session(session, current)
        else:
            await refresh_current_user(session, current)
        sole_families = {fid for fid, memberships in by_family.items() if len(memberships) == 1}
        for family_id, choice in shared.items():
            memberships = by_family.get(family_id)
            if memberships is None or family_id in sole_families:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY, "choose a shared family you belong to"
                )
            try:
                validate_shared_choice(
                    memberships,
                    current.user.id,
                    choice,
                    surviving_owner=await has_surviving_owner(session, family_id, current.user.id),
                    require_successor=await has_active_successor(
                        session, memberships, current.user.id
                    ),
                )
                await validate_successor(session, choice[1], family_id=family_id)
            except SharedChoiceError as exc:
                raise shared_choice_http_error(exc) from None
        if req.shared_data == "revoke":
            revoked = await revoke_shares_by_user(session, current.user.id, current.principal)
        return (
            f"shared_data={req.shared_data}, revoked={revoked}, "
            f"families_erased={len(sole_families)}"
        )

    try:
        parent, fams, _persons = await erase_login(
            session,
            current.user,
            shared=shared,
            via="self",
            actor_id=str(current.user.id),
            prepare=prepare,
        )
    except LoginErasurePendingError:
        raise HTTPException(status.HTTP_409_CONFLICT, "erasure already requested") from None
    except SharedChoiceError as exc:
        raise shared_choice_http_error(exc) from None
    except NewOwnerRequiredError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "new_owner_required") from None
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "erasure target not found") from exc
    except MembershipChangedError:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "membership_changed",
                "message": "Your families changed while closing. Please try again.",
            },
        ) from None
    await session.commit()
    await auth_links.invalidate_auth_links(redis, email=link_email, credential_epoch=link_epoch)
    await wake_erasure_safely(dispatcher)
    return CloseAccountResponse(
        closed=True,
        shared_data=req.shared_data,
        shares_revoked=revoked,
        families_erased=fams,
        request_id=parent.id,
    )


@router.post(
    "/step-up/passkey/begin",
    response_model=StepUpPasskeyBeginOut,
    responses={
        **STEP_UP_RESPONSES,
        200: {"description": "A dedicated user-verifying passkey challenge was prepared."},
    },
)
async def step_up_passkey_begin(
    req: StepUpPasskeyBeginRequest,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> JSONResponse:
    from app.deps import require_family_access
    from app.services import passkeys

    await require_family_access(req.family_id, current, session)
    if redis_degraded or redis is None:
        raise security_store_unavailable()
    reservation = await admit_authenticated(redis, current, request, "bulk_passkey_begin")
    if not await auth_finish(redis, reservation, outcome="passed"):
        raise security_store_unavailable()
    handle, options = await passkeys.begin_step_up(
        session, redis, current, request, req.family_id, req.purpose
    )
    return JSONResponse(
        StepUpPasskeyBeginOut(handle=handle, options=options).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@router.post("/step-up", response_model=StepUpOut, responses=STEP_UP_RESPONSES)
async def step_up(
    req: StepUpRequest,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> JSONResponse:
    import hmac
    from datetime import timedelta

    from app.deps import require_family_access
    from app.models.passkey import WebauthnCredential
    from app.services import passkeys
    from app.services import recent_auth as recent

    await require_family_access(req.family_id, current, session)
    if redis_degraded or redis is None:
        raise security_store_unavailable()
    verified_passkey = None
    # The credential proof: the password, or on a zero-knowledge account its OPAQUE pair.
    credential_proof = req.current_password is not None or req.opaque_ceremony_id is not None
    # A passkey-only account's factor is its passkey; the password alone is not enough.
    if credential_proof and await passkey_is_only_factor(session, current.user):
        raise HTTPException(400, PASSKEY_REQUIRED)
    try:
        fingerprint = await recent.credential_fingerprint(session, current.user)
        if credential_proof:
            proof = await prepare_reauth(
                redis,
                current,
                request,
                session,
                "bulk_step_up",
                req.current_password,
                req.totp_code,
                family_id=req.family_id,
                degraded=redis_degraded,
                owner_proof=req,
            )
        else:
            passkeys._check_authentication_payload(await request.body(), request_body=True)
            reservation = await admit_authenticated(
                redis, current, request, "bulk_step_up", owner_proof=req
            )
            # Protection needs the password proof: a passkey alone is not enough.
            if reservation.protected or (current.user.totp_enabled and not req.totp_code):
                if not await auth_finish(redis, reservation, outcome="cancelled"):
                    raise security_store_unavailable()
                raise recent.reauth_failed()
            try:
                verified_passkey = await passkeys.verify_step_up(
                    session,
                    redis,
                    current,
                    request,
                    req.family_id,
                    req.purpose,
                    cast(str, req.passkey_handle),
                    json.dumps(req.credential),
                )
            except HTTPException as exc:
                if exc.status_code == 400:
                    async with auth_store_transaction():
                        if not await auth_finish(redis, reservation, outcome="failed"):
                            raise security_store_unavailable() from None
                raise
            proof = await verify_reauth(
                redis,
                current.user,
                None,
                req.totp_code,
                reservation=reservation,
                require_password=False,
            )
    except SQLAlchemyError:
        raise security_store_unavailable() from None
    except HTTPException as exc:
        if exc.status_code == 400:
            raise recent.reauth_failed() from None
        raise
    # All expensive proof/admission precedes family → credential → device mutation locks.
    user = await recent.proof_authority(session, current, req.family_id)
    if not hmac.compare_digest(fingerprint, await recent.credential_fingerprint(session, user)):
        raise HTTPException(409, "Your sign-in settings changed. Please try again.")
    if verified_passkey is not None:
        credential = await session.scalar(
            select(WebauthnCredential)
            .where(
                WebauthnCredential.id == verified_passkey.credential_id,
                WebauthnCredential.user_id == current.user_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if credential is None or (credential.public_key, credential.sign_count) != (
            verified_passkey.public_key,
            verified_passkey.previous_sign_count,
        ):
            raise HTTPException(409, "Your sign-in settings changed. Please try again.")
        credential.sign_count = verified_passkey.new_sign_count
        credential.last_used_at = datetime.now(UTC)
    link_epoch = auth_links.auth_credential_epoch(user)
    try:
        await recheck_owner_session(session, current, proof)
        await recheck_reauth(session, user, proof)
    except HTTPException as exc:
        # A spent TOTP step keeps its typed 400 `totp_used`: the client shows
        # "wait for a new code", not a wrong-proof message.
        if exc.status_code == 400 and not _is_totp_used(exc):
            raise recent.reauth_failed() from None
        raise
    await session.flush()
    binding = recent.binding_for(
        current, request, credential_fingerprint=await recent.credential_fingerprint(session, user)
    )
    audit = await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=str(current.user_id),
        action=AuditAction.recent_auth,
        family_id=req.family_id,
        reason="Action recorded.",
    )
    await session.flush()
    grant = recent.RecentAuthGrant(
        binding, req.family_id, req.purpose, recent._now() + timedelta(seconds=300), audit.id
    )
    await session.commit()
    await auth_links.invalidate_changed_auth_links(redis, user, link_epoch)
    try:
        result = await recent.store_receipt(redis, grant)
    except HTTPException as exc:
        if exc.status_code == 503 and proof.recovery_hash is not None:
            raise HTTPException(
                503,
                {
                    "code": "security_store_unavailable",
                    "message": "Confirmation failed to save. Try again with a new recovery code.",
                },
                headers={"Retry-After": "5", "Cache-Control": "no-store"},
            ) from None
        raise
    return JSONResponse(result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})
