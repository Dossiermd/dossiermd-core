"""Integrations: server-pulled external data sources (today: LibreView CGM).

Configuring an integration stores the third-party credentials encrypted under the
family DEK; a manual "sync now" and the worker cron then pull readings in. Admin-only
(it sets up automated pulls for the unit). Credentials are never returned.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Coroutine
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_redis,
    note_foreign_refusal,
    refresh_current_user,
    require_family_access,
)
from app.models.family import FamilyMember
from app.models.integration import Integration
from app.realtime import publish_change
from app.schemas import (
    IntegrationOut,
    LibreViewConnect,
    OAuthAuthorizeOut,
    OAuthComplete,
    ValidationErrorResponse,
)
from app.security.kms import KMSBusy
from app.security.locks import acquire_family_crypto_lock
from app.services import oauth_health
from app.services.feature_flags import PolicyAction, PolicyActor, require_target_policy
from app.services.integration_registry import (
    get_integration,
    integration_enabled_for,
    is_switched_off,
)
from app.services.integrations import sync_integration
from app.services.libreview import encrypt_credentials
from app.services.members import get_member

logger = logging.getLogger("dossiermd.integrations")

router = APIRouter(prefix="/families/{family_id}", tags=["integrations"])


async def _reauthorize(
    session: AsyncSession, current: CurrentUser, family_id: uuid.UUID, member_id: uuid.UUID
) -> None:
    await refresh_current_user(session, current)
    await _require_current_connector_admin(session, family_id, current)
    await get_member(session, family_id, member_id)


async def _names(session: AsyncSession, family_id: uuid.UUID) -> dict[uuid.UUID, str]:
    rows = (
        await session.execute(
            select(FamilyMember.id, FamilyMember.display_name).where(
                FamilyMember.family_id == family_id
            )
        )
    ).all()
    return {mid: name for mid, name in rows}


async def _initial_sync(
    session: AsyncSession, integration: Integration, sync: Coroutine[Any, Any, int]
) -> int:
    """The optional first pull after a COMMITTED connect. A key-service refusal must
    not turn the durable connect into a failed answer the person repeats (a second LibreView
    connect would add a second row): roll back the pull's phase and answer the connected row;
    the scheduled sweep pulls it once the key service has room (``last_attempt_at`` unset)."""
    try:
        return await sync
    except KMSBusy:
        await session.rollback()
        await session.refresh(integration)
        return 0


def _out(integration: Integration, name: str | None) -> IntegrationOut:
    defn = get_integration(integration.provider)
    status_label, last_error = integration.status, integration.last_error
    if is_switched_off(integration.provider):
        # Enforced on every read, not only by a migration: a restored older row is stopped too.
        status_label = oauth_health.STATUS_DISCONTINUED
        last_error = oauth_health.SWITCHED_OFF_MESSAGES.get(integration.provider, last_error)
    return IntegrationOut(
        id=integration.id,
        provider=integration.provider,
        beta=defn.beta if defn is not None and not is_switched_off(defn.key) else False,
        member_id=integration.member_id,
        member_name=name,
        status=status_label,
        region=integration.region,
        last_synced_at=integration.last_synced_at,
        last_error=last_error,
        reading_count=integration.reading_count,
        unavailable=[n for n in (integration.unavailable or "").split(",") if n],
    )


@router.get("/integrations", response_model=list[IntegrationOut])
async def list_integrations(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> list[IntegrationOut]:
    rows = list(
        (
            await session.execute(select(Integration).where(Integration.family_id == family_id))
        ).scalars()
    )
    names = await _names(session, family_id)
    return [_out(i, names.get(i.member_id)) for i in rows]


async def _require_current_connector_admin(
    session: AsyncSession, family_id: uuid.UUID, current: CurrentUser
) -> None:
    from app.models.family import Membership, Role
    from app.services.integration_authority import family_actor_allowed

    role = await session.scalar(
        select(Membership.role).where(
            Membership.family_id == family_id, Membership.user_id == current.user_id
        )
    )
    if role not in (Role.owner, Role.admin) or not await family_actor_allowed(
        session, user_id=current.user_id, family_id=family_id, write=True
    ):
        await note_foreign_refusal(session, current.user_id, family_id)
        raise HTTPException(404, "feature not available")


async def _require_connector_admin(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    await _require_current_connector_admin(session, family_id, current)
    return current


@router.post(
    "/integrations/libreview", response_model=IntegrationOut, status_code=status.HTTP_201_CREATED
)
async def connect_libreview(
    family_id: uuid.UUID,
    req: LibreViewConnect,
    current: CurrentUser = Depends(_require_connector_admin),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> IntegrationOut:
    if not get_settings().libreview_enabled:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "This connection isn't set up on this server.",
        )
    # Operator can also disable/target the integration for a user cohort (admin Integrations
    # page). Off ⇒ 404 (the feature-flag convention — a disabled integration looks absent).
    if not await integration_enabled_for(session, "libreview", current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
    await get_member(session, family_id, req.member_id, named=False)

    from app.services.profile_sync import lock_profile_families

    await lock_profile_families(
        session, source_family_ids={family_id}, acting_user_id=current.user_id
    )
    await _reauthorize(session, current, family_id, req.member_id)
    if not await integration_enabled_for(session, "libreview", current.user, family_id=family_id):
        raise HTTPException(404, "feature not available")
    integration = Integration(
        id=uuid.uuid4(),
        connected_by_user_id=current.user_id,
        family_id=family_id,
        member_id=req.member_id,
        provider="libreview",
        region=req.region,
        status="active",
        credentials_ciphertext=b"",
    )
    session.add(integration)
    await encrypt_credentials(
        session, integration, {"email": req.email, "password": req.password}, current.principal
    )
    # Validate + seed by doing an initial sync. A bad login marks status=error
    # (surfaced in the response) rather than raising, so the row is still saved.
    await session.commit()

    async def reauthorize() -> None:
        await _reauthorize(session, current, family_id, req.member_id)

    await _initial_sync(
        session,
        integration,
        sync_integration(session, integration, current.principal, reauthorize=reauthorize),
    )
    await session.commit()
    await publish_change(redis, family_id, "measurements")
    names = await _names(session, family_id)
    return _out(integration, names.get(integration.member_id))


def _require_oauth_provider(provider: str) -> None:
    if provider not in oauth_health.PROVIDERS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown provider '{provider}'")
    if is_switched_off(provider):
        # Before the credentials check: a retired connector always looks absent.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
    if not oauth_health.is_enabled(provider):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "This connection isn't set up on this server.",
        )


async def _refuse_retired_connect(
    session: AsyncSession, provider: str, current: CurrentUser, *, family_id: uuid.UUID
) -> None:
    """410 for a legacy Fitbit connect once its API is off.

    After the flag check, so a flagged-off integration still looks absent (404, the
    feature-flag convention). Missing server configuration also remains a 404;
    the retirement response is visible only while the provider policy allows it.
    """
    if provider != "fitbit" or not oauth_health.fitbit_connect_retired():
        return
    if not await integration_enabled_for(session, provider, current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
    raise HTTPException(status.HTTP_410_GONE, oauth_health.FITBIT_CONNECT_UNAVAILABLE)


@router.get("/integrations/oauth/{provider}/authorize", response_model=OAuthAuthorizeOut)
async def oauth_authorize(
    family_id: uuid.UUID,
    provider: str,
    member_id: uuid.UUID = Query(...),
    native: bool = Query(
        default=False,
        description="True for the Android in-app flow — the vendor redirects to the "
        "dossiermd:// custom scheme (which the operator must also register). Defaults to the "
        "web SPA callback.",
    ),
    current: CurrentUser = Depends(_require_connector_admin),
    session: AsyncSession = Depends(get_session),
) -> OAuthAuthorizeOut:
    """Start an OAuth connect: returns the vendor consent URL. The user is sent there,
    consents, and the vendor redirects back to the web app, which posts the code to
    /complete. State is signed so the callback is bound to this family + member."""
    await _refuse_retired_connect(session, provider, current, family_id=family_id)
    _require_oauth_provider(provider)
    if not await integration_enabled_for(session, provider, current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
    await get_member(session, family_id, member_id)
    state = oauth_health.sign_state(provider, family_id, member_id, native=native)
    return OAuthAuthorizeOut(
        provider=provider,
        authorize_url=oauth_health.build_authorize_url(provider, state=state, native=native),
    )


@router.post(
    "/integrations/oauth/{provider}/complete",
    response_model=IntegrationOut,
    status_code=status.HTTP_201_CREATED,
    response_description="Connected integration",
    responses={422: {"model": ValidationErrorResponse, "description": "Invalid OAuth completion"}},
)
async def oauth_complete(
    family_id: uuid.UUID,
    provider: str,
    req: OAuthComplete,
    current: CurrentUser = Depends(_require_connector_admin),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> IntegrationOut:
    """Finish an OAuth connect: exchange the authorization code for tokens, store them
    encrypted, and run an initial sync. The signed state must match this request. Answers 201
    both for a new connection and for a reconnect that replaces an existing one."""
    await _refuse_retired_connect(session, provider, current, family_id=family_id)
    _require_oauth_provider(provider)
    if not await integration_enabled_for(session, provider, current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
    try:
        state_member, native = oauth_health.verify_state(req.state, provider, family_id)
    except oauth_health.OAuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if state_member != str(req.member_id):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "authorization state mismatch")
    await get_member(session, family_id, req.member_id)

    await session.commit()
    if not await integration_enabled_for(session, provider, current.user, family_id=family_id):
        raise HTTPException(404, "feature not available")
    await _reauthorize(session, current, family_id, req.member_id)
    await session.commit()
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            # native rides the signed state so the token exchange's redirect_uri matches authorize.
            bundle = await oauth_health.exchange_code(client, provider, req.code, native=native)
    except oauth_health.OAuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    from app.services.profile_sync import lock_profile_families

    await lock_profile_families(
        session, source_family_ids={family_id}, acting_user_id=current.user_id
    )
    await _reauthorize(session, current, family_id, req.member_id)
    _require_oauth_provider(provider)
    if not await integration_enabled_for(session, provider, current.user, family_id=family_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
    # Match rotation: family crypto always precedes member/Integration rows
    # (already held through lock_profile_families; stated here so the order is explicit).
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await get_member(session, family_id, req.member_id)
    # Serialize first-time completion too: a missing Integration row cannot be locked.
    # FOR NO KEY UPDATE serializes completions but allows the implicit FOR KEY SHARE
    # member locks taken by a running sync's sleep/workout FK checks. Otherwise that
    # sync could hold the Integration lock while waiting for our member lock.
    await session.scalar(
        select(FamilyMember)
        .where(FamilyMember.family_id == family_id, FamilyMember.id == req.member_id)
        .with_for_update(key_share=True)
    )
    # One row per person and provider: reconnecting (to grant a scope the old consent
    # lacked) replaces that row's token bundle instead of adding a second card. The row is
    # locked first, so a sync already running for it blocks here or loses its conditional
    # writes (sync_oauth_integration) — it can never overwrite this grant. FOR UPDATE is a
    # no-op on SQLite.
    integration = await session.scalar(
        select(Integration)
        .where(
            Integration.family_id == family_id,
            Integration.member_id == req.member_id,
            Integration.provider == provider,
        )
        .order_by(Integration.created_at, Integration.id)
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if integration is None:
        integration = Integration(
            id=uuid.uuid4(),
            family_id=family_id,
            member_id=req.member_id,
            provider=provider,
            status="active",
            credentials_ciphertext=b"",
        )
        session.add(integration)
    else:
        integration.status = "active"
        integration.last_error = None
        integration.unavailable = None
        integration.coverage_withheld = None
        # Re-read the whole backfill window: a newly granted collection has no history yet,
        # and every persisted kind dedups (samples by timestamp, activities by identity).
        integration.last_synced_at = None
        # The coverage anchor moves with the grant; created_at stays the row's birth.
        integration.connected_at = oauth_health._now()
        # The new grant must confirm its own registration before it covers Polar workouts.
        integration.registration_confirmed_at = None
    integration.connected_by_user_id = current.user_id
    await oauth_health.store_bundle(session, integration, bundle, current.principal)
    # The grant is a durable connect even if its optional initial vendor pull fails.
    await session.commit()

    async def reauthorize() -> None:
        await _reauthorize(session, current, family_id, req.member_id)

    created = await _initial_sync(
        session,
        integration,
        oauth_health.sync_oauth_integration(
            session, integration, current.principal, reauthorize=reauthorize
        ),
    )
    await session.commit()
    for resource in oauth_health.sync_resources(integration, created):
        await publish_change(redis, family_id, resource)
    names = await _names(session, family_id)
    return _out(integration, names.get(integration.member_id))


@router.post("/integrations/{integration_id}/sync", response_model=IntegrationOut)
async def sync_now(
    family_id: uuid.UUID,
    integration_id: uuid.UUID,
    current: CurrentUser = Depends(_require_connector_admin),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> IntegrationOut:
    integration = await session.get(Integration, integration_id)
    if integration is None or integration.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "integration not found")
    if is_switched_off(integration.provider):
        # 409, never 403: a DossierMD 401/403 ends the mobile session.
        raise HTTPException(status.HTTP_409_CONFLICT, "This connection is no longer available.")
    from app.services.integration_authority import current_integration_actor, lock_integration_actor

    await require_target_policy(
        session,
        PolicyActor(integration.connected_by_user_id),
        family_id,
        f"integration_{integration.provider}",
        PolicyAction("execute", "integration"),
    )
    if await lock_integration_actor(session, integration, resume_policy_pause=True) is None:
        raise HTTPException(404, "feature not available")
    member_id = integration.member_id
    await _reauthorize(session, current, family_id, member_id)

    async def reauthorize() -> None:
        await _reauthorize(session, current, family_id, member_id)

    created = await sync_integration(
        session, integration, current.principal, reauthorize=reauthorize
    )
    if await current_integration_actor(session, integration) is None:
        await session.commit()
        raise HTTPException(404, "feature not available")
    await session.commit()
    for resource in oauth_health.sync_resources(integration, created):
        await publish_change(redis, family_id, resource)
    names = await _names(session, family_id)
    return _out(integration, names.get(integration.member_id))


@router.delete("/integrations/{integration_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_integration(
    family_id: uuid.UUID,
    integration_id: uuid.UUID,
    current: CurrentUser = Depends(_require_connector_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    from app.services.profile_sync import lock_profile_families

    await lock_profile_families(
        session, source_family_ids={family_id}, acting_user_id=current.user_id
    )
    await _require_current_connector_admin(session, family_id, current)
    integration = await session.get(Integration, integration_id)
    if integration is None or integration.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "integration not found")
    await session.delete(integration)  # readings already pulled stay
    await session.commit()
