"""TNO v3 OPAQUE authentication, vault unlock, and 72h recovery escrow."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Annotated, Any, Literal, Self, cast
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from sqlalchemy import ColumnElement, delete, exists, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import auth as auth_api
from app.api.auth import admit_authenticated, admit_request, reserve_auth_email
from app.audit.log import record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_dispatcher,
    get_redis,
    recheck_current_session,
)
from app.extensions import signup_country_refusal
from app.models.audit import ActorType, AuditAction
from app.models.breakglass import BreakGlassGrant
from app.models.device import UserDevice
from app.models.email_challenge import EmailChallenge
from app.models.family import Family, FamilyMember, Invitation, Membership, Role
from app.models.family_key import FamilyKey, FamilyMemberKey
from app.models.family_key_change import FamilyKeyChange
from app.models.mcp_connector import McpGrant, McpToken
from app.models.password_reset_authority import PasswordResetAuthority
from app.models.password_reset_hold import PasswordResetHold
from app.models.policy import SharingPolicy
from app.models.report import ReportSchedule
from app.models.user import User
from app.schemas import (
    AccountAcceptanceRequest,
    CountryCode,
    NormalizedEmail,
    OwnerAdmissionRequest,
)
from app.schemas.sessions import (
    CHANGE_ID_SENT,
    SESSION_ERROR_RESPONSES,
    BrowserSessionOut,
    NativeSessionOut,
    PasskeyFactorChallengeOut,
    RequestId,
    SessionInvitationVerifiedOut,
    SessionOut,
    TwofaChallengeOut,
)
from app.security.boundary import (
    deterministic_demo_vault_bundle,
    open_public_family_cipher,
    provision_tno_family_key,
)
from app.security.browser_transport import patient_issuer_guard, patient_replacement_guard
from app.security.grant_context import EPOCH_STORE
from app.security.key_commitment import COMMITMENT_LEN
from app.security.khs_client import get_khs_client
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_locks
from app.security.opaque import (
    OPAQUE_RECORD_LEN,
    RECOVERY_WRAP_V4_LEN,
    RECOVERY_WRAP_V4_VERSION,
    OpaqueProtocolError,
    OpaqueRegistrationRecord,
    OpaqueServerAuthState,
    b64u_decode,
    b64u_encode,
    opaque_server_respond_login,
    unwrap_recovery_v4,
)
from app.security.principal import Principal
from app.security.tokens import decode_token
from app.security.xwing import XWING_PK_LEN, validate_xwing_public_key, xwing_encaps
from app.services import auth_links, owner_setup, password_reset_hold, security_alerts
from app.services import breakglass as breakglass_svc
from app.services import email_verification as ev
from app.services import invitation_proof as ip
from app.services import password_reset as password_reset_svc
from app.services import sessions as session_core
from app.services.account_acceptance import (
    record_account_acceptance,
    require_open_signup,
    validate_account_acceptance,
)
from app.services.account_rescue import email_reserved
from app.services.api_key import lock_credential_user, revoke_all_for_user
from app.services.cost_admission import run_kdf
from app.services.device_hold import require_settled_device
from app.services.email import MailIntent, send_email, spawn_email
from app.services.invitations import get_valid_invitation_by_hash
from app.services.key_change import tell_owners
from app.services.measurement import mark_rollups_current
from app.services.members import get_member, readable_name
from app.services.moveout import MoveOutError, prepare_move_out
from app.services.passkeys import passkey_is_only_factor
from app.services.quota import admit_person_creation
from app.services.ratelimit import (
    _REDIS_TIMEOUT_S,
    AuthOutcome,
    StoreBudget,
    auth_account_key,
    auth_admit,
    auth_finish,
    auth_recipient_admit,
    auth_store_transaction,
    client_identity,
    invitation_attempt_limit,
    network_rate_limit,
    require_auth_admission,
    security_store_unavailable,
)
from app.services.recovery_hold_cancels import (
    queue_and_send_hold_end,
    queue_hold_end,
    send_hold_ends,
)
from app.services.recovery_hsm_client import (
    cancel_user_holds_or_503,
    get_recovery_hsm_client,
    recovery_hsm_enabled,
)
from app.services.retry_errors import AUTH_RESPONSES, SECURITY_HOLD_RESPONSES
from app.services.secops import SignalKind, emit
from app.services.secops.response import unusable_password_hash
from app.tasks import TaskDispatcher

logger = logging.getLogger("dossiermd.opaque_auth")

router = APIRouter(prefix="/auth", tags=["auth"], responses=AUTH_RESPONSES)

_CEREMONY_TTL_S = 120
_REBIND_CEREMONY_TTL_S = 300
_ESCROW_V4_BLOB_LEN = 1286
_LOCAL_CEREMONIES: dict[str, tuple[float, dict[str, Any]]] = {}
OPAQUE_NOT_ENROLLED = {
    "code": "opaque_not_enrolled",
    "message": "This account does not use OPAQUE sign-in.",
}


async def _save_ceremony(
    redis: Any, prefix: str, payload: dict[str, Any], *, ttl: int = _CEREMONY_TTL_S
) -> str:
    cid = uuid4().hex
    key = f"opaque:v1:{prefix}:{cid}"
    encoded = json.dumps(payload, separators=(",", ":"))
    if redis is not None and hasattr(redis, "set"):
        try:
            async with asyncio.timeout(_REDIS_TIMEOUT_S):
                await redis.set(key, encoded, ex=ttl)
                return cid
        except TypeError:
            pass
        except (TimeoutError, OSError):
            raise security_store_unavailable() from None
        except Exception as exc:
            if exc.__class__.__module__.startswith("redis"):
                raise security_store_unavailable() from None
            raise
    now = time.monotonic()
    expired = [k for k, (exp, _) in _LOCAL_CEREMONIES.items() if exp <= now]
    for k in expired:
        _LOCAL_CEREMONIES.pop(k, None)
    if len(_LOCAL_CEREMONIES) >= 500:
        oldest = min(_LOCAL_CEREMONIES, key=lambda item: _LOCAL_CEREMONIES[item][0])
        _LOCAL_CEREMONIES.pop(oldest, None)
    _LOCAL_CEREMONIES[key] = (now + ttl, payload)
    return cid


async def _pop_ceremony(redis: Any, prefix: str, cid: str) -> dict[str, Any] | None:
    if not cid or len(cid) > 64 or not cid.isalnum():
        return None
    key = f"opaque:v1:{prefix}:{cid}"
    if redis is not None and hasattr(redis, "get"):
        try:
            async with asyncio.timeout(_REDIS_TIMEOUT_S):
                if hasattr(redis, "getdel"):
                    raw = await redis.getdel(key)
                else:
                    raw = await redis.get(key)
                    if raw is not None and hasattr(redis, "delete"):
                        await redis.delete(key)
                if raw is not None:
                    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    return cast(dict[str, Any], json.loads(text))
        except TypeError:
            pass
        except (TimeoutError, OSError):
            raise security_store_unavailable() from None
        except Exception as exc:
            if exc.__class__.__module__.startswith("redis"):
                raise security_store_unavailable() from None
            raise
    entry = _LOCAL_CEREMONIES.pop(key, None)
    if entry is None or entry[0] <= time.monotonic():
        return None
    return entry[1]


def _ceremony_proof_state(state: OpaqueServerAuthState) -> dict[str, Any]:
    """What a stored ceremony keeps to check ``KE3`` later: the SHA-256 of the expected client
    MAC, never the MAC itself, and no session key (nothing reads it). A copy of the stored
    state is therefore no ``KE3`` an attacker could replay."""
    return {
        "client_mac_sha256": b64u_encode(hashlib.sha256(state.expected_client_mac).digest()),
        "is_dummy": state.is_dummy,
    }


def _ke3_matches(ceremony: dict[str, Any], ke3: bytes) -> bool:
    """``KE3`` against a stored ceremony, in constant time. A dummy ceremony never matches."""
    try:
        expected = b64u_decode(str(ceremony["client_mac_sha256"]))
    except (KeyError, ValueError):
        return False
    matches = hmac.compare_digest(hashlib.sha256(ke3).digest(), expected)
    return matches and not bool(ceremony.get("is_dummy", True))


async def start_credential_proof(
    redis: Any, user: User, ke1_b64: str, *, prefix: str, field_name: str = "ke1"
) -> tuple[str, str]:
    """``KE1 -> KE2`` against a signed-in account's CURRENT OPAQUE record. Returns the
    single-use ceremony id and ``KE2``; ``check_credential_proof`` verifies its ``KE3``.
    Shared by every flow that proves the current credential without sending it (strict-mode
    rebind, password change, re-authentication)."""
    if user.opaque_record is None:
        raise HTTPException(status.HTTP_409_CONFLICT, OPAQUE_NOT_ENROLLED)
    ke1 = _decode_b64_exact(ke1_b64, 98, field_name)
    record = OpaqueRegistrationRecord.from_bytes(user.opaque_record)
    evaluation = await get_khs_client().evaluate_oprf(
        user_ref=str(user.id),
        cred_version=user.opaque_cred_version,
        blinded_element=ke1[:33],
        client_eph_pub=ke1[65:98],
        is_dummy=False,
    )
    try:
        ke2, state = opaque_server_respond_login(
            ke1,
            server_static_pub=evaluation.server_public_key,
            record=record,
            user_identity=user.email.strip().lower(),
            precomputed_evaluated=evaluation.evaluated_element,
            precomputed_dh2=evaluation.dh2,
        )
    except OpaqueProtocolError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"invalid {field_name}") from exc
    cid = await _save_ceremony(
        redis,
        prefix,
        {
            "user_id": str(user.id),
            "cred_version": user.opaque_cred_version,
            **_ceremony_proof_state(state),
        },
        ttl=_REBIND_CEREMONY_TTL_S,
    )
    return cid, b64u_encode(ke2)


async def check_credential_proof(
    redis: Any, user: User, ceremony_id: str, ke3_b64: str, *, prefix: str, field_name: str = "ke3"
) -> bool:
    """Spend the ceremony and verify ``KE3``. True only for this account's current
    credential version; a spent, expired, foreign or stale ceremony is simply False."""
    ke3 = _decode_b64_exact(ke3_b64, 32, field_name)
    ceremony = await _pop_ceremony(redis, prefix, ceremony_id)
    if (
        ceremony is None
        or ceremony.get("user_id") != str(user.id)
        or int(ceremony.get("cred_version", -1)) != user.opaque_cred_version
    ):
        return False
    return _ke3_matches(ceremony, ke3)


EMAIL_CODE_REQUIRED = {
    "code": "email_code_required",
    "message": "Enter the code we emailed you.",
}
SIGNUP_UNAVAILABLE = {
    "code": "signup_unavailable",
    "message": "This sign-up can no longer be completed. Sign in, or reset your password.",
}


# How many sign-up starts inside one mail cooldown may take over the code already mailed.
_COOLDOWN_MOVES = 3


def _ceremony_digest(ceremony_id: str) -> str:
    return hashlib.sha256(f"dossiermd/opaque-signup/v1\0{ceremony_id}".encode()).hexdigest()


def _signup_revision(ch: EmailChallenge) -> tuple[Any, ...]:
    return (ch.id, ch.email, ch.code_hmac, ch.expires_at, dict(ch.payload or {}), ch.consumed_at)


async def _pending_opaque_signup(
    session: AsyncSession, ceremony_id: str, *, lock: bool
) -> EmailChallenge | None:
    """The unconsumed verify-first signup this ceremony id started, found by the id's digest
    (the caller sends no address). A resend keeps the row, so its fresh code still finishes."""
    if not ceremony_id.isalnum():
        return None
    stmt = (
        select(EmailChallenge)
        .where(
            EmailChallenge.purpose == ev.ChallengePurpose.signup.value,
            EmailChallenge.payload["opaque_ceremony"].as_string() == _ceremony_digest(ceremony_id),
            EmailChallenge.consumed_at.is_(None),
        )
        .order_by(EmailChallenge.created_at.desc())
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalars().first()


def opaque_dummy_seed() -> bytes:
    """The secret seed of the dummy record an unknown address answers with. It is derived from
    ``DM_JWT_SECRET`` (high entropy, refused in production when published), so it is never a
    value in the source: with the seed, anyone could unmask a dummy ``KE2`` and learn whether an
    email has an account."""
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dossiermd/opaque-dummy-seed/v1"
    ).derive(get_settings().jwt_secret.get_secret_value().encode("utf-8"))


def _dummy_user_ref(email: str) -> str:
    """The key-service reference for an address without an account: shaped like the account id a
    real one sends, whatever the address's length. It depends on the address alone. With a
    secret of ours in it, replacing that secret would change these answers and no real ones."""
    digest = hashlib.sha256(b"dossiermd/dummy-user-ref/v1|" + email.encode())
    return str(UUID(bytes=digest.digest()[:16]))


def _decode_b64_exact(val: str, expected_len: int, field_name: str) -> bytes:
    try:
        raw = b64u_decode(val)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"invalid {field_name}") from exc
    if len(raw) != expected_len:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{field_name} must decode to {expected_len} bytes",
        )
    return raw


def _decode_commitment(val: str, field_name: str) -> bytes:
    """A key commitment exactly as the clients encode it: unpadded base64url of 32 bytes, in its
    one canonical spelling (``b64u_decode`` alone skips characters outside the alphabet)."""
    raw = _decode_b64_exact(val, COMMITMENT_LEN, field_name)
    if b64u_encode(raw) != val:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"invalid {field_name}")
    return raw


def _validate_xwing_pk(pk: bytes, field_name: str) -> None:
    if len(pk) != XWING_PK_LEN:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{field_name} must decode to {XWING_PK_LEN} bytes",
        )
    try:
        validate_xwing_public_key(pk)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"invalid {field_name}") from exc


def _verify_ed25519(sign_pk: Ed25519PublicKey, sig: bytes, msg: bytes, field_name: str) -> None:
    if len(sig) != 64:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{field_name} is required")
    try:
        sign_pk.verify(sig, msg)
    except InvalidSignature as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"invalid {field_name}") from exc


# The 72-hour recovery escrow's fixed refusals, typed so a client maps ``detail.code`` and
# never parses words. ``recovery_escrow_refused`` is ONE answer for every reason a start is
# refused (unknown address, invalid or spent link, no escrowed family, a released recovery
# still finishing): no account-existence oracle.
RECOVERY_ESCROW_DISABLED = {
    "code": "recovery_escrow_disabled",
    "message": "72-hour recovery is not available on this server.",
}
RECOVERY_ESCROW_REFUSED = {
    "code": "recovery_escrow_refused",
    "message": "A 72-hour recovery can't be started with this link.",
}
RECOVERY_ESCROW_SERVICE_DOWN = {
    "code": "recovery_escrow_unavailable",
    "message": "The account recovery service is unavailable. Try again shortly.",
}


class VaultEpochOut(BaseModel):
    epoch: dict[str, str | int]
    # Clients take any other value to mean "update required".
    tno_mode: Literal["enforce"] = "enforce"
    recovery_escrow_enabled: bool = False
    pub_recovery: str | None = None


def _is_an_email(value: str) -> str:
    if "<" in value:  # "Ann <ann@example.com>" is valid to the parser and is no address
        raise ValueError("enter only the email address")
    TypeAdapter(NormalizedEmail).validate_python(value.strip())
    return value


# Checked but not rewritten: the device binds its credential to the address as typed, and
# ``NormalizedEmail`` would turn a punycode domain into its Unicode spelling.
SubmittedEmail = Annotated[str, Field(min_length=3, max_length=320), AfterValidator(_is_an_email)]


class OpaqueRegisterStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: SubmittedEmail
    blinded_element: str = Field(max_length=128)  # base64url of 33B P-256 point
    display_name: str = Field(min_length=1, max_length=120)
    family_name: str = Field(min_length=1, max_length=120)
    country: CountryCode
    acceptance: AccountAcceptanceRequest
    # The token of a first-owner setup link (`python -m app.cli bootstrap-owner`): lets this
    # sign-up create the installation's first owner while sign-up is by invitation only.
    setup_token: str | None = Field(default=None, min_length=1, max_length=128)


class OpaqueRegisterStartOut(BaseModel):
    ceremony_id: str
    user_id: UUID
    family_id: UUID
    evaluated_element: str
    server_public_key: str
    recovery_escrow_enabled: bool = False
    pub_recovery: str | None = None
    # True: a code was mailed IF the address can register (identical either way), and
    # ``/auth/opaque/register/finish`` needs it as ``email_code``. Nothing exists until then.
    verification_required: bool = False


class OpaqueRegisterFinishIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ceremony_id: str = Field(min_length=16, max_length=64)
    opaque_record: str = Field(max_length=300)  # 130B (0x02 || pk || mask || env)
    has_secret_key: bool = False
    pub_user_kem: str = Field(max_length=1800)  # 1,216B X-Wing pk
    pub_user_sign: str = Field(max_length=64)  # 32B Ed25519 pk
    wrapped_user_keys: str = Field(max_length=200)  # 93B MUK-wrapped seeds
    wrapped_vk_journal: str | None = Field(default=None, max_length=200)
    pub_vault: str = Field(max_length=1800)  # 1,216B X-Wing pk
    pub_vault_owner_sig: str = Field(default="", max_length=128)
    pub_vault_private: str = Field(max_length=1800)  # 1,216B X-Wing pk
    pub_vault_private_owner_sig: str = Field(default="", max_length=128)
    wrapped_vk: str = Field(max_length=2000)  # X-Wing sealed 128B VK bundle (1,276B)
    wrapped_vk_sig: str = Field(default="", max_length=128)
    recovery_wrapped: str = Field(max_length=2400)  # client-minted 24-word recovery wrap
    strict_tno: bool = False
    recovery_hsm_wrapped: str | None = Field(default=None, max_length=2400)  # 1,286B v4
    # The epoch-1 key commitments, computed by this device from the keys it just made (
    # ``app/security/key_commitment.py``). Required: a family without them could never write.
    kc_std: str = Field(max_length=64)  # 32B
    kc_priv: str = Field(max_length=64)  # 32B
    # Verify-first signup: the code mailed by ``/auth/opaque/register/start``.
    email_code: str | None = Field(default=None, min_length=1, max_length=32)
    # The same first-owner setup token the start carried; the link is spent here.
    setup_token: str | None = Field(default=None, min_length=1, max_length=128)


class OpaqueLoginStartIn(OwnerAdmissionRequest):
    model_config = ConfigDict(extra="forbid")

    email: SubmittedEmail
    ke1: str = Field(max_length=200)  # base64url of 98B KE1


class OpaqueLoginStartOut(BaseModel):
    ceremony_id: str
    ke2: str


class OpaqueLoginFinishIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ceremony_id: str = Field(min_length=16, max_length=64)
    ke3: str = Field(max_length=100)  # base64url of 32B KE3 MAC


class FamilyMemberKeyOut(BaseModel):
    family_id: UUID
    key_epoch: int
    strict_tno: bool
    recovery_escrow_active: bool
    # The owner's sign-in address changed since the copy was sealed: the owner's device seals
    # it again under the current address (``POST /auth/opaque/strict-tno``).
    recovery_escrow_stale: bool = False
    pub_vault: str | None = None
    pub_vault_private: str | None = None
    pub_vault_owner_sig: str | None = None
    pub_vault_private_owner_sig: str | None = None
    wrapped_vk: str
    signer_user_id: UUID | None = None
    signer_pub_user_sign: str | None = None
    signature: str = ""


class DemoVaultBundleOut(BaseModel):
    family_id: UUID
    key_epoch: int
    dk_standard: str
    dk_private: str | None = None
    priv_vault_seed: str | None = None
    priv_vault_private_seed: str | None = None


class PendingFamilyKeyOut(BaseModel):
    """A family this login belongs to but holds no usable key for at the current epoch: a
    new member, a key rotated without them, or a reset that could not recover it (its old
    wrap is kept, sealed to the replaced public key). An owner/admin who holds the key shares
    it with ``POST /units/{family_id}/member-keys``; until then the family's records stay
    locked for this login."""

    family_id: UUID
    key_epoch: int
    code: Literal["awaiting_family_key"] = "awaiting_family_key"


class VaultKeysOut(BaseModel):
    user_id: UUID
    has_secret_key: bool
    pub_user_kem: str | None = None
    pub_user_sign: str | None = None
    wrapped_user_keys: str | None = None
    wrapped_vk_journal: str | None = None
    family_keys: list[FamilyMemberKeyOut] = Field(default_factory=list)
    pending_family_keys: list[PendingFamilyKeyOut] = Field(default_factory=list)
    demo_bundles: list[DemoVaultBundleOut] = Field(default_factory=list)
    vault_epoch: dict[str, str | int]


class StrictTnoIn(OwnerAdmissionRequest):
    model_config = ConfigDict(extra="forbid")

    family_id: UUID
    strict_tno: bool | None = None
    rebind_blinded_element: str | None = Field(default=None, max_length=120)
    rebind_ke1: str | None = Field(default=None, max_length=200)
    rebind_ceremony_id: str | None = Field(default=None, max_length=64)
    rebind_ke3: str | None = Field(default=None, max_length=100)
    recovery_hsm_wrapped: str | None = Field(default=None, max_length=2400)
    opaque_record: str | None = Field(default=None, max_length=300)
    cred_version: int | None = Field(default=None, ge=1)
    wrapped_user_keys: str | None = Field(default=None, max_length=200)
    wrapped_vk_journal: str | None = Field(default=None, max_length=200)
    has_secret_key: bool | None = None
    # The enrolled second factor, asked for on the step that carries the OPAQUE proof: a TOTP
    # code, or on a passkey-only account a ``reauth`` passkey assertion (both fields or neither).
    totp_code: str | None = Field(default=None, min_length=4, max_length=64, repr=False)
    passkey_handle: str | None = Field(default=None, min_length=1, max_length=128, repr=False)
    passkey_assertion: dict[str, Any] | None = Field(default=None, repr=False)
    change_id: RequestId | None = Field(default=None, description=CHANGE_ID_SENT, repr=False)

    @model_validator(mode="after")
    def owner_admission_goes_with_the_start(self) -> Self:
        if self.attempt_grant is not None and self.rebind_ke1 is None:
            raise ValueError("A sign-in code goes with rebind_ke1")
        return self

    @model_validator(mode="after")
    def paired_passkey_proof(self) -> Self:
        if (self.passkey_handle is None) != (self.passkey_assertion is None):
            raise ValueError("Supply both passkey proof fields")
        if (
            self.passkey_assertion is not None
            and len(json.dumps(self.passkey_assertion).encode()) > 65536
        ):
            raise ValueError("Passkey proof is too large.")
        return self

    @model_validator(mode="after")
    def change_id_needs_a_new_session(self) -> Self:
        # Any other request keeps the session, so a refresh that asked about it would call a
        # change that was saved "not changed".
        if self.change_id is not None and self.opaque_record is None:
            raise ValueError("change_id goes only with a new opaque_record")
        return self


class StrictTnoOut(BaseModel):
    family_id: UUID
    strict_tno: bool
    recovery_escrow_active: bool
    recovery_escrow_stale: bool = False
    has_secret_key: bool
    rebind_cred_version: int | None = None
    rebind_evaluated_element: str | None = None
    rebind_server_public_key: str | None = None
    rebind_ceremony_id: str | None = None
    rebind_ke2: str | None = None
    # The replacement credential after a credential change: a new session.
    tokens: NativeSessionOut | BrowserSessionOut | None = None


class RecoveryEscrowStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    pub_client_rec: str = Field(max_length=1800)
    reset_token: str | None = Field(default=None, max_length=2048)


class RecoveryEscrowStartOut(BaseModel):
    hold_id: str
    release_at: int
    # The login the hold is for. The device keeps it with the hold: the grant a release returns
    # is sealed to the device key AND bound to this id (``seal_recovery_grant``), so the device
    # needs it to open the grant. Only a valid reset link for the address gets this far.
    user_id: UUID


class RecoveryEscrowReleaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    # A UUID, never a free string: it becomes a recovery-service URL path segment.
    hold_id: UUID


class ReleasedFamilyBundleOut(BaseModel):
    family_id: UUID
    sealed_bundle: str


class RecoveryEscrowReleaseOut(BaseModel):
    hold_id: str
    families: list[ReleasedFamilyBundleOut]
    # base64url of the one-hour grant SEALED to the hold's ``pub_client_rec``
    # (``password_reset_hold.seal_recovery_grant``): only the device that started the hold can
    # open it. The grant authorizes ``/auth/opaque/reset/start|finish`` to set a new credential
    # with the released keys, with no second 72-hour wait. The same sealed grant comes back on
    # every release of the hold until the reset completes, the grant expires, or the hold is
    # cancelled.
    sealed_recovery_grant: str


@router.get("/vault-epoch", response_model=VaultEpochOut)
async def vault_epoch(
    request: Request,
    redis: Any = Depends(get_redis),
) -> VaultEpochOut:
    """Return the signed X-Wing grant epoch key, ``tno_mode``, and optional ``Pub_Recovery``
    escrow key."""
    await admit_request(redis, request, "vault_epoch")
    await EPOCH_STORE.sync_from_khs_if_needed()
    pub_rec = await get_recovery_hsm_client().get_pub_recovery()
    ep = EPOCH_STORE.current_epoch()
    return VaultEpochOut(
        epoch=ep.to_header_dict(),
        recovery_escrow_enabled=pub_rec is not None,
        pub_recovery=b64u_encode(pub_rec) if pub_rec is not None else None,
    )


@router.post(
    "/opaque/register/start",
    response_model=OpaqueRegisterStartOut,
    status_code=status.HTTP_200_OK,
)
async def opaque_register_start(
    req: OpaqueRegisterStartIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> OpaqueRegisterStartOut:
    """Verification on: verify-first. The reply is the same for a
    taken address and a new one (the same key-service evaluation either way), the code goes
    to the inbox, and nothing is created until ``/finish`` proves it. Verification off (a
    self-host without mail): the ceremony completes at ``/finish`` with no code. A first-owner
    setup link opens it while sign-up is closed; ``/finish`` spends the link."""
    if req.setup_token is None:
        require_open_signup()
    validate_account_acceptance(req.acceptance)
    email = req.email.strip().lower()
    verify_first = ev.verification_enabled()
    reservation = None
    setup_digest = None
    async with auth_store_transaction():
        await admit_request(redis, request, "register", email=email)
    if req.setup_token is not None:  # the database is read only once the request is admitted
        setup_digest = await owner_setup.check(session, req.setup_token)
    blinded = _decode_b64_exact(req.blinded_element, 33, "blinded_element")
    user_id, family_id = uuid4(), uuid4()
    # Always evaluate: the taken-address branch must cost the same as the new one. Before the
    # mail is reserved, so a retry after a busy key service still gets its code.
    eval_out = await get_khs_client().evaluate_oprf(
        user_ref=str(user_id), cred_version=1, blinded_element=blinded
    )
    if verify_first:
        async with auth_store_transaction():
            try:
                reservation = await reserve_auth_email(
                    MailIntent("verification", email, str(uuid4())), redis=redis
                )
            except HTTPException as exc:
                if exc.status_code != 429:
                    raise
    # Market availability is checked BEFORE the duplicate-email lookup:
    # "that email is taken" for a country we won't serve would be an existence oracle.
    refusal = await signup_country_refusal(session, req.country)
    if refusal is not None:
        raise HTTPException(
            status.HTTP_451_UNAVAILABLE_FOR_LEGAL_REASONS,
            {
                "code": "country_unavailable",
                "country": req.country,
                "message": refusal,
            },
        )
    registration: dict[str, Any] = {
        "user_id": str(user_id),
        "family_id": str(family_id),
        "email": email,
        "display_name": req.display_name.strip(),
        "family_name": req.family_name.strip(),
        "country": req.country,
        "acceptance": req.acceptance.model_dump(mode="json"),
    }
    if setup_digest is not None:
        registration["owner_setup"] = setup_digest
    if not verify_first:
        exists = await session.scalar(select(User.id).where(User.email == email))
        if exists is not None or await email_reserved(session, email):
            raise HTTPException(status.HTTP_409_CONFLICT, "email already registered")
    pub_rec = await get_recovery_hsm_client().get_pub_recovery()
    if verify_first:
        cid = uuid4().hex
        existing = await session.scalar(select(User).where(User.email == email))
        payload = {
            **registration,
            # Only the caller of this start holds the ceremony id.
            "opaque_ceremony": _ceremony_digest(cid),
            "submitted_at": datetime.now(UTC).isoformat(),
        }
        if existing is not None or await email_reserved(session, email):
            if reservation is not None and existing is not None and not existing.is_demo:
                ev.spawn_already_registered_mail(existing.email, reservation=reservation)
        elif reservation is not None:
            issued = await ev.issue_challenge(
                session,
                purpose=ev.ChallengePurpose.signup,
                reservation=reservation,
                email=email,
                payload=payload,
            )
            await session.commit()
            ev.spawn_code_mail(issued)
        else:
            # The mail cooldown sends no new code. When the person went back and started
            # again, the code already in their inbox moves to this start (the newest start
            # replaces the older one, as a mailed start does), so it still finishes. A few
            # moves per mailed code: a stranger who knows the address can displace a pending
            # sign-up no more often than a mailed start already lets them.
            pending = await ev.pending_signup(session, email)
            moves = int((pending.payload or {}).get("cooldown_moves", 0)) if pending else 0
            if pending is not None and ev.is_live(pending) and moves < _COOLDOWN_MOVES:
                pending.payload = {**payload, "cooldown_moves": moves + 1}
                await session.commit()
    else:
        cid = await _save_ceremony(redis, "reg", registration)
    return OpaqueRegisterStartOut(
        ceremony_id=cid,
        user_id=user_id,
        family_id=family_id,
        evaluated_element=b64u_encode(eval_out.evaluated_element),
        server_public_key=b64u_encode(eval_out.server_public_key),
        recovery_escrow_enabled=pub_rec is not None,
        pub_recovery=b64u_encode(pub_rec) if pub_rec is not None else None,
        verification_required=verify_first,
    )


@router.post(
    "/opaque/register/finish",
    response_model=SessionOut,
    status_code=status.HTTP_201_CREATED,
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_issuer_guard)],
)
async def opaque_register_finish(
    req: OpaqueRegisterFinishIn,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> NativeSessionOut | BrowserSessionOut:
    """Verification on: nothing exists until the mailed code is proven here. A missing or
    wrong code creates no account, issues no session and promotes nobody; the payload is
    validated first, so a malformed request never spends one of the code's attempts."""
    if req.setup_token is None:
        require_open_signup()
    verify_first = ev.verification_enabled()
    challenge: EmailChallenge | None = None
    if verify_first:
        await admit_request(redis, request, "signup_confirm")
        if not req.email_code:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, EMAIL_CODE_REQUIRED)
        challenge = await _pending_opaque_signup(session, req.ceremony_id, lock=False)
        if challenge is None or not ev.is_live(challenge):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, ev.CODE_INVALID)
        ceremony: dict[str, Any] | None = dict(challenge.payload or {})
        revision = _signup_revision(challenge)
    else:
        await admit_request(redis, request, "register")
        ceremony = await _pop_ceremony(redis, "reg", req.ceremony_id)
    if ceremony is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "registration ceremony expired")
    # A setup link opens only the ceremony it started.
    setup_digest = ceremony.get("owner_setup")
    if setup_digest is None:
        require_open_signup()
    record_bytes = _decode_b64_exact(req.opaque_record, OPAQUE_RECORD_LEN, "opaque_record")
    OpaqueRegistrationRecord.from_bytes(record_bytes)
    pub_user_kem = _decode_b64_exact(req.pub_user_kem, XWING_PK_LEN, "pub_user_kem")
    pub_user_sign = _decode_b64_exact(req.pub_user_sign, 32, "pub_user_sign")
    wrapped_user_keys = _decode_b64_exact(req.wrapped_user_keys, 93, "wrapped_user_keys")
    wrapped_vk_journal = (
        _decode_b64_exact(req.wrapped_vk_journal, 61, "wrapped_vk_journal")
        if req.wrapped_vk_journal
        else None
    )
    pub_vault = _decode_b64_exact(req.pub_vault, XWING_PK_LEN, "pub_vault")
    pub_vault_private = _decode_b64_exact(req.pub_vault_private, XWING_PK_LEN, "pub_vault_private")
    pv_owner_sig = (
        _decode_b64_exact(req.pub_vault_owner_sig, 64, "pub_vault_owner_sig")
        if req.pub_vault_owner_sig
        else b""
    )
    pvp_owner_sig = (
        _decode_b64_exact(req.pub_vault_private_owner_sig, 64, "pub_vault_private_owner_sig")
        if req.pub_vault_private_owner_sig
        else b""
    )
    w_vk = _decode_b64_exact(req.wrapped_vk, 1276, "wrapped_vk")
    kc_std = _decode_commitment(req.kc_std, "kc_std")
    kc_priv = _decode_commitment(req.kc_priv, "kc_priv")
    w_vk_sig = (
        _decode_b64_exact(req.wrapped_vk_sig, 64, "wrapped_vk_sig") if req.wrapped_vk_sig else b""
    )
    try:
        recovery_wrapped = b64u_decode(req.recovery_wrapped)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid recovery_wrapped"
        ) from exc
    if not (60 <= len(recovery_wrapped) <= 1600):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid recovery_wrapped")
    escrow_blob: bytes | None = None
    if not req.strict_tno and req.recovery_hsm_wrapped is not None:
        escrow_blob = _decode_b64_exact(
            req.recovery_hsm_wrapped, _ESCROW_V4_BLOB_LEN, "recovery_hsm_wrapped"
        )

    user_id = UUID(ceremony["user_id"])
    family_id = UUID(ceremony["family_id"])
    email = str(ceremony["email"])

    _validate_xwing_pk(pub_user_kem, "pub_user_kem")
    _validate_xwing_pk(pub_vault, "pub_vault")
    _validate_xwing_pk(pub_vault_private, "pub_vault_private")
    try:
        sign_pk = Ed25519PublicKey.from_public_bytes(pub_user_sign)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid pub_user_sign") from exc
    _verify_ed25519(
        sign_pk,
        pv_owner_sig,
        f"dm-pv-sig-v3|{family_id}|1|1|".encode("ascii") + pub_vault,
        "pub_vault_owner_sig",
    )
    _verify_ed25519(
        sign_pk,
        pvp_owner_sig,
        f"dm-pv-sig-v3|{family_id}|1|2|".encode("ascii") + pub_vault_private,
        "pub_vault_private_owner_sig",
    )
    _verify_ed25519(
        sign_pk,
        w_vk_sig,
        b"dm-fmk-sig-v3|" + f"fmk:v3:{family_id}:{user_id}:1".encode("ascii") + b"|" + w_vk,
        "wrapped_vk_sig",
    )

    await session.rollback()  # release the unlocked reads; locks start at the family
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    accepted_at: datetime | None = None
    if verify_first:
        challenge = await _pending_opaque_signup(session, req.ceremony_id, lock=True)
        if challenge is None or _signup_revision(challenge) != revision:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, ev.CODE_INVALID)
        if not ev.check_code(challenge, cast(str, req.email_code)):
            await session.commit()  # the miss counts
            raise HTTPException(status.HTTP_400_BAD_REQUEST, ev.CODE_INVALID)
        ev.consume(challenge)
        if await session.scalar(
            select(User.id).where(User.email == email)
        ) is not None or await email_reserved(session, email):
            await session.commit()
            raise HTTPException(status.HTTP_400_BAD_REQUEST, SIGNUP_UNAVAILABLE)
        try:
            # A policy published since the code was sent was never shown to this person.
            validate_account_acceptance(AccountAcceptanceRequest(**ceremony["acceptance"]))
        except HTTPException as exc:
            await session.commit()
            raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.detail) from None
        # The attestation is when the boxes were ticked, not when the code was typed.
        accepted_at = datetime.fromisoformat(ceremony["submitted_at"])
    elif await session.scalar(
        select(User.id).where(User.email == email)
    ) is not None or await email_reserved(session, email):
        # Checked again here: an address can become reserved (a rescue link restoring it)
        # between the start and this finish.
        raise HTTPException(status.HTTP_409_CONFLICT, "email already registered")
    if setup_digest is not None:
        # Spent in this account's transaction: a link makes one owner, and none once one exists.
        await owner_setup.consume(session, str(setup_digest), user_id=str(user_id))
    context = None
    async with auth_api._session_refusals(session):
        context = await auth_api._signin_context(session, request, purpose="signin")

    user = User(
        id=user_id,
        email=email,
        password_hash=unusable_password_hash(),
        opaque_record=record_bytes,
        opaque_cred_version=1,
        has_secret_key=req.has_secret_key,
        pub_user_kem=pub_user_kem,
        pub_user_sign=pub_user_sign,
        wrapped_user_keys=wrapped_user_keys,
        wrapped_vk_journal=wrapped_vk_journal,
        display_name=ceremony["display_name"],
        country=ceremony["country"],
        # Set only by the proven code; ``_maybe_promote_superuser`` trusts nothing else.
        email_verified_at=datetime.now(UTC) if verify_first else None,
        date_style="auto",
        time_style="auto",
    )
    auth_api._maybe_promote_superuser(user)
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        # A concurrent signup or invitation won the address between the check and here.
        await session.rollback()
        if verify_first:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, SIGNUP_UNAVAILABLE) from None
        raise HTTPException(status.HTTP_409_CONFLICT, "email already registered") from None

    settings = get_settings()
    await admit_person_creation(session, actor_user_id=user.id, incoming=1)
    family = Family(
        id=family_id,
        name=ceremony["family_name"],
        is_personal=True,
        member_seats=settings.default_member_seats,
        user_seats=settings.default_user_seats,
        storage_quota_bytes=(
            settings.default_storage_mb * 1024 * 1024
            if settings.default_storage_mb is not None
            else None
        ),
    )
    session.add(family)
    await session.flush()
    session.add(Membership(user_id=user.id, family_id=family.id, role=Role.owner))
    self_member = FamilyMember(
        family_id=family.id,
        user_id=user.id,
        is_self=True,
        display_name="",
    )
    session.add(self_member)
    await session.flush()
    session.add(SharingPolicy(family_id=family.id))
    await mark_rollups_current(session, family.id)
    await provision_tno_family_key(
        session,
        family.id,
        owner_user_id=user.id,
        wrapped_vk=w_vk,
        owner_signature=w_vk_sig,
        pub_vault=pub_vault,
        pub_vault_owner_sig=pv_owner_sig,
        pub_vault_private=pub_vault_private,
        pub_vault_private_owner_sig=pvp_owner_sig,
        recovery_wrapped_dek=recovery_wrapped,
        recovery_hsm_wrapped=escrow_blob,
        strict_tno=req.strict_tno,
        kc_std=kc_std,
        kc_priv=kc_priv,
    )
    async with open_public_family_cipher(session, family.id, member_id=self_member.id) as pub_c:
        self_member.display_name_ciphertext = pub_c.encrypt_str(
            ceremony["display_name"], context=self_member.aad_context("display_name_ciphertext")
        )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.unit_create,
        family_id=family.id,
        resource=str(family.id),
    )
    await session.flush()
    await record_account_acceptance(
        session, user, AccountAcceptanceRequest(**ceremony["acceptance"]), accepted_at=accepted_at
    )
    device, _ = await security_alerts.resolve_device(
        session,
        user,
        device_id=request.headers.get("x-device-id", ""),
        device_name=request.headers.get("x-device-name", ""),
        platform=request.headers.get("x-client", ""),
        user_agent=request.headers.get("user-agent", ""),
        identity=client_identity(request),
    )
    async with auth_api._session_refusals(session):
        out, _ = await auth_api._issue_session(
            session, request, response, user=user, context=context, device=device
        )
    auth_api._emit_first_session(request, user.id)
    return out


