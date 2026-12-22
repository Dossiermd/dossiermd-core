"""Shared FastAPI dependencies: authentication and family-scope resolution."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import activate_key_unwrap_aggregation
from app.config import get_settings
from app.db import get_session
from app.models.admin_user import ADMIN_ROLE_RANK, AdminRole, AdminUser
from app.models.api_key import PersonalAccessToken
from app.models.device import UserDevice
from app.models.family import FamilyMember, Membership, Role
from app.models.user import User
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.rls import grant_session_rls_family
from app.security.tokens import InvalidTokenBindingError, decode_token
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.members import get_member
from app.services.secops import SignalKind, emit
from app.services.secops.collector import note_fault
from app.tasks import InlineDispatcher, TaskDispatcher

# The largest ``offset`` a list endpoint takes. Past the database's integer range an offset
# is an unhandled 500; a smaller absurd value only skips everything.
OFFSET_MAX = 1_000_000_000


def get_dispatcher(request: Request) -> TaskDispatcher:
    """The background-task dispatcher chosen at startup (ARQ, or inline fallback)."""
    return getattr(request.app.state, "dispatcher", None) or InlineDispatcher()


def get_redis(request: Request):
    """The shared async Redis client, or None when Redis is unavailable."""
    return getattr(request.app.state, "redis", None)


def get_redis_degraded(request: Request, redis: Any = Depends(get_redis)) -> bool:
    """Keep second-factor checks closed after a configured Redis connection fails."""
    # A request that captured None before re-arm must retry with the new client.
    return bool(
        getattr(request.app.state, "redis_degraded", False)
        or (redis is None and hasattr(request.app.state, "redis_degraded"))
    )


@dataclass
class CurrentUser:
    user: User
    principal: Principal
    # The signed-in device row id (JWT ``did`` claim, app/models/device.py) — None for
    # tokens minted before the device registry, PATs, and worker principals.
    device_id: uuid.UUID | None = None
    device_epoch: int | None = None
    # Enforce: the validated rotating-session binding, captured as scalars at
    # authentication time; None for prepare JWTs, PATs and worker principals.
    session_id: uuid.UUID | None = None
    browser_context_id: uuid.UUID | None = None
    browser_epoch: int | None = None
    # An API token's effective scopes; None for a session, which has no scope limit.
    scopes: frozenset[str] | None = None
    user_id: uuid.UUID = field(init=False)
    token_version: int = field(init=False)

    def __post_init__(self) -> None:
        # Keep authentication-time values even when a transaction restart expires user.
        self.user_id = self.user.id
        self.token_version = self.user.token_version


def session_refused(code: str, message: str) -> HTTPException:
    """A session refusal with the machine-readable reason clients use to end it.

    ``refresh_expired`` is the only reason mobile clients keep their encrypted offline
    queue and vault; ``invalid``, ``revoked`` and ``device_revoked`` wipe them.
    /auth/refresh checks user -> token_version -> device -> expiry, so ``refresh_expired``
    means the session was otherwise valid. An expired token never stamps its device.
    Access and SSE device refusals carry the same ``device_revoked`` signal as refresh.
    """
    return HTTPException(status.HTTP_401_UNAUTHORIZED, {"code": code, "message": message})


async def get_active_device(
    session: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID
) -> UserDevice:
    """Load the token's device by primary key and enforce per-device sign-out."""
    device = await session.get(UserDevice, device_id, populate_existing=True)
    if device is None or device.user_id != user_id or device.revoked_at is not None:
        raise session_refused("device_revoked", "session expired, please sign in again")
    return device


async def get_signed_device(
    session: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID, signed_epoch: object
) -> UserDevice:
    """Prepare JWTs: the token's device must be active AND still at the epoch it was signed at.

    Every sign-out raises ``auth_epoch``, and a later sign-in on the same install only clears
    ``revoked_at``, so the epoch is what keeps a token copied before a sign-out dead after the
    owner signs back in. A device-bound token without the ``de`` claim is refused
    outright: every prepare pair has carried it since the device registry, and no older
    sessions need to survive (the simplest safe rule).
    """
    device = await get_active_device(session, user_id, device_id)
    if type(signed_epoch) is not int or signed_epoch != device.auth_epoch:
        raise session_refused("device_revoked", "session expired, please sign in again")
    return device


