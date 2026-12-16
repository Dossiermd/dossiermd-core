"""Read/write the instance_settings KV store, plus the typed accessor for the assistant's
chat config. Reads are resilient (missing table/row → defaults) so the app and tests run
before the row is ever written.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.instance_setting import InstanceSetting

AI_CHAT_KEY = "ai_chat"
DEMO_KEY = "demo"
# Non-secret billing knobs (price ids, trial days, tier limits) — the billing SECRETS
# stay in env per this module's docstring rule. See the entitlement provider.
BILLING_KEY = "billing"


async def get_setting(session: AsyncSession, key: str) -> dict[str, Any] | None:
    try:
        row = await session.get(InstanceSetting, key)
        return dict(row.value) if row else None
    except Exception:  # noqa: BLE001 — table may not exist yet (fresh DB / SQLite tests)
        return None


async def set_setting(
    session: AsyncSession, key: str, value: dict[str, Any], updated_by: str | None = None
) -> None:
    row = await session.get(InstanceSetting, key)
    if row is None:
        session.add(InstanceSetting(key=key, value=value, updated_by=updated_by))
    else:
        row.value = value
        row.updated_by = updated_by


async def get_ai_chat_config(session: AsyncSession) -> dict[str, str | None]:
    """Effective assistant chat config: admin-set overrides, else the ai/ service's own env
    defaults (provider unset → the service decides; the API just forwards what's configured)."""
    stored = await get_setting(session, AI_CHAT_KEY) or {}
    return {
        "provider": stored.get("provider"),  # None = let the ai service use its env default
        "base_url": stored.get("base_url"),
        "model": stored.get("model"),
    }


async def get_demo_state(session: AsyncSession) -> dict[str, Any]:
    """Demo-mode runtime state. The seed/tick jobs store
    ``{"user_id", "family_ids", "seed_version", "last_tick", "seeded_at"}`` under
    ``DEMO_KEY``; a ``user_id`` present means the instance is seeded. Resilient like
    the other accessors: ``{}`` when unset (or before the table exists)."""
    return await get_setting(session, DEMO_KEY) or {}


def default_ai_chat_config() -> dict[str, str | None]:
    """Fallback shown in the admin UI before anything is saved (mirrors the ai/ env defaults)."""
    _ = get_settings()
    return {"provider": "extractive", "base_url": "", "model": ""}