@router.post("/opaque/login/start", response_model=OpaqueLoginStartOut)
async def opaque_login_start(
    req: OpaqueLoginStartIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> OpaqueLoginStartOut:
    """OPAQUE step 1 (``KE1 -> KE2``). Charges a per-account budget refunded on valid ``KE3``.
    A mailed code's grant admits one attempt past the account's wait, charged like any other;
    the ceremony carries that admission to ``/opaque/login/finish``."""
    ke1 = _decode_b64_exact(req.ke1, 98, "ke1")
    email = req.email.strip().lower()
    owner: auth_links.OwnerAttempt | None = None
    if req.attempt_grant is not None and req.preauth_nonce is not None:
        _, owner = await auth_api.claim_signin_grant(
            session,
            redis,
            request,
            email=email,
            grant=req.attempt_grant,
            nonce=req.preauth_nonce,
        )
        reservation = owner.reservation
    else:
        reservation = require_auth_admission(
            await auth_admit(
                redis,
                purpose="login",
                identity=client_identity(request),
                account_key=auth_account_key(email),
            )
        )
    reservation_finished = False
    try:
        user = await session.scalar(select(User).where(User.email == email))
        if user is not None and (not user.is_active or user.is_demo or user.opaque_record is None):
            user = None

        blinded = ke1[:33]
        client_eph_pub = ke1[65:98]
        record: OpaqueRegistrationRecord | None = None
        if user is not None:
            try:
                record = OpaqueRegistrationRecord.from_bytes(cast(bytes, user.opaque_record))
            except OpaqueProtocolError:
                # An account rescue leaves a record nothing can open. It answers like an
                # unknown address (never a 500) until a reset installs a new credential.
                user = None
        if user is not None:
            eval_out = await get_khs_client().evaluate_oprf(
                user_ref=str(user.id),
                cred_version=user.opaque_cred_version,
                blinded_element=blinded,
                client_eph_pub=client_eph_pub,
                is_dummy=False,
            )
        else:
            eval_out = await get_khs_client().evaluate_oprf(
                user_ref=_dummy_user_ref(email),
                cred_version=1,
                blinded_element=blinded,
                client_eph_pub=client_eph_pub,
                is_dummy=True,
            )

        try:
            ke2, state = opaque_server_respond_login(
                ke1,
                server_static_pub=eval_out.server_public_key,
                record=record,
                user_identity=email,
                dummy_seed=opaque_dummy_seed(),
                precomputed_evaluated=eval_out.evaluated_element,
                precomputed_dh2=eval_out.dh2,
            )
        except OpaqueProtocolError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid ke1") from exc

        cid = await _save_ceremony(
            redis,
            "login",
            {
                "email": email,
                "user_id": str(user.id) if user is not None else None,
                "cred_version": user.opaque_cred_version if user is not None else 1,
                **({"owner": auth_links.owner_ceremony(owner)} if owner is not None else {}),
                **_ceremony_proof_state(state),
            },
        )
        finished = await auth_finish(redis, reservation, outcome="failed")
        reservation_finished = True
        if not finished:
            raise security_store_unavailable()
        return OpaqueLoginStartOut(ceremony_id=cid, ke2=b64u_encode(ke2))
    except BaseException:
        if not reservation_finished:
            with contextlib.suppress(Exception):
                await auth_finish(redis, reservation, outcome="cancelled")
        raise


@router.post(
    "/opaque/login/finish",
    response_model=SessionOut | TwofaChallengeOut | PasskeyFactorChallengeOut,
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_issuer_guard)],
)
async def opaque_login_finish(
    req: OpaqueLoginFinishIn,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> TwofaChallengeOut | PasskeyFactorChallengeOut | NativeSessionOut | BrowserSessionOut:
    """OPAQUE step 2 (``KE3`` verification). ``/opaque/login/start`` charged the account's
    failure budget for this ceremony; a bad ``KE3`` adds no second failure, and only a valid
    one with no second factor pending clears the ledger."""
    ke3 = _decode_b64_exact(req.ke3, 32, "ke3")
    ceremony = await _pop_ceremony(redis, "login", req.ceremony_id)
    # An expired, spent or made-up ceremony names no account.
    email = str(ceremony["email"]) if ceremony is not None else None
    account_key = auth_account_key(email) if email is not None else None
    owner: auth_links.OwnerAttempt | None = None
    if ceremony is not None and account_key is not None and ceremony.get("owner"):
        owner = await auth_links.resume_owner(redis, ceremony["owner"], account_key=account_key)
        reservation = owner.reservation
    else:
        reservation = require_auth_admission(
            await auth_admit(
                redis,
                purpose="opaque_login_finish",
                identity=client_identity(request),
                account_key=account_key,
            )
        )
    reservation_finished = False
    try:
        user: User | None = None
        valid = False
        if ceremony is not None and ceremony.get("user_id"):
            user = await session.get(User, UUID(str(ceremony["user_id"])))
            if (
                user is not None
                and user.is_active
                and not user.is_demo
                and user.opaque_cred_version == int(ceremony["cred_version"])
            ):
                valid = _ke3_matches(ceremony, ke3)

        if not valid or user is None:
            account_id = user.id if user is not None else None
            emit(
                SignalKind.LOGIN_FAILED,
                request=request,
                user_id=account_id,
                subject=None if account_id else email,
            )
            # The start charged this attempt; a mailed code's admission is a ``login`` one, which
            # would count it again.
            finished = await auth_finish(
                redis, reservation, outcome="failed" if owner is None else "cancelled"
            )
            reservation_finished = True
            await auth_api._record_auth_signal(
                session, AuditAction.login_failed, account_id, email=email
            )
            if not finished:
                raise security_store_unavailable()
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")

        version_before = user.token_version
        cred_before = (
            user.opaque_record,
            user.opaque_cred_version,
            user.totp_enabled,
            user.totp_secret,
        )
        # Decided once here for the ledger; ``_signin_result`` rechecks it under the account
        # lock. A valid KE3 refunds the attempt charged at /opaque/login/start by clearing
        # the ledger, but never before a pending second factor completes.
        passkey_factor = await passkey_is_only_factor(session, user)
        second_factor = user.totp_enabled or passkey_factor
        owner_challenge = None
        if owner is not None and second_factor:
            owner_challenge = await auth_api.owner_factor_challenge(
                redis, user, owner, passkey=passkey_factor
            )
            finished = True  # the challenge took the reservation over
        else:
            finished = await auth_finish(
                redis, reservation, outcome="passed" if second_factor else "complete"
            )
        reservation_finished = True
        if not finished:
            raise security_store_unavailable()

        locked = await lock_credential_user(session, user.id, token_version=version_before)
        if owner is not None:
            auth_links.recheck_owner(locked, owner)
        if (
            (
                locked.opaque_record,
                locked.opaque_cred_version,
                locked.totp_enabled,
                locked.totp_secret,
            )
            != cred_before
            or not locked.is_active
            or locked.is_demo
        ):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")
        link_epoch = auth_links.auth_credential_epoch(locked)
        auth_api._maybe_promote_superuser(locked)
        if owner_challenge is not None:
            await session.commit()
            return owner_challenge
        uid = locked.id
        result = await auth_api._signin_result(
            session, redis, request, locked, response, password_path=True
        )
        await auth_links.invalidate_changed_auth_links(
            redis, cast(User, await session.get(User, uid, populate_existing=True)), link_epoch
        )
        return result
    except BaseException:
        if not reservation_finished:
            with contextlib.suppress(Exception):
                await auth_finish(redis, reservation, outcome="cancelled")
        raise


@router.get("/vault-keys", response_model=VaultKeysOut)
async def get_vault_keys(
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> VaultKeysOut:
    """Fetch the authenticated user's MUK-wrapped key bundle and per-family wrapped keys."""
    reservation = await admit_authenticated(redis, current, request, "security_read")
    if not await auth_finish(redis, reservation, outcome="passed"):
        raise security_store_unavailable()

    user = current.user
    rows = (
        await session.execute(
            select(FamilyMemberKey, FamilyKey, Membership.role)
            .join(FamilyKey, FamilyKey.family_id == FamilyMemberKey.family_id)
            .join(
                Membership,
                (Membership.family_id == FamilyMemberKey.family_id)
                & (Membership.user_id == FamilyMemberKey.user_id),
            )
            .where(FamilyMemberKey.user_id == user.id)
        )
    ).all()

    signer_ids = {fmk.signer_user_id for fmk, _, _ in rows if fmk.signer_user_id is not None}
    signer_pubs: dict[UUID, bytes] = {}
    if signer_ids:
        signer_rows = (
            await session.execute(
                select(User.id, User.pub_user_sign).where(User.id.in_(signer_ids))
            )
        ).all()
        for sid, spub in signer_rows:
            if spub:
                signer_pubs[sid] = bytes(spub)

    family_out = [
        FamilyMemberKeyOut(
            family_id=fmk.family_id,
            key_epoch=fmk.key_epoch,
            strict_tno=fk.strict_tno,
            recovery_escrow_active=fk.recovery_hsm_wrapped is not None and not fk.strict_tno,
            # Only an owner can seal the copy again, so only an owner is asked to.
            recovery_escrow_stale=role == Role.owner
            and _escrow_sealed_by(fk, fmk.user_id)
            and _escrow_stale(fk),
            pub_vault=b64u_encode(fk.pub_vault) if fk.pub_vault else None,
            pub_vault_private=b64u_encode(fk.pub_vault_private) if fk.pub_vault_private else None,
            pub_vault_owner_sig=(
                b64u_encode(fk.pub_vault_sig[:64])
                if fk.pub_vault_sig and len(fk.pub_vault_sig) >= 96
                else None
            ),
            pub_vault_private_owner_sig=(
                b64u_encode(fk.pub_vault_private_sig[:64])
                if fk.pub_vault_private_sig and len(fk.pub_vault_private_sig) >= 96
                else None
            ),
            wrapped_vk=b64u_encode(fmk.wrapped_vk),
            signer_user_id=fmk.signer_user_id,
            signer_pub_user_sign=(
                b64u_encode(signer_pubs[fmk.signer_user_id])
                if fmk.signer_user_id and fmk.signer_user_id in signer_pubs
                else None
            ),
            signature=b64u_encode(fmk.signature) if fmk.signature else "",
        )
        for fmk, fk, role in rows
        # A wrap kept through a reset is sealed to the replaced public key: not a held key.
        if password_reset_hold.wrap_is_usable(user, fmk)
    ]

    held = {
        (fmk.family_id, fmk.key_epoch)
        for fmk, _, _ in rows
        if password_reset_hold.wrap_is_usable(user, fmk)
    }
    pending = (
        []
        if user.is_demo
        else [
            PendingFamilyKeyOut(family_id=family_id, key_epoch=epoch)
            for family_id, epoch in (
                await session.execute(
                    select(FamilyKey.family_id, FamilyKey.key_epoch)
                    .join(Membership, Membership.family_id == FamilyKey.family_id)
                    .where(Membership.user_id == user.id)
                    .order_by(FamilyKey.family_id)
                )
            ).all()
            if (family_id, epoch) not in held
        ]
    )

    demo_bundles: list[DemoVaultBundleOut] = []
    if user.is_demo:
        demo_fks = (
            await session.scalars(
                select(FamilyKey)
                .join(Membership, Membership.family_id == FamilyKey.family_id)
                .where(Membership.user_id == user.id)
            )
        ).all()
        for dfk in demo_fks:
            dbun = deterministic_demo_vault_bundle(dfk.family_id, key_epoch=dfk.key_epoch)
            assert (  # noqa: S101
                dbun.dk_private is not None
                and dbun.priv_vault_seed is not None
                and dbun.priv_vault_private_seed is not None
            )
            demo_bundles.append(
                DemoVaultBundleOut(
                    family_id=dfk.family_id,
                    key_epoch=dfk.key_epoch,
                    dk_standard=b64u_encode(bytes(dbun.dk_standard)),
                    dk_private=b64u_encode(bytes(dbun.dk_private)),
                    priv_vault_seed=b64u_encode(bytes(dbun.priv_vault_seed)),
                    priv_vault_private_seed=b64u_encode(bytes(dbun.priv_vault_private_seed)),
                )
            )

    return VaultKeysOut(
        user_id=user.id,
        has_secret_key=user.has_secret_key,
        pub_user_kem=b64u_encode(user.pub_user_kem) if user.pub_user_kem else None,
        pub_user_sign=b64u_encode(user.pub_user_sign) if user.pub_user_sign else None,
        wrapped_user_keys=b64u_encode(user.wrapped_user_keys) if user.wrapped_user_keys else None,
        wrapped_vk_journal=b64u_encode(user.wrapped_vk_journal)
        if user.wrapped_vk_journal
        else None,
        family_keys=family_out,
        pending_family_keys=pending,
        demo_bundles=demo_bundles,
        vault_epoch=EPOCH_STORE.current_epoch().to_header_dict(),
    )


def _strict_needs_opaque_proof(req: StrictTnoIn) -> bool:
    """Whether a strict-mode commit proves the current OPAQUE credential."""
    return (
        req.opaque_record is not None
        or req.wrapped_user_keys is not None
        or req.strict_tno is not None
        or req.rebind_ceremony_id is not None
        or req.rebind_ke3 is not None
    )


async def _factor_enrolled(session: AsyncSession, user: User) -> bool:
    return user.totp_enabled or await passkey_is_only_factor(session, user)


async def require_valid_escrow(owner: User, family_id: UUID, blob: bytes) -> None:
    """The recovery service can read this 72-hour copy and it names ``owner``, or a refusal."""
    try:
        await get_recovery_hsm_client().validate_escrow(
            user_id=owner.id, email=owner.email, families=[(family_id, blob)]
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 422:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid recovery escrow blob"
            ) from None
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, RECOVERY_ESCROW_SERVICE_DOWN
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, RECOVERY_ESCROW_SERVICE_DOWN
        ) from exc


@router.post(
    "/strict-tno",
    response_model=StrictTnoOut,
    responses=SECURITY_HOLD_RESPONSES,
    dependencies=[Depends(patient_replacement_guard)],
)
async def configure_strict_tno(
    req: StrictTnoIn,
    request: Request,
    response: Response,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> StrictTnoOut:
    """Owner toggle for strict mode (wiping 72h ``Pub_Recovery`` escrow, pausing
    scheduled email reports, and revoking hosted OAuth MCP grants) + optional 2-step 31-character
    Client Secret Key enrollment.

    Held on a new device like every credential change, and the step that carries the OPAQUE
    proof also needs the enrolled second factor: the KE3 proves the password only. A mailed
    code's grant goes with ``rebind_ke1``, the step that waits."""
    await require_settled_device(session, current)
    rebind_start = req.rebind_blinded_element is not None or req.rebind_ke1 is not None
    needs_opaque_proof = not rebind_start and _strict_needs_opaque_proof(req)
    factor = None
    # Refused before the admission, so a request that cannot go on spends no grant.
    membership = await session.scalar(
        select(Membership).where(
            Membership.family_id == req.family_id, Membership.user_id == current.user_id
        )
    )
    if membership is None or membership.role != Role.owner:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "only a family owner can change this setting"
        )
    fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == req.family_id))
    if fk is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "family key not found")
    blinded = (
        _decode_b64_exact(req.rebind_blinded_element, 33, "rebind_blinded_element")
        if req.rebind_blinded_element is not None
        else None
    )
    if req.rebind_ke1 is not None:
        _decode_b64_exact(req.rebind_ke1, 98, "rebind_ke1")
    reservation = await admit_authenticated(
        redis,
        current,
        request,
        "credential_change",
        owner_proof=req,
        charged_at_start=needs_opaque_proof,
    )
    reservation_finished = False
    try:
        if rebind_start:
            next_version: int | None = None
            eval_out_elem: str | None = None
            eval_out_pk: str | None = None
            if blinded is not None:
                next_version = current.user.opaque_cred_version + 1
                eval_out = await get_khs_client().evaluate_oprf(
                    user_ref=str(current.user_id),
                    cred_version=next_version,
                    blinded_element=blinded,
                )
                eval_out_elem = b64u_encode(eval_out.evaluated_element)
                eval_out_pk = b64u_encode(eval_out.server_public_key)
            rebind_cid: str | None = None
            rebind_ke2_b64: str | None = None
            if req.rebind_ke1 is not None:
                rebind_cid, rebind_ke2_b64 = await start_credential_proof(
                    redis, current.user, req.rebind_ke1, prefix="rebind", field_name="rebind_ke1"
                )
            # KE2 lets the caller test one password guess offline, so a started proof is
            # charged now; the valid KE3 on the second step clears it.
            if not await auth_finish(
                redis, reservation, outcome="failed" if rebind_cid is not None else "passed"
            ):
                raise security_store_unavailable()
            reservation_finished = True
            return StrictTnoOut(
                family_id=req.family_id,
                strict_tno=fk.strict_tno,
                recovery_escrow_active=fk.recovery_hsm_wrapped is not None and not fk.strict_tno,
                recovery_escrow_stale=_escrow_stale(fk),
                has_secret_key=current.user.has_secret_key,
                rebind_cred_version=next_version,
                rebind_evaluated_element=eval_out_elem,
                rebind_server_public_key=eval_out_pk,
                rebind_ceremony_id=rebind_cid,
                rebind_ke2=rebind_ke2_b64,
            )

        changing_cred = req.opaque_record is not None or req.wrapped_user_keys is not None
        # Step-up / current OPAQUE credential proof: required for ANY credential change
        # (whether or not has_secret_key is set) AND for toggling strict_tno in either direction.
        # Verified (and its ceremony spent, once) HERE, before any lock, so the proof's Redis
        # work never runs under the family crypto lock or the account row lock. Under the locks
        # the proven credential version must still be the current one. Three remote calls DO
        # still run under both locks: on a request without an OPAQUE proof,
        # ``auth_finish(..., "passed")`` (Redis); when an escrow blob is supplied,
        # ``validate_escrow`` (recovery service); and when strict mode
        # turns on or the credential advances, ``cancel_user_holds_or_503`` (recovery service),
        # which must stay before the commit so a failed cancel rolls the change back.
        proven_version: int | None = None
        if needs_opaque_proof:
            if not req.rebind_ceremony_id or not req.rebind_ke3:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "current OPAQUE credential proof is required",
                )
            rebind_valid = await check_credential_proof(
                redis,
                current.user,
                req.rebind_ceremony_id,
                req.rebind_ke3,
                prefix="rebind",
                field_name="rebind_ke3",
            )
            if not rebind_valid:
                # Charged once, at its start.
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid current credentials")
            factor = await auth_api.check_second_factor(
                redis,
                current,
                request,
                session,
                reservation,
                req.totp_code,
                auth_api.reauth_passkey(req),
            )
            # A valid current-credential proof clears the attempt its start charged, whatever
            # this request does next (a 409 or 422 below must not leave it charged).
            if not await auth_finish(redis, reservation, outcome="complete"):
                raise security_store_unavailable()
            reservation_finished = True
            proven_version = current.user.opaque_cred_version

        await acquire_family_crypto_lock(session, req.family_id, blocking=True)
        membership = await session.scalar(
            select(Membership)
            .where(Membership.family_id == req.family_id, Membership.user_id == current.user_id)
            .execution_options(populate_existing=True)
        )
        if membership is None or membership.role != Role.owner:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "only a family owner can change this setting"
            )
        fk = await session.scalar(
            select(FamilyKey)
            .where(FamilyKey.family_id == req.family_id)
            .execution_options(populate_existing=True)
        )
        if fk is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "family key not found")

        # A credential change ends every session, this one included, and hands this login a
        # replacement session, so the browser's context is
        # locked here, before the account (family -> context -> account), as at sign-in.
        context = None
        if changing_cred:
            async with auth_api._session_refusals(session):
                context = await auth_api._signin_context(session, request, purpose="replace")
                if (context.id if context is not None else None) != current.browser_context_id:
                    raise session_core.SessionRefusal(409, "auth_context_superseded")
        locked_user = await lock_credential_user(
            session, current.user_id, token_version=current.token_version
        )
        if changing_cred:
            async with auth_api._session_refusals(session):
                await recheck_current_session(session, current)
                await session_core.refuse_abandoned_change(
                    session, session_id=current.session_id, change_id=req.change_id
                )
        prior_epoch = auth_links.auth_credential_epoch(locked_user)
        now = datetime.now(UTC)
        if needs_opaque_proof and locked_user.opaque_cred_version != proven_version:
            # The credential changed between the proof and the locks.
            raise HTTPException(status.HTTP_409_CONFLICT, CURRENT_CREDENTIAL_CHANGED)
        if needs_opaque_proof and factor is None and await _factor_enrolled(session, locked_user):
            # A factor enrolled after the preflight: this request never proved it.
            raise HTTPException(status.HTTP_409_CONFLICT, CURRENT_CREDENTIAL_CHANGED)
        if factor is not None:
            await auth_api.recheck_reauth(session, locked_user, factor)

        cred_advanced = False
        if changing_cred:
            if (
                req.opaque_record is None
                or req.wrapped_user_keys is None
                or req.has_secret_key is None
            ):
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "opaque_record, wrapped_user_keys, and has_secret_key must be updated together",
                )
            if locked_user.wrapped_vk_journal is not None and req.wrapped_vk_journal is None:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "wrapped_vk_journal must be re-wrapped when replacing OPAQUE credentials",
                )
            if req.cred_version is None:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "cred_version is required when updating opaque_record",
                )
            if req.cred_version != locked_user.opaque_cred_version + 1:
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "stale opaque credential version; retry"
                )
            rec = _decode_b64_exact(req.opaque_record, OPAQUE_RECORD_LEN, "opaque_record")
            OpaqueRegistrationRecord.from_bytes(rec)
            w_keys = _decode_b64_exact(req.wrapped_user_keys, 93, "wrapped_user_keys")
            locked_user.opaque_cred_version = req.cred_version
            locked_user.opaque_record = rec
            locked_user.wrapped_user_keys = w_keys
            if req.wrapped_vk_journal is not None:
                locked_user.wrapped_vk_journal = _decode_b64_exact(
                    req.wrapped_vk_journal, 61, "wrapped_vk_journal"
                )
            locked_user.has_secret_key = req.has_secret_key
            await session_core.revoke_user_sessions_locked(
                session,
                user=locked_user,
                now=now,
                reason="password_change",
                replacement_device_id=current.device_id,
            )
            await revoke_all_for_user(
                session,
                locked_user.id,
                principal=current.principal,
                reason="opaque credential change",
            )
            cred_advanced = True
            await password_reset_hold.cancel_hold(
                session,
                locked_user.id,
                reason=password_reset_hold.CANCELLED_BY_PASSWORD_CHANGE,
            )

        if not needs_opaque_proof:
            if not await auth_finish(redis, reservation, outcome="passed"):
                raise security_store_unavailable()
            reservation_finished = True

        next_strict = fk.strict_tno if req.strict_tno is None else req.strict_tno
        fk.strict_tno = next_strict
        if next_strict:
            fk.recovery_hsm_wrapped = None
            fk.recovery_escrow_stale = False
            fk.recovery_escrow_owner_id = None
            # No recovery-escrow hold, and no grant a released one left, outlives strict mode.
            await password_reset_hold.cancel_escrow_hold(session, locked_user)
            await session.execute(
                update(ReportSchedule)
                .where(ReportSchedule.family_id == req.family_id, ReportSchedule.active.is_(True))
                .values(active=False)
            )
            oauth_grant_ids = select(McpGrant.id).where(
                McpGrant.family_id == req.family_id,
                McpGrant.client_id.is_not(None),
            )
            await session.execute(
                update(McpToken)
                .where(
                    McpToken.family_id == req.family_id,
                    McpToken.grant_id.in_(oauth_grant_ids),
                )
                .values(revoked_at=now, wrapped_dk_standard=None)
            )
            await session.execute(
                update(McpGrant)
                .where(
                    McpGrant.family_id == req.family_id,
                    McpGrant.client_id.is_not(None),
                    McpGrant.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            bg_grants = (
                await session.scalars(
                    select(BreakGlassGrant).where(BreakGlassGrant.family_id == req.family_id)
                )
            ).all()
            for bg in bg_grants:
                if bg.active or bg.wrapped_share_a is not None or bg.wrapped_share_b is not None:
                    await breakglass_svc.retire_grant_requests(
                        session, bg.id, reason="strict_tno_on"
                    )
                    bg.wrapped_share_a = None
                    bg.wrapped_share_b = None
                    bg.active = False
        elif req.recovery_hsm_wrapped is not None:
            escrow_blob = _decode_b64_exact(
                req.recovery_hsm_wrapped, _ESCROW_V4_BLOB_LEN, "recovery_hsm_wrapped"
            )
            await require_valid_escrow(locked_user, req.family_id, escrow_blob)
            fk.recovery_hsm_wrapped = escrow_blob
            fk.recovery_escrow_owner_id = current.user_id
            fk.recovery_escrow_stale = False

        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user_id),
            action=AuditAction.strict_mode_change,
            family_id=req.family_id,
            reason="strict_tno_on" if next_strict else "strict_tno_off",
        )
        locked_email = locked_user.email
        if next_strict or cred_advanced:
            await cancel_user_holds_or_503(
                current.user_id,
                reason="strict_tno_on" if next_strict else "password_changed",
            )
        device: UserDevice | None = None
        if cred_advanced and current.device_id is not None:
            device = await session.get(UserDevice, current.device_id)
        fresh_tokens: NativeSessionOut | BrowserSessionOut | None = None
        if cred_advanced:
            # Commits the change with the replacement session, once.
            async with auth_api._session_refusals(session):
                fresh_tokens, _ = await auth_api._issue_session(
                    session,
                    request,
                    response,
                    user=locked_user,
                    context=context,
                    device=device,
                    replaces=current.session_id,
                    change_id=req.change_id,
                )
        else:
            await session.commit()
        if cred_advanced:
            await auth_links.invalidate_auth_links(
                redis, email=locked_email, credential_epoch=prior_epoch
            )
        return StrictTnoOut(
            family_id=req.family_id,
            strict_tno=fk.strict_tno,
            recovery_escrow_active=fk.recovery_hsm_wrapped is not None and not fk.strict_tno,
            recovery_escrow_stale=_escrow_stale(fk),
            has_secret_key=locked_user.has_secret_key,
            tokens=fresh_tokens,
        )
    except BaseException:
        if not reservation_finished:
            with contextlib.suppress(Exception):
                await auth_finish(redis, reservation, outcome="cancelled")
        raise