async def _membership(
    session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID
) -> Membership | None:
    return (
        await session.execute(
            select(Membership)
            .where(Membership.user_id == user_id, Membership.family_id == family_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def user_is_member(session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID) -> bool:
    return await _membership(session, user_id, family_id) is not None


async def user_is_admin(session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID) -> bool:
    m = await _membership(session, user_id, family_id)
    return m is not None and m.role in (Role.owner, Role.admin)


# Role hierarchy: owner > admin > member > viewer. A viewer is read-only.
_ROLE_RANK: dict[Role, int] = {Role.viewer: 0, Role.member: 1, Role.admin: 2, Role.owner: 3}


async def user_can_write(session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID) -> bool:
    m = await _membership(session, user_id, family_id)
    return m is not None and _ROLE_RANK[m.role] >= _ROLE_RANK[Role.member]


def _note_token_refusal(exc: jwt.PyJWTError) -> None:
    if isinstance(exc, jwt.ExpiredSignatureError):
        return
    # A refused alg header is the alg=none forgery, not a token from the wrong realm.
    forged = isinstance(exc, jwt.DecodeError | jwt.InvalidAlgorithmError)
    reason = "signature" if forged else "realm"
    emit(SignalKind.TOKEN_INVALID, attrs={"reason": reason})


async def get_current_user(
    request: Request,
    authorization: str = Header(default=""),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    try:
        payload = decode_token(token, expected_type="access")
    except InvalidTokenBindingError as exc:
        _note_token_refusal(exc)
        raise session_refused("invalid", "invalid token") from exc
    except jwt.PyJWTError as exc:
        _note_token_refusal(exc)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from exc

    chain = None
    if _enforce():
        # Every enforced request rereads its session, device and context; a targeted
        # sign-out or reuse revocation ends this access at once, with no tv bump.
        chain = await _validated_session(session, payload, "user")
    user = await session.get(User, uuid.UUID(payload["sub"]))
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "inactive or unknown user")
    # Revocation: the token's version must match the user's current one. A password
    # change / reset / account close bumps token_version, invalidating old tokens.
    if int(payload.get("tv", 0)) != user.token_version:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "session expired, please sign in again")
    if user.is_demo and request.method not in {"GET", "HEAD", "OPTIONS"}:
        # The shared demo account is read-only, enforced here at the single auth choke
        # point every authenticated mutation passes through (layer 2
        # — belt over the viewer role's braces; it also closes non-family writes like
        # PATCH /me, password change, close-account, and POST /units). Read-only POSTs
        # are allowlisted: POST .../documents/{id}/extract only decrypts + previews
        # candidate readings (no DB writes), and the supervised parse-review demo flow is
        # dead without it. Any future read-only POST must be consciously added here.
        path = request.url.path
        route = request.scope.get("route")
        # hubs: a READ — the unsaved tile list is too long for a query string.
        hub_read = request.method == "POST" and getattr(route, "path", None) == (
            "/families/{family_id}/members/{member_id}/hub-data"
        )
        if not (hub_read or ("/documents/" in path and path.endswith("/extract"))):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "the demo account is read-only")
    # A live request fans out many crypto-boundary opens; fold their key_unwrap audit
    # rows into one aggregated row for this request (no-op for worker/CLI, which never
    # pass through here). Scoped to this request's session — see activate_… docstring.
    activate_key_unwrap_aggregation(session)
    # check the request's vault grant against the family's key commitments
    # before any handler reads it. It never writes and raises no signal (no membership yet).
    from app.security.grant_context import check_request_grant

    await check_request_grant(session, user.id)
    # Extensions hear which client platform an authenticated request came from (X-Client
    # header). A hook never raises and never touches THIS request's session; the core has none.
    client_header = request.headers.get("x-client", "").strip().lower()
    if client_header:
        from app.extensions import notify_authenticated

        await notify_authenticated(
            getattr(request.app.state, "redis", None), user.id, client_header
        )
    if chain is not None:
        return CurrentUser(
            user=user,
            principal=Principal.user(str(user.id)),
            device_id=chain.device_id,
            device_epoch=chain.device_epoch,
            session_id=chain.id,
            browser_context_id=chain.browser_context_id,
            browser_epoch=chain.browser_epoch,
        )
    device_id: uuid.UUID | None = None
    if payload.get("did"):
        try:
            device_id = uuid.UUID(str(payload["did"]))
        except ValueError as exc:
            raise session_refused("invalid", "invalid token") from exc
    device_epoch = None
    if device_id is not None:
        device = await get_signed_device(session, user.id, device_id, payload.get("de"))
        device_epoch = device.auth_epoch
    return CurrentUser(
        user=user,
        principal=Principal.user(str(user.id)),
        device_id=device_id,
        device_epoch=device_epoch,
    )


def _enforce() -> bool:
    from app.config import get_settings

    return get_settings().session_mode == "enforce"


async def _validated_session(session: AsyncSession, payload: dict[str, Any], realm: str) -> Any:
    from datetime import UTC, datetime

    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.exc import TimeoutError as PoolTimeoutError

    from app.security.browser_transport import session_error
    from app.services.sessions import SessionRefusal, validate_access_session

    try:
        return await validate_access_session(
            session,
            payload=payload,
            realm=realm,  # type: ignore[arg-type]
            now=datetime.now(UTC),
        )
    except SessionRefusal as refusal:
        raise session_refused(
            refusal.failure.code, "session expired, please sign in again"
        ) from None
    except (DBAPIError, PoolTimeoutError, OSError, TimeoutError):
        # A store outage is retryable, never a session end (nor an opaque 500).
        raise session_error(503, "session_unavailable", 5) from None


async def recheck_current_session(session: AsyncSession, current: CurrentUser) -> None:
    """Under the caller's account lock: its own enforced session must still be live."""
    from app.models.auth_session import AuthSession

    if current.session_id is None:
        return
    chain = await session.get(AuthSession, current.session_id, populate_existing=True)
    if (
        chain is None
        or chain.revoked_at is not None
        or chain.user_id != current.user_id
        or chain.token_version != current.token_version
        or chain.device_epoch != current.device_epoch
    ):
        raise session_refused("revoked", "session expired, please sign in again")


async def resolve_member_selector(
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> FamilyMember | None:
    """Resolve an explicit person selector before unrelated query-field validation."""
    return await get_member(session, family_id, member_id, allow_missing=True)


async def note_foreign_refusal(
    session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID
) -> None:
    """Report a refused outsider to `exfil.foreign_family_probe`, wherever the refusal sits.

    Safe on a refusal that also meets members: a role, feature or hidden-flag refusal stays
    quiet. Off, it runs no query, so every refusal keeps its own. Call it once per refusal.
    A failed re-check is counted as a sensor fault and never replaces the caller's refusal.
    """
    if not get_settings().secops_enabled:
        return
    # The refusal may run with writes staged, and flushing one here could change its answer.
    try:
        with session.no_autoflush:
            if await user_is_member(session, user_id, family_id):
                return
            is_demo = await session.scalar(select(User.is_demo).where(User.id == user_id))
    except (SQLAlchemyError, OSError):
        note_fault()
        return
    if is_demo is False:
        emit(SignalKind.ACCESS_FOREIGN_FAMILY, user_id=user_id, target_ref=str(family_id))


async def require_family_access(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    """Ensure the caller is a member of the target family."""
    if not await user_is_member(session, current.user.id, family_id):
        await note_foreign_refusal(session, current.user_id, family_id)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not a member of this family")
    await grant_session_rls_family(session, family_id)
    return current


async def require_family_member(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    """Ensure the caller can write to the target family (member role or higher).

    A ``viewer`` is read-only: they pass ``require_family_access`` (GETs) but not
    this. Use this on every endpoint that creates/edits/deletes content."""
    if not await user_is_member(session, current.user.id, family_id):
        await note_foreign_refusal(session, current.user_id, family_id)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not a member of this family")
    if not await user_can_write(session, current.user.id, family_id):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "read-only access — needs member role or higher"
        )
    await grant_session_rls_family(session, family_id)
    return current


async def require_inbox_reader(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    """``require_family_member`` for the Inbox READ routes, plus the demo viewer.

    The public demo account is a ``viewer`` (layer 1) yet owns the seeded demo Inbox,
    so it may READ it. Every Inbox write keeps ``require_family_member``,
    and ``get_current_user`` still refuses every demo write, so nothing here lets it change
    anything. Items stay owner-scoped (``owned_item``), so a demo visitor sees only the
    demo login's own mail."""
    if not await user_is_member(session, current.user.id, family_id):
        await note_foreign_refusal(session, current.user_id, family_id)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not a member of this family")
    if not current.user.is_demo and not await user_can_write(session, current.user.id, family_id):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "read-only access — needs member role or higher"
        )
    await grant_session_rls_family(session, family_id)
    return current


async def require_family_admin(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    """Ensure the caller administers the target family (owner or admin role)."""
    if not await user_is_admin(session, current.user.id, family_id):
        await note_foreign_refusal(session, current.user_id, family_id)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "requires owner/admin role")
    await grant_session_rls_family(session, family_id)
    return current


async def refresh_current_user(session: AsyncSession, current: CurrentUser) -> CurrentUser:
    """Re-read the caller explicitly after locking/retry and enforce the original session."""
    user = await session.get(User, current.user_id, populate_existing=True)
    if user is None or not user.is_active or user.token_version != current.token_version:
        raise session_refused("revoked", "session expired, please sign in again")
    if current.device_id is not None:
        if _enforce():
            await get_active_device(session, current.user_id, current.device_id)
        else:
            await get_signed_device(
                session, current.user_id, current.device_id, current.device_epoch
            )
    await recheck_current_session(session, current)
    current.user = user
    return current


async def require_locked_family_access(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    """Serialize access decisions with family cuts before loading the membership."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    return await require_family_access(family_id, current, session)


async def require_locked_login_family_access(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    """Departure reads all the login's families; lock their complete set in order."""
    from app.services.inbound_mail.retention import lock_user_inbound_families

    try:
        await lock_user_inbound_families(
            session, current.user_id, additional_family_ids=(family_id,)
        )
    except LookupError:
        raise session_refused("revoked", "session expired, please sign in again") from None
    return await require_locked_family_access(family_id, current, session)


async def require_locked_family_member(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_locked_family_access),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    return await require_family_member(family_id, current, session)


async def require_locked_family_admin(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_locked_family_access),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    return await require_family_admin(family_id, current, session)


async def require_site_admin(current: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    """Ensure the caller is a site-level operator (legacy patient ``is_superuser``).

    DEPRECATED for the admin console — that now authenticates against the separate
    ``admin_users`` realm via ``require_admin``. Kept only for any remaining
    patient-token operator paths; new admin endpoints MUST use ``require_admin``.
    """
    if not current.user.is_superuser:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "site admin only")
    return current


# --- Admin console realm (admin_users, separate from patient logins) -------------


@dataclass
class CurrentAdmin:
    admin: AdminUser
    principal: Principal
    # The validated UV-assured operator session (browser-only, install-bound). Optional only
    # for in-process callers that construct a CurrentAdmin directly (tests, services).
    session_id: uuid.UUID | None = None


async def get_current_admin(
    authorization: str = Header(default=""),
    session: AsyncSession = Depends(get_session),
) -> CurrentAdmin:
    """Authenticate an admin-console request against the ``admin_users`` realm.

    Requires an admin-realm access token (``realm == "admin"``); a patient token is
    rejected by ``decode_token`` before we ever touch the table. Every operator request,
    in any session mode, rereads its session chain, browser context and UV assurance:
    a stateless admin JWT, a revoked chain or a chain without assurance is a 401.
    """
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    try:
        payload = decode_token(token, expected_type="access", expected_realm="admin")
    except jwt.PyJWTError as exc:
        _note_token_refusal(exc)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from exc

    chain = await _validated_session(session, payload, "admin")
    admin = await session.get(AdminUser, uuid.UUID(payload["sub"]))
    if admin is None or not admin.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "inactive or unknown admin")
    if int(payload.get("tv", 0)) != admin.token_version:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "session expired, please sign in again")
    return CurrentAdmin(
        admin=admin,
        principal=Principal.user(f"admin:{admin.id}"),
        session_id=chain.id,
    )


async def require_admin(current: CurrentAdmin = Depends(get_current_admin)) -> CurrentAdmin:
    """Any active admin (support role or higher). Use on read endpoints."""
    return current


def require_admin_role(minimum: AdminRole):
    """Dependency factory: require at least ``minimum`` admin role.

    e.g. ``Depends(require_admin_role(AdminRole.admin))`` for mutating endpoints,
    ``AdminRole.super_admin`` for managing other admins."""

    async def _dep(current: CurrentAdmin = Depends(get_current_admin)) -> CurrentAdmin:
        if ADMIN_ROLE_RANK[current.admin.role] < ADMIN_ROLE_RANK[minimum]:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, f"requires {minimum.value} role or higher"
            )
        return current

    return _dep


# --- Public developer API: personal access tokens ----------------------------------


@dataclass
class ApiCaller:
    """The resolved identity of a /api/v1 request: the owning user, the ONE family
    the token is bound to, and the token's effective (role-ceilinged) scopes."""

    user: User
    family_id: uuid.UUID
    scopes: frozenset[str]
    principal: Principal
    token_id: uuid.UUID

    def as_current_user(self) -> CurrentUser:
        """Adapt to the internal ``CurrentUser`` shape so /api/v1 handlers can call
        the exact same ``app.api.*`` endpoint functions the session-authenticated
        routers use — one business-logic definition, not a parallel implementation."""
        return CurrentUser(user=self.user, principal=self.principal, scopes=self.scopes)

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


async def _resolve_api_identity(
    authorization: str, session: AsyncSession
) -> tuple[PersonalAccessToken, User, frozenset[str]]:
    from app.models.family_key import FamilyKey
    from app.security.capability_wrap import unwrap_dk_for_pat
    from app.security.grant_context import (
        install_request_vault_bundle,
        mark_request_blind_ingest_only,
    )
    from app.security.vault_grant import VaultKeyBundle
    from app.services.api_key import TOKEN_PREFIX, resolve_token
    from app.services.api_scopes import downscope_to_read
    from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token or not token.startswith(TOKEN_PREFIX):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or invalid API token")
    row = await resolve_token(session, token)
    if row is None:
        emit(SignalKind.PAT_INVALID, token_ref=token[:16])
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid, expired, or revoked API token")
    user = await session.get(User, row.user_id, populate_existing=True)
    if user is None or not user.is_active or user.is_demo:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid, expired, or revoked API token")
    await require_target_policy(
        session, PolicyActor(user.id), row.family_id, "public_api", PolicyAction("use", "token")
    )

    # Role ceiling re-checked on every call: a role
    # downgrade after minting must downscope the token immediately, not just at mint.
    scopes = frozenset(row.scopes or [])
    is_write_only = bool(row.write_only)
    if is_write_only:
        if row.read_only or not await user_can_write(session, user.id, row.family_id):
            scopes = frozenset()
        else:
            scopes = frozenset(s for s in scopes if s.endswith(":write"))
        mark_request_blind_ingest_only()
    elif row.read_only or not await user_can_write(session, user.id, row.family_id):
        scopes = frozenset(downscope_to_read(set(scopes)))

    if row.wrapped_dk_standard is not None and not is_write_only:
        try:
            dk_std, pv_seed = unwrap_dk_for_pat(
                token, family_id=row.family_id, wrapped=row.wrapped_dk_standard
            )
        except Exception as exc:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, "invalid, expired, or revoked API token"
            ) from exc
        key_epoch = await session.scalar(
            select(FamilyKey.key_epoch).where(FamilyKey.family_id == row.family_id)
        )
        install_request_vault_bundle(
            VaultKeyBundle(
                family_id=row.family_id,
                key_epoch=key_epoch or 1,
                dk_standard=dk_std,
                dk_private=None,
                priv_vault_seed=pv_seed,
                priv_vault_private_seed=None,
            )
        )
    return row, user, scopes


