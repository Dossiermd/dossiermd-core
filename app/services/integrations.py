"""One server-pull dispatcher shared by the API and worker."""

from __future__ import annotations

import copy
import datetime
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.integration import Integration
from app.security.principal import Principal
from app.services import libreview, oauth_health

Reauthorize = Callable[[], Awaitable[None]]
GrantIdentity = tuple[uuid.UUID, uuid.UUID, str, datetime.datetime, str | None, uuid.UUID | None]


@dataclass(frozen=True)
class SyncGrant:
    id: uuid.UUID
    family_id: uuid.UUID
    member_id: uuid.UUID
    provider: str
    connected_at: datetime.datetime
    region: str | None
    connected_by_user_id: uuid.UUID | None
    bundle: dict[str, Any]


def _grant_identity(integration: Integration) -> GrantIdentity:
    connected = integration.connected_at
    if connected is not None and connected.tzinfo is None:
        connected = connected.replace(tzinfo=datetime.UTC)
    return (
        integration.family_id,
        integration.member_id,
        integration.provider,
        connected,
        integration.region,
        integration.connected_by_user_id,
    )


async def read_sync_grant(
    session: AsyncSession,
    integration: Integration,
    principal: Principal,
    reauthorize: Reauthorize | None = None,
) -> SyncGrant | None:
    """Copy one coherent grant and commit its audit before calling a vendor."""
    integration_id, family_id = integration.id, integration.family_id
    from app.services.integration_authority import lock_integration_actor

    if await lock_integration_actor(session, integration) is None:
        await session.commit()
        return None
    if reauthorize is not None:
        await reauthorize()
    with session.no_autoflush:
        row = await session.scalar(
            select(Integration)
            .where(Integration.id == integration_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    if row is None or row.family_id != family_id or row.status in {"disabled", "discontinued"}:
        await session.commit()
        return None
    bundle = await oauth_health._load_bundle(session, row, principal)
    # Restore writes an empty encrypted bundle. Status alone cannot make it a grant.
    if not bundle:
        await session.commit()
        return None
    identity = _grant_identity(row)
    captured = SyncGrant(row.id, *identity, copy.deepcopy(bundle))
    await session.commit()
    return captured


async def lock_sync_grant(
    session: AsyncSession,
    captured: SyncGrant,
    principal: Principal,
    reauthorize: Reauthorize | None = None,
) -> Integration | None:
    """Lock every write destination before the grant, then compare decrypted generation."""
    from app.services.integration_authority import lock_integration_actor
    from app.services.profile_sync import lock_profile_families

    await lock_profile_families(
        session,
        source_family_ids={captured.family_id},
        acting_user_id=captured.connected_by_user_id,
    )
    if reauthorize is not None:
        await reauthorize()
    with session.no_autoflush:
        row = await session.scalar(
            select(Integration)
            .where(Integration.id == captured.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    if row is None or row.status in {"disabled", "discontinued"}:
        return None
    if _grant_identity(row) != (
        captured.family_id,
        captured.member_id,
        captured.provider,
        captured.connected_at,
        captured.region,
        captured.connected_by_user_id,
    ):
        return None
    if await lock_integration_actor(session, row) is None:
        return None
    # DEK rotation changes ciphertext but preserves this semantic grant identity.
    if await oauth_health._load_bundle(session, row, principal) != captured.bundle:
        return None
    return row


async def recheck_sync_grant(
    session: AsyncSession, captured: SyncGrant, reauthorize: Reauthorize | None = None
) -> bool:
    """Fresh metadata before vendor I/O; release this read transaction without a grant lock."""
    from app.services.integration_authority import current_integration_actor, lock_integration_actor

    row = await session.scalar(
        select(Integration)
        .where(Integration.id == captured.id)
        .execution_options(populate_existing=True)
    )
    identity = (
        captured.family_id,
        captured.member_id,
        captured.provider,
        captured.connected_at,
        captured.region,
        captured.connected_by_user_id,
    )
    if (
        row is None
        or _grant_identity(row) != identity
        or row.status in {"disabled", "discontinued"}
    ):
        await session.commit()
        return False
    allowed = await current_integration_actor(session, row) is not None
    if allowed and reauthorize is not None:
        await reauthorize()
    # Finish only a clean metadata read; never carry crypto or row locks into HTTP.
    await session.commit()
    if not allowed:
        await lock_integration_actor(session, row)
        await session.commit()
    return allowed


async def sync_integration(
    session: AsyncSession,
    integration: Integration,
    principal: Principal,
    *,
    reauthorize: Reauthorize | None = None,
) -> int:
    from app.services.integration_registry import is_switched_off

    if is_switched_off(integration.provider) or integration.status in {"disabled", "discontinued"}:
        return 0
    from app.services.integration_authority import current_integration_actor, lock_integration_actor

    if await current_integration_actor(session, integration) is None:
        await lock_integration_actor(session, integration)
        return 0
    if integration.provider == "libreview":
        return await libreview.sync_integration(
            session, integration, principal, reauthorize=reauthorize
        )
    if integration.provider in oauth_health.PROVIDERS:
        return await oauth_health.sync_oauth_integration(
            session, integration, principal, reauthorize=reauthorize
        )
    return 0


def provider_enabled(provider: str) -> bool:
    if provider == "libreview":
        return get_settings().libreview_enabled
    return oauth_health.is_enabled(provider)