@router.post("/recovery-escrow/start", response_model=RecoveryEscrowStartOut, status_code=201)
async def start_recovery_escrow(
    req: RecoveryEscrowStartIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> RecoveryEscrowStartOut:
    """Start a 72-hour Tier-1 recovery hold inside ``recovery-hsm``."""
    await admit_request(redis, request, "recover")
    if not recovery_hsm_enabled():
        raise HTTPException(status.HTTP_404_NOT_FOUND, RECOVERY_ESCROW_DISABLED)
    pub_client_rec = _decode_b64_exact(req.pub_client_rec, XWING_PK_LEN, "pub_client_rec")
    _validate_xwing_pk(pub_client_rec, "pub_client_rec")
    email = req.email.strip().lower()
    _unavailable = HTTPException(status.HTTP_400_BAD_REQUEST, RECOVERY_ESCROW_REFUSED)
    if not req.reset_token:
        raise _unavailable

    user = await session.scalar(select(User).where(User.email == email))
    if user is None or not user.is_active or user.is_demo or user.opaque_record is None:
        # Mirror token decode work so unknown accounts have comparable timing and identical error.
        # A login with no OPAQUE record has no credential an escrow release could replace.
        with contextlib.suppress(Exception):
            decode_token(req.reset_token, expected_type="reset")
        raise _unavailable
    if _live_staged_grant(user, datetime.now(UTC)) is not None:
        # A released hold's grant may still be finishing a reset on the device it went to;
        # a new hold replaces that release only once the grant is gone (spent, expired or
        # voided). Refused before the link is spent.
        raise _unavailable
    escrow_fks = (
        await session.scalars(
            select(FamilyKey)
            .join(Membership, Membership.family_id == FamilyKey.family_id)
            .where(
                Membership.user_id == user.id,
                Membership.role == Role.owner,
                FamilyKey.strict_tno.is_(False),
                FamilyKey.recovery_hsm_wrapped.is_not(None),
                *_usable_escrow_for(user.id),
            )
        )
    ).all()
    if not escrow_fks:
        # Nothing to escrow: refused before the link is spent, so it still works for the
        # ordinary reset. Same token work and error as every other refusal.
        with contextlib.suppress(Exception):
            decode_token(req.reset_token, expected_type="reset")
        raise _unavailable
    families = [(fk.family_id, cast(bytes, fk.recovery_hsm_wrapped)) for fk in escrow_fks]
    # One link starts escrow at most once: its mail record is spent HERE, before the
    # recovery service is called. Of two concurrent starts with one link only one gets past
    # this; the authority row is consumed again under the account lock below.
    try:
        authority_id = await _reset_token_authority(
            session, redis, user, req.reset_token, consume_mail=True
        )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_400_BAD_REQUEST:
            raise _unavailable from None
        raise
    user_id, user_email = user.id, user.email
    # The only released recovery-service hold this start may replace: the one whose grant
    # is staged here and no longer live (checked above). Any other released hold, including
    # one released after this read, makes the recovery service refuse under its own lock.
    released_hold_id = _lapsed_grant_hold_id(user)
    # The recovery-service call is made before any row lock is taken; if the locked step
    # below refuses, the hold it opened is cancelled again.
    await session.rollback()
    try:
        hsm_out = await get_recovery_hsm_client().create_hold(
            user_id=user_id,
            email=user_email,
            pub_client_rec=pub_client_rec,
            families=families,
            supersede_released_hold_id=released_hold_id,
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (409, 422):
            raise _unavailable from None
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, RECOVERY_ESCROW_SERVICE_DOWN
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, RECOVERY_ESCROW_SERVICE_DOWN
        ) from exc
    try:
        locked = await lock_credential_user(session, user_id)
        now = datetime.now(UTC)
        auth_row = await session.scalar(
            select(PasswordResetAuthority)
            .where(PasswordResetAuthority.id == authority_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if auth_row is None or auth_row.consumed_at is not None:
            raise _unavailable
        auth_row.consumed_at = now
        if _live_staged_grant(locked, now) is not None:
            raise _unavailable  # released since the check above: that recovery finishes first
        # The family's keys changed since the copies were read: the hold carries the old ones, and
        # the change may have purged the family's holds before this one was made.
        copies = await session.execute(
            select(FamilyKey.family_id, FamilyKey.recovery_hsm_wrapped).where(
                FamilyKey.family_id.in_([family_id for family_id, _ in families])
            )
        )
        if {fid: copy for fid, copy in copies} != dict(families):
            raise _unavailable
        # The later ceremony wins: a staged reset ends here, and the hold row this restarts no
        # longer names one. The owner is told the earlier request was replaced.
        earlier = await session.scalar(
            select(PasswordResetHold.id).where(PasswordResetHold.user_id == locked.id)
        )
        replaced = earlier is not None or locked.staged_credential is not None
        locked.staged_credential = None
        held = await password_reset_hold.place_hold_locked(
            session,
            locked,
            password_hash=locked.password_hash,
            now=now,
            hsm_hold_id=UUID(str(hsm_out["hold_id"])),
        )
        await session.commit()
    except BaseException:
        with contextlib.suppress(Exception):
            await session.rollback()
        # The hold just opened is named by nothing: cancelled durably, never left to mail
        # the owner and, once released, to block the next start.
        with contextlib.suppress(Exception):
            await queue_and_send_hold_end(session, user_id, hsm_out["hold_id"], reason="superseded")
        raise
    # The owner is told when the RECOVERY SERVICE releases, which is what the mail says.
    held = replace(held, release_at=datetime.fromtimestamp(int(hsm_out["release_at"]), UTC))
    await password_reset_hold.notify_hold_placed(
        session, redis, user_id=user_id, held=held, escrow=True, replaced=replaced
    )
    return RecoveryEscrowStartOut(
        hold_id=str(hsm_out["hold_id"]),
        release_at=int(hsm_out["release_at"]),
        user_id=user_id,
    )


async def _escrow_family_ids(session: AsyncSession, user_id: UUID) -> set[UUID]:
    """Families whose key this login may recover through the 72-hour escrow right now: an
    owner membership of a family that is not in strict mode and still has an escrow wrap."""
    return set(
        await session.scalars(
            select(FamilyKey.family_id)
            .join(Membership, Membership.family_id == FamilyKey.family_id)
            .where(
                Membership.user_id == user_id,
                Membership.role == Role.owner,
                FamilyKey.strict_tno.is_(False),
                FamilyKey.recovery_hsm_wrapped.is_not(None),
                *_usable_escrow_for(user_id),
                # Until the purge the recovery service still holds the keys from before a change.
                ~exists().where(
                    FamilyKeyChange.family_id == FamilyKey.family_id,
                    FamilyKeyChange.holds_to_purge.is_(True),
                ),
            )
        )
    )


def _live_staged_grant(user: User, now: datetime) -> dict[str, Any] | None:
    """The grant a released escrow hold left, while unspent, unexpired and staged against the
    current credential (any hold)."""
    staged = password_reset_hold.staged_for_current_credential(user)
    if staged is None or staged.get("kind") != password_reset_hold.STAGED_GRANT:
        return None
    try:
        expires = datetime.fromisoformat(str(staged.get("expires_at")))
    except ValueError:
        return None
    return staged if expires > now else None


def _lapsed_grant_hold_id(user: User) -> UUID | None:
    """The recovery-service hold a staged (no longer live) grant came from, if any."""
    staged = user.staged_credential
    if not isinstance(staged, dict) or staged.get("kind") != password_reset_hold.STAGED_GRANT:
        return None
    try:
        return UUID(str(staged.get("hsm_hold_id")))
    except ValueError:
        return None


def _replayable_grant(user: User, hold_id: UUID, now: datetime) -> dict[str, Any] | None:
    """The grant an earlier release of ``hold_id`` left, while it is unspent, unexpired and
    staged against the current credential."""
    staged = password_reset_hold.staged_for_current_credential(user)
    if (
        staged is None
        or staged.get("kind") != password_reset_hold.STAGED_GRANT
        or staged.get("hsm_hold_id") != str(hold_id)
        or not isinstance(staged.get("sealed_grant"), str)
    ):
        return None
    try:
        expires = datetime.fromisoformat(str(staged.get("expires_at")))
    except ValueError:
        return None
    return staged if expires > now else None


_RECOVERY_HOLD_CLOSED = {
    "code": "recovery_hold_closed",
    "message": "This recovery hold was cancelled or has already been used.",
}
# The same code and words the recovery service's own "no such hold" maps to
# (``recovery_hsm_client._hold_refusal``): one answer for an unknown address, no hold, or
# another hold id.
_RECOVERY_HOLD_NOT_FOUND = {
    "code": "recovery_hold_not_found",
    "message": "No recovery hold was found.",
}
_RECOVERY_HOLD_SUPERSEDED = {
    "code": "recovery_hold_superseded",
    "message": "This recovery request was replaced: the account's password or email changed.",
}


@router.post("/recovery-escrow/release", response_model=RecoveryEscrowReleaseOut)
async def release_recovery_escrow(
    req: RecoveryEscrowReleaseIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> RecoveryEscrowReleaseOut:
    """Release Tier-1 keys re-sealed directly to ``pub_client_rec`` once 72h have elapsed.

    Everything returned is sealed to the device key the hold was started with, so calling it
    with someone else's email and hold id yields nothing usable, and it can be repeated (a
    lost answer) until the reset completes or the hold is cancelled. At release the login
    must still own a non-strict family with an escrow wrap; only those families' bundles are
    returned, and a login with none left has its hold cancelled."""
    await admit_request(redis, request, "recover")
    if not recovery_hsm_enabled():
        raise HTTPException(status.HTTP_404_NOT_FOUND, RECOVERY_ESCROW_DISABLED)
    email = req.email.strip().lower()
    user = await session.scalar(select(User).where(User.email == email))
    usable = user is not None and user.is_active and not user.is_demo
    # One answer, after the same reads, for an unknown or inactive address and for a known
    # one with no hold or another hold id: no unauthenticated account-existence oracle.
    live_hold = await session.scalar(
        select(PasswordResetHold).where(
            PasswordResetHold.user_id == (user.id if usable and user is not None else UUID(int=0))
        )
    )
    no_hold = HTTPException(status.HTTP_404_NOT_FOUND, _RECOVERY_HOLD_NOT_FOUND)
    if not usable or user is None:
        raise no_hold
    if live_hold is None and _replayable_grant(user, req.hold_id, datetime.now(UTC)) is None:
        raise no_hold
    if live_hold is not None and live_hold.hsm_hold_id != req.hold_id:
        # The api row belongs to another ceremony (another escrow, or a reset link).
        raise no_hold
    if live_hold is not None and (
        live_hold.password_fingerprint != password_reset_hold.password_fingerprint(user)
        or live_hold.email_fingerprint != password_reset_hold.email_fingerprint(user.email)
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, _RECOVERY_HOLD_SUPERSEDED)
    owned = await _escrow_family_ids(session, user.id)
    if not owned:
        # Strict mode, a demotion or a removal since the hold began: nothing may release.
        locked = await lock_credential_user(session, user.id)
        await password_reset_hold.cancel_escrow_hold(
            session, locked, reason=password_reset_hold.CANCELLED_AT_RELEASE
        )
        queue_hold_end(locked, req.hold_id, reason=password_reset_hold.CANCELLED_AT_RELEASE)
        locked_id = locked.id
        await session.commit()
        await send_hold_ends(session, user_id=locked_id)
        raise HTTPException(status.HTTP_409_CONFLICT, _RECOVERY_HOLD_CLOSED)
    user_id = user.id
    # Refused here while the keys change: the recovery service counts a release it answered.
    await acquire_family_crypto_locks(session, owned)
    epochs = {
        family_id: epoch
        for family_id, epoch in await session.execute(
            select(FamilyKey.family_id, FamilyKey.key_epoch).where(FamilyKey.family_id.in_(owned))
        )
    }
    await session.rollback()  # no transaction held across the recovery-service call
    try:
        # Refusals (403/404 -> 404, 409, 425 with its timer) arrive as fixed-code errors.
        released = await get_recovery_hsm_client().release_hold(
            hold_id=str(req.hold_id),
            expected_user_id=str(user_id),
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, RECOVERY_ESCROW_SERVICE_DOWN
        ) from exc
    pub_client_rec = released.get("pub_client_rec")
    if not isinstance(pub_client_rec, bytes):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, RECOVERY_ESCROW_SERVICE_DOWN)
    await acquire_family_crypto_locks(session, epochs)  # families before the login, as elsewhere
    locked = await lock_credential_user(session, user_id)
    now = datetime.now(UTC)
    eligible = await _escrow_family_ids(session, locked.id) & epochs.keys()
    hold = await session.scalar(
        select(PasswordResetHold)
        .where(PasswordResetHold.user_id == locked.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    replay = _replayable_grant(locked, req.hold_id, now) if hold is None else None
    if replay is not None:  # only what the first release recorded
        eligible &= set(
            await session.scalars(
                select(FamilyKey.family_id).where(
                    FamilyKey.family_id.in_(eligible), FamilyKey.recovery_released_at.is_not(None)
                )
            )
        )
    if not eligible or (
        replay is None
        and (
            hold is None
            or hold.hsm_hold_id != req.hold_id
            or hold.password_fingerprint != password_reset_hold.password_fingerprint(locked)
            or hold.email_fingerprint != password_reset_hold.email_fingerprint(locked.email)
        )
    ):
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, _RECOVERY_HOLD_CLOSED)
    families = [
        ReleasedFamilyBundleOut(
            family_id=UUID(item["family_id"]), sealed_bundle=item["sealed_bundle"]
        )
        for item in released["families"]
        if UUID(item["family_id"]) in eligible
    ]
    if replay is not None:
        await session.rollback()  # a repeat changes nothing
        return RecoveryEscrowReleaseOut(
            hold_id=str(req.hold_id),
            families=families,
            sealed_recovery_grant=str(replay["sealed_grant"]),
        )
    # The 72 hours ran inside the recovery service, the owner was told at its start and
    # could cancel. Leave a one-time grant (stored hashed, returned sealed to the requesting
    # device) so that device can install a new credential with the keys.
    grant = secrets.token_urlsafe(32)
    sealed_grant = b64u_encode(
        password_reset_hold.seal_recovery_grant(
            grant, pub_client_rec, user_id=locked.id, hold_id=req.hold_id
        )
    )
    locked.staged_credential = {
        "kind": password_reset_hold.STAGED_GRANT,
        "grant_hash": _grant_digest(grant),
        "hsm_hold_id": str(req.hold_id),
        "sealed_grant": sealed_grant,
        "staged_cred_version": locked.opaque_cred_version,
        "expires_at": (now + timedelta(seconds=_RECOVERY_GRANT_TTL_S)).isoformat(),
    }
    # The owners are told until the keys change. Keys that changed during the call above are
    # already retired, so what went out opens nothing current.
    for item in families:
        stamped = await session.scalar(
            update(FamilyKey)
            .where(
                FamilyKey.family_id == item.family_id,
                FamilyKey.key_epoch == epochs[item.family_id],
            )
            .values(recovery_released_at=now)
            .returning(FamilyKey.family_id)
        )
        if stamped is not None:
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=str(locked.id),
                action=AuditAction.recovery_keys_released,
                family_id=item.family_id,
            )
    # Built before the hold goes, so a failure below rolls back with the hold intact.
    out = RecoveryEscrowReleaseOut(
        hold_id=str(req.hold_id), families=families, sealed_recovery_grant=sealed_grant
    )
    await session.delete(hold)
    await session.commit()
    with contextlib.suppress(Exception):  # realtime is best-effort
        await tell_owners(redis, eligible)
    return out


# --- zero-knowledge account flows -----------------------------------------------------------
# Invitation acceptance, password change, re-authentication and reset. The password never
# reaches the server.

CURRENT_CREDENTIAL_CHANGED = "Your sign-in settings changed. Please try again."
STALE_CREDENTIAL_VERSION = {
    "code": "stale_credential_version",
    "message": "Your sign-in settings changed. Start again.",
}
RESET_UNAVAILABLE = {
    "code": "reset_unavailable",
    "message": "This reset link is invalid or has expired.",
}
RECOVERY_KEY_REQUIRED = {
    "code": "recovery_key_required",
    "message": (
        "You are the only one holding this family's key. Use your recovery phrase or the "
        "72-hour recovery to reset your password."
    ),
}
POSSESSION_PROOF_INVALID = {
    "code": "possession_proof_invalid",
    "message": "That recovery phrase or key doesn't match this family.",
}
_RESET_CEREMONY_TTL_S = 900
_RECOVERY_GRANT_TTL_S = 3600
_SECRET43 = r"^[A-Za-z0-9_-]{43}$"  # base64url of 32 random bytes


class OpaqueCredentialIn(BaseModel):
    """A login credential built on the device: the OPAQUE record, the public keys, and the
    private keys wrapped under the password-derived key. No password, no private key."""

    opaque_record: str = Field(max_length=300)  # 130B
    has_secret_key: bool = False
    pub_user_kem: str = Field(max_length=1800)  # 1,216B X-Wing pk
    pub_user_sign: str = Field(max_length=64)  # 32B Ed25519 pk
    wrapped_user_keys: str = Field(max_length=200)  # 93B
    wrapped_vk_journal: str | None = Field(default=None, max_length=200)  # 61B


def _opaque_record(value: str) -> bytes:
    record = _decode_b64_exact(value, OPAQUE_RECORD_LEN, "opaque_record")
    try:
        OpaqueRegistrationRecord.from_bytes(record)
    except OpaqueProtocolError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid opaque_record") from exc
    return record


@dataclass(frozen=True)
class EmailRebind:
    """A decoded ``ChangeEmailRequest.opaque_rebind``: the login record rebuilt under the new
    address, and the same private keys wrapped again under its password-derived key."""

    cred_version: int
    record: bytes
    wrapped_user_keys: bytes
    wrapped_vk_journal: bytes | None

    def as_payload(self) -> dict[str, Any]:
        """For the email challenge that holds it until the new address is confirmed."""
        return {
            "cred_version": self.cred_version,
            "opaque_record": b64u_encode(self.record),
            "wrapped_user_keys": b64u_encode(self.wrapped_user_keys),
            "wrapped_vk_journal": b64u_encode(self.wrapped_vk_journal)
            if self.wrapped_vk_journal is not None
            else None,
        }


def email_rebind(data: dict[str, Any], user: User) -> EmailRebind:
    """Decode and validate a rebind (``OpaqueRebindRequest``, or the email challenge's stored
    copy) for ``user``; 422 before anything is spent or written. Whether it is still current
    is checked under the account lock, with the address change."""
    journal = data.get("wrapped_vk_journal")
    rebind = EmailRebind(
        cred_version=int(data["cred_version"]),
        record=_opaque_record(str(data["opaque_record"])),
        wrapped_user_keys=_decode_b64_exact(
            str(data["wrapped_user_keys"]), 93, "wrapped_user_keys"
        ),
        wrapped_vk_journal=_decode_b64_exact(str(journal), 61, "wrapped_vk_journal")
        if journal
        else None,
    )
    if user.wrapped_vk_journal is not None and rebind.wrapped_vk_journal is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "wrapped_vk_journal must be re-wrapped when replacing OPAQUE credentials",
        )
    return rebind


def _escrow_stale(fk: FamilyKey) -> bool:
    return fk.recovery_hsm_wrapped is not None and not fk.strict_tno and fk.recovery_escrow_stale


def _escrow_sealed_by(fk: FamilyKey, user_id: UUID) -> bool:
    # A copy names the owner who sealed it; one from before that was recorded counts as anyone's.
    return fk.recovery_escrow_owner_id is None or fk.recovery_escrow_owner_id == user_id


def _usable_escrow_for(user_id: UUID) -> tuple[ColumnElement[bool], ...]:
    """Filters for a copy the recovery service would open for this login: sealed for it, and
    not under an address it has since changed."""
    return (
        or_(
            FamilyKey.recovery_escrow_owner_id.is_(None),
            FamilyKey.recovery_escrow_owner_id == user_id,
        ),
        FamilyKey.recovery_escrow_stale.is_(False),
    )


async def mark_owner_escrow_stale(session: AsyncSession, user_id: UUID) -> None:
    """With an address change: every 72-hour recovery copy this login sealed, in a family it
    owns, names the old address, which the recovery service checks a hold against. Mark them out
    of date; the owner's device seals them again under the new address (``POST
    /auth/strict-tno``), and a recovery start skips them until then. A copy another
    owner sealed is left alone. The caller commits."""
    owned = select(Membership.family_id).where(
        Membership.user_id == user_id, Membership.role == Role.owner
    )
    await session.execute(
        update(FamilyKey)
        .where(
            FamilyKey.family_id.in_(owned),
            FamilyKey.recovery_hsm_wrapped.is_not(None),
            or_(
                FamilyKey.recovery_escrow_owner_id.is_(None),
                FamilyKey.recovery_escrow_owner_id == user_id,
            ),
        )
        .values(recovery_escrow_stale=True)
    )


def apply_email_rebind(user: User, rebind: EmailRebind) -> None:
    """Under the account lock, with the address change: the record must be the next version
    of the one the change was proved against, or nothing is applied. The server cannot see
    which password the device built the record from, so it may be a new one. That needs no
    more than the change already proved (the current password and the enrolled factor, as a
    password change asks), and the change already ends every session, cancels a held reset and
    tells both addresses."""
    if user.opaque_record is None or rebind.cred_version != user.opaque_cred_version + 1:
        raise HTTPException(status.HTTP_409_CONFLICT, STALE_CREDENTIAL_VERSION)
    user.opaque_record = rebind.record
    user.opaque_cred_version = rebind.cred_version
    user.wrapped_user_keys = rebind.wrapped_user_keys
    if rebind.wrapped_vk_journal is not None:
        user.wrapped_vk_journal = rebind.wrapped_vk_journal


def _credential(req: OpaqueCredentialIn, user_id: UUID) -> auth_api.OpaqueAccount:
    """Decode and validate every field; 422 before anything is spent or written."""
    record = _opaque_record(req.opaque_record)
    pub_user_kem = _decode_b64_exact(req.pub_user_kem, XWING_PK_LEN, "pub_user_kem")
    _validate_xwing_pk(pub_user_kem, "pub_user_kem")
    pub_user_sign = _decode_b64_exact(req.pub_user_sign, 32, "pub_user_sign")
    try:
        Ed25519PublicKey.from_public_bytes(pub_user_sign)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid pub_user_sign") from exc
    return auth_api.OpaqueAccount(
        user_id=user_id,
        record=record,
        has_secret_key=req.has_secret_key,
        pub_user_kem=pub_user_kem,
        pub_user_sign=pub_user_sign,
        wrapped_user_keys=_decode_b64_exact(req.wrapped_user_keys, 93, "wrapped_user_keys"),
        wrapped_vk_journal=(
            _decode_b64_exact(req.wrapped_vk_journal, 61, "wrapped_vk_journal")
            if req.wrapped_vk_journal
            else None
        ),
    )


class OpaqueInviteStartIn(BaseModel):
    """The X-Capability-Handle header carries the opened invitation offer."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["join", "graduation"]
    blinded_element: str = Field(max_length=128)  # base64url of 33B P-256 point
    # 32 random bytes the device keeps for this ceremony and presents again at /finish, so a
    # mailed code or link alone never completes it. Never the password.
    ceremony_secret: str = Field(pattern=_SECRET43, repr=False)
    # Optional: an invitation that claims a person takes that person's name.
    display_name: str | None = Field(default=None, max_length=120)
    country: CountryCode
    acceptance: AccountAcceptanceRequest


class OpaqueInviteStartOut(BaseModel):
    """Identical whether or not the invitation is available: a code was mailed if it is."""

    status: Literal["verification_sent"] = "verification_sent"
    challenge_id: UUID
    user_id: UUID
    evaluated_element: str
    server_public_key: str


class OpaqueInviteFinishIn(OpaqueCredentialIn):
    """An offer handle needs the challenge and the mailed code; a proof handle supplies both."""

    model_config = ConfigDict(extra="forbid")

    challenge_id: UUID | None = None
    code: str | None = Field(default=None, min_length=1, max_length=32)
    ceremony_secret: str = Field(pattern=_SECRET43, repr=False)

    @model_validator(mode="after")
    def proof_shape(self) -> OpaqueInviteFinishIn:
        if self.code is not None and self.challenge_id is None:
            raise ValueError("challenge_id is required")
        return self


async def _invite_start_reply(
    blinded: bytes, *, user_id: UUID, challenge_id: UUID, dummy: bool
) -> OpaqueInviteStartOut:
    evaluation = await get_khs_client().evaluate_oprf(
        user_ref=str(user_id), cred_version=1, blinded_element=blinded, is_dummy=dummy
    )
    return OpaqueInviteStartOut(
        challenge_id=challenge_id,
        user_id=user_id,
        evaluated_element=b64u_encode(evaluation.evaluated_element),
        server_public_key=b64u_encode(evaluation.server_public_key),
    )


@router.post(
    "/opaque/invitations/start",
    response_model=OpaqueInviteStartOut,
    status_code=status.HTTP_202_ACCEPTED,
    response_description="If the invitation is available, inbox proof has been requested",
)
async def opaque_invitation_start(
    req: OpaqueInviteStartIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    x_capability_handle: auth_api.CapabilityHandle = None,
) -> OpaqueInviteStartOut:
    """Start a new login for an invitation (joining or graduating): admission, offer checks
    and mailed inbox proof, with an OPRF evaluation for the new login. An unavailable
    invitation gets the same reply (and a dummy evaluation), with nothing mailed."""
    budget = StoreBudget()
    async with auth_store_transaction(budget=budget):
        await network_rate_limit(
            redis, request, "invitation", limit=60, window_seconds=60, fail_closed=True
        )
        # One sign-up budget for every new-account ceremony start, whichever invitation kind.
        await admit_request(redis, request, "register")
    validate_account_acceptance(req.acceptance)
    blinded = _decode_b64_exact(req.blinded_element, 33, "blinded_element")
    offer = await auth_api.invitation_offer_input(redis, handle=x_capability_handle)
    invitation: Invitation | None = None
    offer_hash: str | None = None
    display_name = req.display_name
    try:
        if offer is None:
            raise HTTPException(404, "invitation not found or already used")
        offer_hash = offer.token_hash
        invitation = await get_valid_invitation_by_hash(
            session, offer.token_hash, invitation_id=offer.invitation_id, lock=False
        )
        if invitation.kind != req.kind:
            raise HTTPException(404, "invitation not found or already used")
        if invitation.member_id is not None:
            member = await get_member(
                session, invitation.family_id, invitation.member_id, named=False
            )
            display_name = readable_name(member) or display_name
    except HTTPException:
        invitation = None
    if invitation is None:
        return await _invite_start_reply(blinded, user_id=uuid4(), challenge_id=uuid4(), dummy=True)
    if req.kind == "join" and not (display_name or "").strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "a name is required")
    user_id = uuid4()
    # Evaluated before anything is spent, so a retry after a busy key service still gets its code.
    reply = await _invite_start_reply(blinded, user_id=user_id, challenge_id=uuid4(), dummy=False)
    try:
        # Inside the suppression below: a recipient or per-invitation limit on a VALID
        # invitation answers exactly like an unavailable one (202), never a telling 429.
        async with auth_store_transaction(budget=budget):
            await auth_recipient_admit(redis, purpose="register", email=invitation.email)
            await invitation_attempt_limit(
                redis, invitation.id, stage="start", email=invitation.email
            )
        issued = await ip.issue_invite_challenge(
            session,
            invitation,
            password=req.ceremony_secret,
            registration={
                "display_name": req.display_name,
                "country": req.country,
                "acceptance": req.acceptance.model_dump(mode="json"),
                "submitted_at": datetime.now(UTC).isoformat(),
            },
            admission_deadline=budget.deadline(),
            offer_hash=offer_hash,
        )
    except HTTPException as exc:
        if exc.status_code not in (429, 503):
            raise
        # The caller sees the same 202 either way. Status and code only in the log.
        detail: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
        logger.warning(
            "opaque invite start suppressed status=%s code=%s kind=%s",
            exc.status_code,
            detail.get("code"),
            req.kind,
        )
        # A code this device already holds stays usable: same challenge, same bound login id.
        pending = await session.get(
            EmailChallenge, await ip.pending_invite_challenge_id(session, invitation)
        )
        bound = (pending.payload or {}).get("opaque_user_id") if pending is not None else None
        if pending is None or bound is None:
            return reply
        return await _invite_start_reply(
            blinded, user_id=UUID(bound), challenge_id=pending.id, dummy=False
        )
    # Bind the new login's id (the OPRF key is derived from it) into the committed challenge.
    binding = {
        key: value
        for key, value in cast(dict[str, Any], issued.challenge.payload).items()
        if key != "credential_commitment"
    }
    binding["opaque_user_id"] = str(user_id)
    issued.challenge.payload = {
        **binding,
        "credential_commitment": ip.credential_commitment(
            issued.challenge.id, binding, req.ceremony_secret
        ),
    }
    await session.flush()
    reply.challenge_id = issued.challenge.id
    inviter, family_id = invitation.invited_by_user_id, invitation.family_id
    await session.commit()
    ip.spawn_invite_proof_mail(issued, inviter_user_id=cast(UUID, inviter), family_id=family_id)
    return reply


@router.post(
    "/opaque/invitations/finish",
    response_model=SessionInvitationVerifiedOut,
    status_code=status.HTTP_201_CREATED,
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_issuer_guard)],
    response_description="Invitation completed after inbox proof",
)
async def opaque_invitation_finish(
    req: OpaqueInviteFinishIn,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    x_capability_handle: auth_api.CapabilityHandle = None,
) -> JSONResponse:
    """Create the login and accept the invitation. The invitation is consumed by the
    same helpers (``_check_registration_proof``, ``_finish_proved_invitation``); the login is
    created from the OPAQUE record and wrapped keys instead of a password hash.

    A joining member holds no family key yet: the family's key is wrapped to each member's
    public key by someone who has it. Until an owner/admin shares it
    (``POST /units/{id}/member-keys``), ``GET /auth/vault-keys`` lists the family under
    ``pending_family_keys`` with code ``awaiting_family_key``. A graduate owns a new family
    whose key is wrapped to their public key at once."""
    budget = StoreBudget()
    async with auth_store_transaction(budget=budget):
        await network_rate_limit(
            redis, request, "invitation", limit=60, window_seconds=60, fail_closed=True
        )
        await admit_request(redis, request, "invitation_verify")
    account = _credential(req, UUID(int=0))  # the bound id replaces this placeholder
    offer, proof = await auth_api.invitation_proof_inputs(
        redis,
        handle=x_capability_handle,
        challenge_id=req.challenge_id,
        code=req.code,
        mode="create",
    )
    if proof is None:
        raise HTTPException(400, ev.CODE_INVALID)
    invitation = await auth_api._proof_invitation(session, offer, lock=False)
    async with auth_store_transaction(budget=budget):
        await invitation_attempt_limit(redis, invitation.id, stage="verify", email=invitation.email)
    # The proof check and ``_finish_proved_invitation`` hold every authority rule.
    secret = req.ceremony_secret
    ch = await auth_api._check_registration_proof(session, invitation, proof, secret)
    # No account lookup before valid independent proof and its ceremony commitment.
    if await session.scalar(select(User.id).where(User.email == invitation.email)) is not None:
        ev.consume(ch)
        await session.commit()
        raise HTTPException(
            409,
            auth_api._GRADUATION_SIGN_IN_REQUIRED
            if invitation.kind == "graduation"
            else auth_api._SIGN_IN_REQUIRED,
        )
    account = replace(account, user_id=UUID(cast(dict[str, Any], ch.payload)["opaque_user_id"]))
    subject_proof = None
    if invitation.member_id is not None:
        try:
            member = await get_member(
                session, invitation.family_id, invitation.member_id, named=False
            )
        except HTTPException:
            raise HTTPException(400, auth_api._INVITE_UNAVAILABLE) from None
        subject_proof = (
            member.id,
            member.display_name,
            member.user_id,
            member.birth_date,
            member.birth_year,
        )
    family_id, member_id, kind = invitation.family_id, invitation.member_id, invitation.kind
    await session.commit()  # Release the short challenge-only transaction before the move-out.
    engine = ip.invitation_engine(session)
    if kind == "graduation":
        if member_id is None:
            raise HTTPException(400, auth_api._INVITE_UNAVAILABLE)
        async with (
            ip.invitation_graduation_slot(engine, family_id),
            auth_api.graduation_keys(invitation, request),
        ):
            try:
                async with prepare_move_out(
                    session,
                    family_id=family_id,
                    member_id=member_id,
                    principal=Principal.worker("graduation"),
                    lock_families=None,
                    recovery_kdf=partial(
                        auth_api._invitation_kdf, family_id=family_id, engine=engine
                    ),
                ) as prepared:
                    await ip.check_graduation_lease()
                    return await auth_api._finish_proved_invitation(
                        session,
                        request,
                        offer,
                        proof,
                        secret,
                        prepared=prepared,
                        redis=redis,
                        dispatcher=dispatcher,
                        subject_proof=subject_proof,
                        response=response,
                        opaque=account,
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
    return await auth_api._finish_proved_invitation(
        session,
        request,
        offer,
        proof,
        secret,
        prepared=None,
        redis=redis,
        dispatcher=dispatcher,
        subject_proof=subject_proof,
        response=response,
        opaque=account,
    )


class OpaqueProofStartIn(OwnerAdmissionRequest):
    model_config = ConfigDict(extra="forbid")

    ke1: str = Field(max_length=200)  # base64url of 98B KE1
    # An email change rebuilds the login record under the new address: the current password,
    # blinded, evaluated for the next credential version (``ChangeEmailRequest.opaque_rebind``).
    blinded_element: str | None = Field(default=None, max_length=128)


class OpaqueProofStartOut(BaseModel):
    ceremony_id: str
    ke2: str
    # Set only when the start carried a ``blinded_element``.
    cred_version: int | None = None
    evaluated_element: str | None = None
    server_public_key: str | None = None


async def _charged_proof_start(
    redis: Any,
    current: CurrentUser,
    request: Request,
    req: OpaqueProofStartIn | OpaqueChangePasswordStartIn,
    *,
    purpose: Any,
    prefix: str,
) -> tuple[str, str]:
    """Open a current-credential proof and charge the account's failure budget for it now.
    ``KE2`` lets the caller test one password guess offline whether or not it ever sends
    ``KE3``, so the charge cannot wait for the final message; a valid ``KE3`` clears it.

    A mailed code's grant is spent here, because this step is the one that waits. It admits
    this one proof, charged like any other; the request that carries the ``KE3`` needs no
    admission of its own (``admit_authenticated``, ``charged_at_start``)."""
    _decode_b64_exact(req.ke1, 98, "ke1")  # a malformed request spends no grant
    reservation = await admit_authenticated(redis, current, request, purpose, owner_proof=req)
    try:
        ceremony_id, ke2 = await start_credential_proof(redis, current.user, req.ke1, prefix=prefix)
    except BaseException:
        with contextlib.suppress(Exception):
            await auth_finish(redis, reservation, outcome="cancelled")
        raise
    if not await auth_finish(redis, reservation, outcome="failed"):
        raise security_store_unavailable()
    return ceremony_id, ke2


@router.post("/opaque/reauth/start", response_model=OpaqueProofStartOut)
async def opaque_reauth_start(
    req: OpaqueProofStartIn,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    redis: Any = Depends(get_redis),
) -> OpaqueProofStartOut:
    """Open a proof of the current password for ONE sensitive request (leave, erase, close
    account, API key, claim permission, step-up, cancelling a held reset, ...). That request
    then carries ``opaque_ceremony_id`` + ``opaque_ke3`` where it carried the password.

    With ``blinded_element`` (an email change) it also returns the OPRF evaluation for the
    next credential version, from which the device builds the record under the new address."""
    blinded = (
        _decode_b64_exact(req.blinded_element, 33, "blinded_element")
        if req.blinded_element is not None
        else None
    )
    ceremony_id, ke2 = await _charged_proof_start(
        redis, current, request, req, purpose="reauth", prefix="reauth"
    )
    if blinded is None:
        return OpaqueProofStartOut(ceremony_id=ceremony_id, ke2=ke2)
    next_version = current.user.opaque_cred_version + 1
    evaluation = await get_khs_client().evaluate_oprf(
        user_ref=str(current.user_id), cred_version=next_version, blinded_element=blinded
    )
    return OpaqueProofStartOut(
        ceremony_id=ceremony_id,
        ke2=ke2,
        cred_version=next_version,
        evaluated_element=b64u_encode(evaluation.evaluated_element),
        server_public_key=b64u_encode(evaluation.server_public_key),
    )


class OpaqueProofFinishIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ceremony_id: str = Field(min_length=16, max_length=64)
    ke3: str = Field(max_length=100)


@router.post("/opaque/reauth/finish", status_code=status.HTTP_204_NO_CONTENT)
async def opaque_reauth_finish(
    req: OpaqueProofFinishIn,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    redis: Any = Depends(get_redis),
) -> Response:
    """Settle a proof that was used only on the device (unlocking the keys in place, sharing
    a family key): the start charged one attempt, and a valid ``KE3`` clears it. It grants
    nothing and changes nothing else; the ceremony is spent either way."""
    reservation = await admit_authenticated(
        redis, current, request, "reauth", charged_at_start=True
    )
    settled = False
    try:
        valid = await check_credential_proof(
            redis, current.user, req.ceremony_id, req.ke3, prefix="reauth"
        )
        # Charged once, at /start. A valid proof clears the account's ledger, but with an
        # authenticator app it proves only half: clearing would reset the count of wrong codes.
        outcome: AuthOutcome = "refunded" if current.user.totp_enabled else "complete"
        if not await auth_finish(redis, reservation, outcome=outcome if valid else "cancelled"):
            raise security_store_unavailable()
        settled = True
    except BaseException:
        if not settled:
            with contextlib.suppress(Exception):
                await auth_finish(redis, reservation, outcome="cancelled")
        raise
    if not valid:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "current password is incorrect")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class OpaqueChangePasswordStartIn(OwnerAdmissionRequest):
    model_config = ConfigDict(extra="forbid")

    ke1: str = Field(max_length=200)  # proof of the CURRENT password
    blinded_element: str = Field(max_length=128)  # the NEW password, blinded


class OpaqueChangePasswordStartOut(BaseModel):
    ceremony_id: str
    ke2: str
    cred_version: int
    evaluated_element: str
    server_public_key: str


class OpaqueChangePasswordFinishIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ceremony_id: str = Field(min_length=16, max_length=64)
    ke3: str = Field(max_length=100)
    cred_version: int = Field(ge=2)
    opaque_record: str = Field(max_length=300)
    # The SAME private keys, wrapped again under the new password-derived key.
    wrapped_user_keys: str = Field(max_length=200)
    wrapped_vk_journal: str | None = Field(default=None, max_length=200)
    # The enrolled second factor: the KE3 proves the current password only. A TOTP code, or on
    # a passkey-only account a ``reauth`` passkey assertion (both fields or neither).
    totp_code: str | None = Field(default=None, min_length=4, max_length=64, repr=False)
    passkey_handle: str | None = Field(default=None, min_length=1, max_length=128, repr=False)
    passkey_assertion: dict[str, Any] | None = Field(default=None, repr=False)
    change_id: RequestId | None = Field(default=None, description=CHANGE_ID_SENT, repr=False)

    @model_validator(mode="after")
    def paired_passkey_proof(self) -> Self:
        if (self.passkey_handle is None) != (self.passkey_assertion is None):
            raise ValueError("Supply both passkey proof fields")
        if (
            self.passkey_assertion is not None
            and len(json.dumps(self.passkey_assertion).encode()) > 65536
        ):
            raise ValueError("Passkey proof is too large.")
        return self


@router.post("/opaque/change-password/start", response_model=OpaqueChangePasswordStartOut)
async def opaque_change_password_start(
    req: OpaqueChangePasswordStartIn,
    request: Request,
    current: CurrentUser = Depends(get_current_user),
    redis: Any = Depends(get_redis),
) -> OpaqueChangePasswordStartOut:
    """Step 1 of an OPAQUE password change: the ``KE2`` challenge for the CURRENT
    credential, and the OPRF evaluation for the next credential version."""
    blinded = _decode_b64_exact(req.blinded_element, 33, "blinded_element")
    if current.user.opaque_record is None:
        raise HTTPException(status.HTTP_409_CONFLICT, OPAQUE_NOT_ENROLLED)
    next_version = current.user.opaque_cred_version + 1
    ceremony_id, ke2 = await _charged_proof_start(
        redis, current, request, req, purpose="credential_change", prefix="pwchange"
    )
    evaluation = await get_khs_client().evaluate_oprf(
        user_ref=str(current.user_id), cred_version=next_version, blinded_element=blinded
    )
    return OpaqueChangePasswordStartOut(
        ceremony_id=ceremony_id,
        ke2=ke2,
        cred_version=next_version,
        evaluated_element=b64u_encode(evaluation.evaluated_element),
        server_public_key=b64u_encode(evaluation.server_public_key),
    )


async def _spend_change_factor(
    session: AsyncSession, user: User, factor: auth_api.VerifiedReauth | None
) -> None:
    """Under the account lock, before the credential changes: spend the factor the change
    was proved with, or refuse when one was enrolled after the preflight."""
    if factor is not None:
        await auth_api.recheck_reauth(session, user, factor)
    elif await _factor_enrolled(session, user):
        raise HTTPException(status.HTTP_409_CONFLICT, CURRENT_CREDENTIAL_CHANGED)


@router.post(
    "/opaque/change-password/finish",
    response_model=SessionOut,
    responses=SESSION_ERROR_RESPONSES,
    dependencies=[Depends(patient_replacement_guard)],
    response_description="Successful sign-in flow result.",
)
async def opaque_change_password_finish(
    req: OpaqueChangePasswordFinishIn,
    request: Request,
    response: Response,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> NativeSessionOut | BrowserSessionOut:
    """Step 2: verify the proof of the current credential, then replace the record and the
    password-wrapped private keys together. The key pair and every family-key wrap stay as
    they are. Every other session and API token ends; the caller keeps a fresh one.

    The enrolled second factor rides this step: the KE3 proves the password only.
    Not held on a new device, so an owner can always respond."""
    reservation = await admit_authenticated(
        redis, current, request, "credential_change", charged_at_start=True
    )
    settled = False
    try:
        if current.user.opaque_record is None:
            raise HTTPException(status.HTTP_409_CONFLICT, OPAQUE_NOT_ENROLLED)
        snapshot = (bytes(current.user.opaque_record), current.user.opaque_cred_version)
        record = _opaque_record(req.opaque_record)
        wrapped_user_keys = _decode_b64_exact(req.wrapped_user_keys, 93, "wrapped_user_keys")
        journal = (
            _decode_b64_exact(req.wrapped_vk_journal, 61, "wrapped_vk_journal")
            if req.wrapped_vk_journal
            else None
        )
        if current.user.wrapped_vk_journal is not None and journal is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "wrapped_vk_journal must be re-wrapped when replacing OPAQUE credentials",
            )
        valid = await check_credential_proof(
            redis, current.user, req.ceremony_id, req.ke3, prefix="pwchange"
        )
        if not valid:  # charged once, at /start
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "current password is incorrect")
        factor = await auth_api.check_second_factor(
            redis,
            current,
            request,
            session,
            reservation,
            req.totp_code,
            auth_api.reauth_passkey(req),
        )
        # The whole proof is valid: clear the account's ledger.
        if not await auth_finish(redis, reservation, outcome="complete"):
            raise security_store_unavailable()
        settled = True
        if req.cred_version != snapshot[1] + 1:
            raise HTTPException(status.HTTP_409_CONFLICT, STALE_CREDENTIAL_VERSION)
    except BaseException:
        if not settled:
            with contextlib.suppress(Exception):
                await auth_finish(redis, reservation, outcome="cancelled")
        raise

    async def replace_locked(user: User) -> None:
        """Under the account lock, after the session cut."""
        if user.opaque_record is None or (bytes(user.opaque_record), user.opaque_cred_version) != (
            snapshot
        ):
            raise HTTPException(status.HTTP_409_CONFLICT, CURRENT_CREDENTIAL_CHANGED)
        user.opaque_record = record
        user.opaque_cred_version = req.cred_version
        user.wrapped_user_keys = wrapped_user_keys
        if journal is not None:
            user.wrapped_vk_journal = journal
        await password_reset_hold.cancel_hold(
            session, user.id, reason=password_reset_hold.CANCELLED_BY_PASSWORD_CHANGE
        )
        user.staged_credential = None  # a released-escrow grant ends with the old password
        await ev.discard_user_challenges(session, user.id)  # a pending email change ends
        await revoke_all_for_user(
            session, user.id, principal=current.principal, reason="password change"
        )
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(user.id),
            action=AuditAction.password_change,
        )

    await session.rollback()  # release the reads above; locks start in the shared order
    async with auth_api._session_refusals(session):
        context = await auth_api._signin_context(session, request, purpose="replace")
        if (context.id if context is not None else None) != current.browser_context_id:
            raise session_core.SessionRefusal(409, "auth_context_superseded")
        user = await lock_credential_user(
            session, current.user_id, token_version=current.token_version
        )
        await recheck_current_session(session, current)
        await session_core.refuse_abandoned_change(
            session, session_id=current.session_id, change_id=req.change_id
        )
        await _spend_change_factor(session, user, factor)
        link_epoch, email = auth_links.auth_credential_epoch(user), user.email
        await session_core.revoke_user_sessions_locked(
            session,
            user=user,
            now=datetime.now(UTC),
            reason="password_change",
            replacement_device_id=current.device_id,
        )
        await replace_locked(user)
        await cancel_user_holds_or_503(user.id, reason="password_changed")
        device = (
            await session.get(UserDevice, current.device_id)
            if current.device_id is not None
            else None
        )
        out, _ = await auth_api._issue_session(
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


def _one_authority(*authorities: str | None) -> None:
    if sum(a is not None for a in authorities) != 1:
        raise ValueError("Supply the reset token, the recovery grant or the recovery phrase")


class OpaqueResetStartIn(BaseModel):
    """Exactly one authority: the mailed reset link's token, the one-time grant a released
    72-hour recovery escrow returned, or the recovery phrase of a family this login owns and
    holds the phrase for (no inbox needed)."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    reset_token: str | None = Field(default=None, min_length=1, max_length=2048, repr=False)
    recovery_grant: str | None = Field(default=None, pattern=_SECRET43, repr=False)
    recovery_phrase: str | None = Field(default=None, min_length=1, max_length=512, repr=False)
    blinded_element: str = Field(max_length=128)

    @model_validator(mode="after")
    def one_authority(self) -> OpaqueResetStartIn:
        _one_authority(self.reset_token, self.recovery_grant, self.recovery_phrase)
        return self


class ResetFamilyOut(BaseModel):
    family_id: UUID
    key_epoch: int
    role: Role
    # This login is the only holder of this family's key: the reset must prove the key.
    sole_key_holder: bool
    pub_vault: str | None = None
    # An X-Wing ciphertext to ``pub_vault``: decapsulating it proves the vault private key.
    possession_challenge: str | None = None
    # Owners only: the family key wrapped under the 24-word recovery phrase.
    recovery_wrapped: str | None = None
    recovery_salt: str | None = None
    # Owners only: this family's key can come back through the 72-hour recovery (an escrow copy
    # exists and the family is not in strict mode). Whether the server runs the recovery service
    # at all is ``GET /auth/vault-epoch`` ``recovery_escrow_enabled``.
    recovery_escrow: bool = False


class OpaqueResetStartOut(BaseModel):
    ceremony_id: str
    user_id: UUID
    cred_version: int
    evaluated_element: str
    server_public_key: str
    families: list[ResetFamilyOut]


class ResetFamilyKeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family_id: UUID
    key_epoch: int = Field(ge=1)
    wrapped_vk: str = Field(min_length=1, max_length=4096)
    signature: str = Field(min_length=1, max_length=128)
    possession_proof: str = Field(min_length=43, max_length=44)


class OpaqueResetFinishIn(OpaqueCredentialIn):
    model_config = ConfigDict(extra="forbid")

    ceremony_id: str = Field(min_length=16, max_length=64)
    email: str = Field(min_length=3, max_length=320)
    reset_token: str | None = Field(default=None, min_length=1, max_length=2048, repr=False)
    recovery_grant: str | None = Field(default=None, pattern=_SECRET43, repr=False)
    cred_version: int = Field(ge=2)
    family_keys: list[ResetFamilyKeyIn] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def one_authority(self) -> OpaqueResetFinishIn:
        # The start's authority again, or none for a phrase start: the phrase is sent once and
        # the ceremony, which only the device that started it can finish, stands for it.
        if self.reset_token is not None and self.recovery_grant is not None:
            raise ValueError("Supply the reset token or the recovery grant, not both")
        return self


class OpaqueResetOut(BaseModel):
    """``held``: nothing has changed yet; the new credential applies at ``release_at`` unless
    the owner cancels. Not held (a released recovery escrow, or the recovery phrase): it
    applies now."""

    held: bool
    release_at: datetime | None = None


def _grant_digest(grant: str) -> str:
    return hashlib.sha256(f"dossiermd/recovery-grant/v1\0{grant}".encode()).hexdigest()


def _live_grant(user: User, grant: str, now: datetime) -> bool:
    # Only a grant staged against the CURRENT credential: any credential change since voids it.
    staged = password_reset_hold.staged_for_current_credential(user)
    if staged is None or staged.get("kind") != password_reset_hold.STAGED_GRANT:
        return False
    try:
        expires = datetime.fromisoformat(str(staged.get("expires_at")))
    except ValueError:
        return False
    return expires > now and hmac.compare_digest(
        str(staged.get("grant_hash")), _grant_digest(grant)
    )


async def _grant_hold_still_live(staged_hold_id: object, user_id: UUID) -> UUID:
    """The recovery-service hold a grant came from must still be open (and released): the
    owner may have cancelled it from the emailed link after it released. A status read that
    touches no key material. Called with no transaction or lock held, so it takes plain
    values read before the rollback, never the (expired) user row. Returns the hold id."""
    try:
        hold_id = UUID(str(staged_hold_id))
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_UNAVAILABLE) from None
    try:
        state = await get_recovery_hsm_client().hold_status(
            hold_id=hold_id, expected_user_id=user_id
        )
        if state != "released":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_UNAVAILABLE)
    except HTTPException as exc:
        if exc.status_code in (404, 409):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_UNAVAILABLE) from None
        raise
    except httpx.HTTPError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, RECOVERY_ESCROW_SERVICE_DOWN
        ) from exc
    return hold_id