async def refresh_api_caller(
    session: AsyncSession, caller: ApiCaller, authorization: str, *, scope: str
) -> ApiCaller:
    """Recheck the original bearer after write locks, without metering a second request."""
    row, user, scopes = await _resolve_api_identity(authorization, session)
    if (
        row.id != caller.token_id
        or row.family_id != caller.family_id
        or row.user_id != caller.user.id
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "API token changed, please try again")
    from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy

    await require_target_policy(
        session,
        PolicyActor(user.id),
        row.family_id,
        "public_api",
        PolicyAction("write" if scope.endswith(":write") else "read", "token"),
    )
    if scope not in scopes:
        emit(SignalKind.PAT_DENIED, token_ref=str(row.id), user_id=user.id)
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"this token lacks the '{scope}' scope")
    return ApiCaller(user, row.family_id, scopes, Principal.user(str(user.id)), row.id)


async def resolve_api_caller(
    request: Request,
    authorization: str = Header(default=""),
    session: AsyncSession = Depends(get_session),
) -> ApiCaller:
    """Authenticate a /api/v1 request against a personal access token. Deliberately
    PAT-only (no session JWT accepted here) — one auditable credential type for the
    public surface."""
    from app.api.v1.state import get_v1_redis
    from app.services.api_key import enforce_rate_limit, maybe_bump_last_used

    row, user, scopes = await _resolve_api_identity(authorization, session)

    if request.method == "POST" and request.url.path in (
        "/api/v1/measurements",
        "/api/v1/measurements/batch",
    ):
        from app.services.profile_sync import lock_profile_families

        # Freeze before the token's last-used mutation or either idempotency layer.
        # Re-resolve after any read-only lock restart; token revocation still wins.
        actor_id, family_id = user.id, row.family_id
        await lock_profile_families(session, source_family_ids={family_id}, acting_user_id=actor_id)
        row, user, scopes = await _resolve_api_identity(authorization, session)
    else:
        from app.services.inbound_mail.retention import lock_user_inbound_families

        await lock_user_inbound_families(session, user.id, additional_family_ids={row.family_id})
        row, user, scopes = await _resolve_api_identity(authorization, session)

    from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy

    # Refuse a role downgrade before even last-used/rate mutations. Actual missing
    # scopes are still PAT-only 403s in require_scope.
    await require_target_policy(
        session,
        PolicyActor(user.id),
        row.family_id,
        "public_api",
        PolicyAction("read" if request.method in ("GET", "HEAD", "OPTIONS") else "write", "token"),
    )

    # NOT request.app.state: a Mount overwrites scope["app"] to the sub-app, whose
    # state never gets populated by the main app's lifespan (see app.api.v1.state).
    redis = get_v1_redis()
    rl_status = await enforce_rate_limit(redis, row.id, user_id=row.user_id)
    emit(SignalKind.PAT_USED, request=request, user_id=user.id, token_ref=str(row.id))
    request.state.api_rate_limit = rl_status
    request.state.api_key_id = row.id
    await maybe_bump_last_used(redis, session, row)
    activate_key_unwrap_aggregation(session)
    await grant_session_rls_family(session, row.family_id)

    return ApiCaller(
        user=user,
        family_id=row.family_id,
        scopes=scopes,
        principal=Principal.user(str(user.id)),
        token_id=row.id,
    )