async def _reset_token_authority(
    session: AsyncSession, redis: Any, user: User, token: str, *, consume_mail: bool
) -> UUID:
    """The mailed reset link's live authority row for ``user``, to consume under the account
    lock. The link's mail record is checked here, and spent when asked."""
    unavailable = HTTPException(status.HTTP_400_BAD_REQUEST, RESET_UNAVAILABLE)
    ref = await password_reset_svc.lookup_reset_authority(
        session, token_hash=password_reset_svc.reset_token_hash(token)
    )
    try:
        payload = decode_token(token, expected_type="reset")
    except jwt.PyJWTError as exc:
        raise unavailable from exc
    if ref is None or ref.user_id != user.id:
        raise unavailable
    if payload.get("mail_ref") is True:
        record = await auth_links._lookup(redis, token=token, live=True, purpose="reset")
        if (
            not record
            or record["purpose"] != "reset"
            or record.get("used")
            or record["credential_epoch"] != auth_links.auth_credential_epoch(user)
            or (consume_mail and not await auth_links.consume_reset_mail(redis, record))
        ):
            raise unavailable
    return ref.reference_id


async def _consume_reset_authority_locked(
    session: AsyncSession, authority_id: UUID, now: datetime
) -> None:
    row = await session.scalar(
        select(PasswordResetAuthority)
        .where(PasswordResetAuthority.id == authority_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or row.consumed_at is not None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_UNAVAILABLE)
    row.consumed_at = now


async def _reset_subject(session: AsyncSession, email: str, token: str | None) -> User:
    """The live OPAQUE account behind ``email``, or the one fixed refusal. An
    unknown address spends the same token-decoding work as a known one."""
    user = await session.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None or not user.is_active or user.is_demo or user.opaque_record is None:
        if token is not None:
            with contextlib.suppress(Exception):
                decode_token(token, expected_type="reset")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_UNAVAILABLE)
    return user


async def _reset_families(
    session: AsyncSession, user_id: UUID
) -> list[tuple[FamilyKey, Role, bool]]:
    """Each family this login belongs to, with its role and whether it is the
    ONLY login able to open the family's key at the current epoch (losing that wrap loses the
    data). The rule itself lives in ``password_reset_hold.sole_holder_families``."""
    sole = await password_reset_hold.sole_holder_families(session, user_id)
    rows = (
        await session.execute(
            select(FamilyKey, Membership.role)
            .join(Membership, Membership.family_id == FamilyKey.family_id)
            .where(Membership.user_id == user_id)
            .order_by(FamilyKey.family_id)
        )
    ).all()
    return [(fk, role, sole.get(fk.family_id) == fk.key_epoch) for fk, role in rows]


def _possession_tag(
    shared_secret: bytes, *, family_id: UUID, user_id: UUID, key_epoch: int, binding: bytes
) -> bytes:
    """The proof a reset presents for one family: an HMAC, keyed by the secret only the vault
    private key can decapsulate, over the new public key and the new wrap it authorizes."""
    message = b"dm-reset-pop-v1|" + f"{family_id}|{user_id}|{key_epoch}|".encode("ascii") + binding
    return hmac.new(shared_secret, message, hashlib.sha256).digest()