def require_scope(scope: str):
    """Dependency factory: 403 a data-plane endpoint when the caller's token lacks
    ``scope``. Shaped like ``require_flag`` — one definition, checked per-endpoint."""

    async def _dep(
        caller: ApiCaller = Depends(resolve_api_caller),
        session: AsyncSession = Depends(get_session),
    ) -> ApiCaller:
        from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy

        await require_target_policy(
            session,
            PolicyActor(caller.user.id),
            caller.family_id,
            "public_api",
            PolicyAction("write" if scope.endswith(":write") else "read", "token"),
        )
        feature = {
            "measurements": "measurements",
            "documents": "documents",
            "labs": "labs",
        }.get(scope.split(":", 1)[0])
        if feature is not None:
            await require_target_policy(
                session,
                PolicyActor(caller.user.id),
                caller.family_id,
                feature,
                PolicyAction("write" if scope.endswith(":write") else "read"),
            )
        if not caller.has_scope(scope):
            emit(SignalKind.PAT_DENIED, token_ref=str(caller.token_id), user_id=caller.user.id)
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"this token lacks the '{scope}' scope")
        return caller

    return _dep


def require_flag(key: str, *, action: PolicyAction = PolicyAction("read")):
    """Bind feature availability to the path family; services recheck each effect."""

    async def _dep(
        request: Request,
        current: CurrentUser = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ) -> CurrentUser:
        family_id = request.path_params.get("family_id")
        if family_id is not None:
            try:
                family_id = TypeAdapter(uuid.UUID).validate_python(family_id)
            except ValidationError as exc:
                raise RequestValidationError(
                    [
                        {**error, "loc": ("path", "family_id", *error["loc"])}
                        for error in exc.errors(include_url=False)
                    ]
                ) from exc
        selected_action = (
            PolicyAction("erase", action.dataset)
            if family_id is not None and request.method == "DELETE" and action.kind == "read"
            else action
        )
        try:
            await require_target_policy(
                session,
                PolicyActor(current.user.id),
                family_id,
                key,
                selected_action,
            )
        except HTTPException:
            # This dependency runs ahead of the family gates, so a refusal here hides them.
            if family_id is not None:
                await note_foreign_refusal(session, current.user_id, family_id)
            raise
        return current

    return _dep