# A well-framed v4 wrap that no phrase opens: an unknown address, or a login with no family to
# try, spends the same Argon2id work as one wrong phrase against one family.
_PHRASE_TIMING_WRAP = bytes([4]) + bytes(16 + 12 + 128 + 16)
# Every phrase check runs at least this many unwraps, so an unknown address, a login with no
# family and an owner of up to this many families take the same time. An owner of more
# families takes longer; the "recover" limit bounds how often anyone can ask.
_PHRASE_MIN_TRIES = 3


def _try_phrase(family_id: UUID, phrase: str, wrapped: bytes) -> bool:
    try:
        unwrap_recovery_v4(family_id, phrase, wrapped)
    except Exception:  # noqa: BLE001 - a wrong phrase is a GCM refusal
        return False
    return True


# The authority a phrase start leaves in its ceremony: never a digest (which is hex), and what a
# finish that carries neither a token nor a grant must match.
_PHRASE_AUTHORITY = "phrase"


def _authority_digest(req: OpaqueResetStartIn | OpaqueResetFinishIn) -> str:
    """What the start's ceremony remembers of its authority, for the finish to match."""
    secret = req.recovery_grant or req.reset_token
    return _PHRASE_AUTHORITY if secret is None else _grant_digest(secret)


async def _phrase_authority(session: AsyncSession, user: User | None, phrase: str) -> UUID:
    """The family whose recovery phrase this is, when ``user`` owns it, is the login the
    phrase was issued to and the phrase was never shown to anyone else, else the one fixed
    refusal. Every owned family's wrap is tried, whichever matches, padded to
    ``_PHRASE_MIN_TRIES``, so the work done does not say which check failed. The phrase opens
    the family key here and is then dropped: it is never stored, and nothing it opens leaves
    this function."""
    keys: list[FamilyKey] = []
    if user is not None:
        keys = list(
            await session.scalars(
                select(FamilyKey)
                .join(Membership, Membership.family_id == FamilyKey.family_id)
                .where(
                    Membership.user_id == user.id,
                    Membership.role == Role.owner,
                    FamilyKey.recovery_wrapped_dek.is_not(None),
                )
                .order_by(FamilyKey.family_id)
            )
        )
    tries: list[tuple[UUID, bytes]] = []
    for key in keys:
        wrapped = bytes(cast(bytes, key.recovery_wrapped_dek))
        if len(wrapped) != RECOVERY_WRAP_V4_LEN or wrapped[0] != RECOVERY_WRAP_V4_VERSION:
            wrapped = _PHRASE_TIMING_WRAP  # not a phrase wrap: the same work, and no match
        tries.append((key.family_id, wrapped))
    tries += [(UUID(int=0), _PHRASE_TIMING_WRAP)] * (_PHRASE_MIN_TRIES - len(keys))
    # One admitted KDF operation for the whole check: an anonymous caller's Argon2id work
    # takes a slot in the process KDF lane like every other public derive.
    opened = await run_kdf(lambda: [_try_phrase(fid, phrase, wrapped) for fid, wrapped in tries])
    found: UUID | None = None
    for key, ok in zip(keys, opened, strict=False):
        if (
            ok
            and found is None
            and user is not None
            and key.recovery_holder_user_id == user.id
            and not key.recovery_phrase_disclosed
        ):
            found = key.family_id
    if found is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_UNAVAILABLE)
    return found


def _phrase_wrap_digest(wrapped: bytes | None) -> str:
    return hashlib.sha256(bytes(wrapped or b"")).hexdigest()


async def _phrase_family_still_holds(
    session: AsyncSession, user_id: UUID, family_id: UUID, wrap_digest: str
) -> bool:
    """Under the locks: the phrase still authorizes this login (same wrap, still the owner and
    the holder, still undisclosed)."""
    key = await session.scalar(
        select(FamilyKey)
        .where(FamilyKey.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    role = await session.scalar(
        select(Membership.role).where(
            Membership.family_id == family_id, Membership.user_id == user_id
        )
    )
    return (
        key is not None
        and role == Role.owner
        and key.recovery_holder_user_id == user_id
        and not key.recovery_phrase_disclosed
        and hmac.compare_digest(_phrase_wrap_digest(key.recovery_wrapped_dek), wrap_digest)
    )


async def _apply_phrase_reset(
    session: AsyncSession,
    request: Request,
    redis: Any,
    locked: User,
    credential: dict[str, Any],
    *,
    now: datetime,
) -> OpaqueResetOut:
    """A recovery-phrase reset applies now, as the legacy phrase recovery did: the phrase is
    the strongest proof the account has, and its holder may have lost the inbox. Every device
    is signed out, passkeys removed, and the address is told."""
    prior_epoch, email, user_id = auth_links.auth_credential_epoch(locked), locked.email, locked.id
    session_state = await session_core.lock_user_session_state_locked(session, user=locked)
    await password_reset_hold.cancel_hold(
        session, user_id, reason=password_reset_hold.CANCELLED_BY_RECOVERY
    )
    try:
        await password_reset_hold.apply_opaque_reset_locked(
            session, locked, credential, now=now, locked=session_state, email_proved=False
        )
    except password_reset_hold.SoleKeyHolderError:
        raise HTTPException(status.HTTP_409_CONFLICT, RECOVERY_KEY_REQUIRED) from None
    await session.commit()
    await send_hold_ends(session, user_id=user_id)
    emit(SignalKind.RECOVERY_USED, request=request, user_id=user_id)
    await auth_links.invalidate_auth_links(redis, email=email, credential_epoch=prior_epoch)
    spawn_email(
        send_email(
            MailIntent("security", email, str(uuid4()), user_id, None),
            subject="Your DossierMD password was reset",
            text=(
                "Your DossierMD password was just reset using your recovery phrase. Every "
                "device was signed out and your passkeys were removed.\n\nIf this wasn't you, "
                "someone has your recovery phrase: reset your password now, then issue a new "
                "phrase from Settings → Security."
            ),
        ),
        label="recovery-reset",
    )
    return OpaqueResetOut(held=False)


@router.post("/opaque/reset/start", response_model=OpaqueResetStartOut)
async def opaque_reset_start(
    req: OpaqueResetStartIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> OpaqueResetStartOut:
    """Step 1 of an OPAQUE reset. The authority (reset link or recovery grant) is
    checked but not spent. Returns the OPRF evaluation for the next credential version and,
    for each family, what the device needs to prove it still holds that family's key: a
    possession challenge, and for an owner the recovery-phrase wrap (useless without the
    256-bit phrase).

    With the recovery phrase the phrase itself is checked here, against the wrap of a family
    this login owns and holds the phrase for, under the stricter account-recovery budget."""
    await admit_request(redis, request, "reset_password")
    blinded = _decode_b64_exact(req.blinded_element, 33, "blinded_element")
    phrase_family: UUID | None = None
    if req.recovery_phrase is not None:
        try:
            TypeAdapter(NormalizedEmail).validate_python(req.email.strip())
        except ValidationError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_UNAVAILABLE) from exc
        await admit_request(redis, request, "recover", email=req.email)
        # Looked up as the finish (``_reset_subject``) and the record's identity spell it.
        subject = await session.scalar(select(User).where(User.email == req.email.strip().lower()))
        if subject is None or not subject.is_active or subject.is_demo:
            subject = None
        if subject is not None and subject.opaque_record is None:
            subject = None
        phrase_family = await _phrase_authority(session, subject, req.recovery_phrase)
        user = cast(User, subject)
    else:
        user = await _reset_subject(session, req.email, req.reset_token)
    if req.recovery_grant is not None:
        if not _live_grant(user, req.recovery_grant, datetime.now(UTC)):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, RESET_UNAVAILABLE)
        await _grant_hold_still_live(
            (password_reset_hold.staged_for_current_credential(user) or {}).get("hsm_hold_id"),
            user.id,
        )
    elif req.reset_token is not None:
        await _reset_token_authority(session, redis, user, req.reset_token, consume_mail=False)
    next_version = user.opaque_cred_version + 1
    evaluation = await get_khs_client().evaluate_oprf(
        user_ref=str(user.id), cred_version=next_version, blinded_element=blinded
    )
    families: list[ResetFamilyOut] = []
    challenges: dict[str, dict[str, Any]] = {}
    phrase: dict[str, Any] = {}
    for fk, role, sole in await _reset_families(session, user.id):
        if fk.family_id == phrase_family:
            phrase = {
                "phrase_family": str(phrase_family),
                "phrase_wrap": _phrase_wrap_digest(fk.recovery_wrapped_dek),
            }
        challenge = None
        if fk.pub_vault:
            ciphertext, shared = xwing_encaps(bytes(fk.pub_vault))
            challenge = b64u_encode(ciphertext)
            challenges[str(fk.family_id)] = {"epoch": fk.key_epoch, "ss": b64u_encode(shared)}
        owner = role == Role.owner and fk.recovery_wrapped_dek is not None
        families.append(
            ResetFamilyOut(
                family_id=fk.family_id,
                key_epoch=fk.key_epoch,
                role=role,
                sole_key_holder=sole,
                pub_vault=b64u_encode(fk.pub_vault) if fk.pub_vault else None,
                possession_challenge=challenge,
                recovery_wrapped=b64u_encode(cast(bytes, fk.recovery_wrapped_dek))
                if owner
                else None,
                recovery_salt=b64u_encode(fk.recovery_salt) if owner and fk.recovery_salt else None,
                recovery_escrow=role == Role.owner
                and not fk.strict_tno
                and fk.recovery_hsm_wrapped is not None
                and not fk.recovery_escrow_stale
                and _escrow_sealed_by(fk, user.id),
            )
        )
    ceremony_id = await _save_ceremony(
        redis,
        "reset",
        {
            "user_id": str(user.id),
            "cred_version": next_version,
            "authority": _authority_digest(req),
            "families": challenges,
            **phrase,
        },
        ttl=_RESET_CEREMONY_TTL_S,
    )
    return OpaqueResetStartOut(
        ceremony_id=ceremony_id,
        user_id=user.id,
        cred_version=next_version,
        evaluated_element=b64u_encode(evaluation.evaluated_element),
        server_public_key=b64u_encode(evaluation.server_public_key),
        families=families,
    )


@router.post("/opaque/reset/finish", response_model=OpaqueResetOut)
async def opaque_reset_finish(
    req: OpaqueResetFinishIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> OpaqueResetOut:
    """Step 2. Forgetting the password loses the password-derived key, so the reset carries a
    whole new credential: record, key pair, wrapped private keys and, for each family whose
    key the device could recover, that key wrapped to the new public key.

    What the server verifies: the inbox proof (or recovery grant); and, per family wrap, a
    possession proof only the family's vault private key can produce, bound to the new public
    key and the new wrap. It cannot tell a recovery phrase from an escrow release or a device
    that still held the key, and it cannot check the wrap's contents. A family whose only key
    holder is this login must be proven, or nothing is staged (409 ``recovery_key_required``):
    an inbox reader alone can never replace the only copy of a family's key.

    With a reset link the new credential is only STAGED: the current record, keys and wraps
    stay untouched for 72 hours, the owner is told at once and can cancel, and cancelling
    discards the stage. When the hold releases the sole-holder rule is checked again under
    the family locks (a key may have rotated since): a stage that no longer covers a family
    only this login can open is refused and its hold cancelled. Applying never deletes a wrap
    it does not replace. With a recovery grant (the 72 hours already ran inside the recovery
    service) it applies now. No session is issued either way; sign in afterwards."""
    await admit_request(redis, request, "reset_password")
    account = _credential(req, UUID(int=0))
    refused = HTTPException(status.HTTP_400_BAD_REQUEST, RESET_UNAVAILABLE)
    user = await _reset_subject(session, req.email, req.reset_token)
    account = replace(account, user_id=user.id)
    ceremony = await _pop_ceremony(redis, "reset", req.ceremony_id)
    authority = ceremony.get("authority") if ceremony is not None else None
    if (
        ceremony is None
        or ceremony.get("user_id") != str(user.id)
        or not isinstance(authority, str)
        or not authority.isascii()
        or not hmac.compare_digest(authority, _authority_digest(req))
    ):
        raise refused
    phrase_family: UUID | None = None
    if authority == _PHRASE_AUTHORITY:
        if "phrase_family" not in ceremony:
            raise refused
        phrase_family = UUID(str(ceremony["phrase_family"]))
    if int(ceremony["cred_version"]) != req.cred_version or (
        req.cred_version != user.opaque_cred_version + 1
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, STALE_CREDENTIAL_VERSION)
    signer = Ed25519PublicKey.from_public_bytes(account.pub_user_sign)
    challenges = cast(dict[str, dict[str, Any]], ceremony.get("families") or {})
    staged_keys: list[dict[str, Any]] = []
    for item in req.family_keys:
        issued = challenges.get(str(item.family_id))
        try:
            wrapped_vk = b64u_decode(item.wrapped_vk)
            signature = b64u_decode(item.signature)
            possession = b64u_decode(item.possession_proof)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid base64url encoding"
            ) from exc
        if not wrapped_vk or len(wrapped_vk) > 3072 or issued is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, POSSESSION_PROOF_INVALID)
        if int(issued["epoch"]) != item.key_epoch:
            raise HTTPException(status.HTTP_409_CONFLICT, STALE_CREDENTIAL_VERSION)
        expected = _possession_tag(
            b64u_decode(str(issued["ss"])),
            family_id=item.family_id,
            user_id=user.id,
            key_epoch=item.key_epoch,
            binding=hashlib.sha256(account.pub_user_kem + wrapped_vk).digest(),
        )
        if not hmac.compare_digest(expected, possession):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, POSSESSION_PROOF_INVALID)
        _verify_ed25519(
            signer,
            signature,
            b"dm-fmk-sig-v3|"
            + f"fmk:v3:{item.family_id}:{user.id}:{item.key_epoch}".encode("ascii")
            + b"|"
            + wrapped_vk,
            "family key signature",
        )
        staged_keys.append(
            {
                "family_id": str(item.family_id),
                "key_epoch": item.key_epoch,
                "wrapped_vk": b64u_encode(wrapped_vk),
                "signature": b64u_encode(signature),
            }
        )
    credential = {
        "cred_version": req.cred_version,
        "opaque_record": b64u_encode(account.record),
        "has_secret_key": account.has_secret_key,
        "pub_user_kem": b64u_encode(account.pub_user_kem),
        "pub_user_sign": b64u_encode(account.pub_user_sign),
        "wrapped_user_keys": b64u_encode(account.wrapped_user_keys),
        "wrapped_vk_journal": b64u_encode(account.wrapped_vk_journal)
        if account.wrapped_vk_journal
        else None,
        "family_keys": staged_keys,
    }
    snapshot = (
        bytes(cast(bytes, user.opaque_record)),
        user.opaque_cred_version,
        user.token_version,
    )
    # Refused before the link is spent, and checked again under the locks below.
    if await password_reset_hold.unprotected_sole_families(session, user.id, credential):
        raise HTTPException(status.HTTP_409_CONFLICT, RECOVERY_KEY_REQUIRED)
    authority_id: UUID | None = None
    grant_hold_id: UUID | None = None
    if req.recovery_grant is not None and not _live_grant(
        user, req.recovery_grant, datetime.now(UTC)
    ):
        raise refused
    if req.reset_token is not None:
        # Spend the link's mail record before the lock (no Redis under it).
        authority_id = await _reset_token_authority(
            session, redis, user, req.reset_token, consume_mail=True
        )
    subject_id = user.id
    staged_hold_id = (password_reset_hold.staged_for_current_credential(user) or {}).get(
        "hsm_hold_id"
    )
    family_ids = await password_reset_hold.reset_family_ids(session, subject_id, credential)
    await session.rollback()  # release the reads; locks start at the families
    if req.recovery_grant is not None:
        # The LAST await before the locks: no recovery-service call is made under a row lock,
        # so the hold's status is read as late as that allows. Remaining window: a cancel
        # from the emailed link that lands after this read and before the commit below (the
        # lock waits plus the apply) does not stop this reset.
        grant_hold_id = await _grant_hold_still_live(staged_hold_id, subject_id)
    await acquire_family_crypto_locks(session, family_ids)
    try:
        locked = await lock_credential_user(session, subject_id, token_version=snapshot[2])
    except HTTPException:
        # Changed or closed since the checks above. Never a 401 on this anonymous route: a
        # client would read it as its own session ending.
        raise refused from None
    now = datetime.now(UTC)
    if (
        locked.opaque_record is None
        or (bytes(locked.opaque_record), locked.opaque_cred_version) != snapshot[:2]
        or not locked.is_active
        or locked.is_demo
        or await password_reset_hold.reset_family_ids(session, locked.id, credential) != family_ids
    ):
        raise refused
    if await password_reset_hold.unprotected_sole_families(session, locked.id, credential):
        raise HTTPException(status.HTTP_409_CONFLICT, RECOVERY_KEY_REQUIRED)
    if phrase_family is not None:
        if not await _phrase_family_still_holds(
            session, locked.id, phrase_family, str(ceremony["phrase_wrap"])
        ):
            raise refused
        return await _apply_phrase_reset(session, request, redis, locked, credential, now=now)
    if req.recovery_grant is None:
        if authority_id is None:
            raise refused
        await _consume_reset_authority_locked(session, authority_id, now)
        held = await password_reset_hold.stage_opaque_reset_locked(
            session, locked, credential=credential, now=now
        )
        user_id = locked.id
        await session.commit()
        await password_reset_hold.notify_hold_placed(session, redis, user_id=user_id, held=held)
        return OpaqueResetOut(held=True, release_at=held.release_at)
    if not _live_grant(locked, req.recovery_grant, now) or (
        password_reset_hold.staged_for_current_credential(locked) or {}
    ).get("hsm_hold_id") != str(grant_hold_id):
        raise refused
    prior_epoch, email, user_id = (
        auth_links.auth_credential_epoch(locked),
        locked.email,
        locked.id,
    )
    session_state = await session_core.lock_user_session_state_locked(session, user=locked)
    try:
        await password_reset_hold.apply_opaque_reset_locked(
            session, locked, credential, now=now, locked=session_state
        )
    except password_reset_hold.SoleKeyHolderError:
        raise HTTPException(status.HTTP_409_CONFLICT, RECOVERY_KEY_REQUIRED) from None
    await session.execute(delete(PasswordResetHold).where(PasswordResetHold.user_id == user_id))
    # The reset is done: the released hold's row (address, device key, wrapped bundles) is
    # deleted after the commit, queued here so a failed call is retried by the minute cron.
    queue_hold_end(locked, grant_hold_id, reason="completed", op="complete")
    await session.commit()
    await send_hold_ends(session, user_id=user_id)
    emit(SignalKind.RESET_COMPLETED, request=request, user_id=user_id)
    await auth_links.invalidate_auth_links(redis, email=email, credential_epoch=prior_epoch)
    spawn_email(
        send_email(
            MailIntent("security", email, str(uuid4()), user_id, None),
            subject="Your DossierMD password was reset",
            text=(
                "Your account recovery has finished and your new password is now in effect. "
                "Every device was signed out and your passkeys were removed. Sign in with "
                "your new password.\n\nIf this wasn't you, reset your password now and review "
                "Settings → Security."
            ),
        ),
        label="password-reset",
    )
    return OpaqueResetOut(held=False)
