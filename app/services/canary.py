"""Canary units: tripwires for bulk key theft.

A canary is a unit nobody uses. It has a real wrapped DEK, so a script that dumps
``family_keys`` and asks the key service to unwrap each row unwraps it too. The key service
alerts on that (``DM_KMS_CANARY_FAMILIES``), and an attacker inside the api cannot suppress
it, because the alert is logged by a different process.

A canary holds no data, members or logins. Worker sweeps pre-filter on Tier-0 rows (records,
documents, readings, reminders), or, like the condition catalog repair, list every unit and open
a key only for one with something to do. So nothing legitimate unwraps a canary, except
``rewrap-master``, which unwraps every unit by design.
"""

from __future__ import annotations

import secrets
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.family import Family
from app.models.policy import SharingPolicy
from app.security.boundary import prepared_recovery_wrap, provision_family_key
from app.security.locks import acquire_family_crypto_lock
from app.services.measurement import mark_rollups_current

# Ordinary unit names. A canary called "canary" would tell an attacker which row to skip.
_SURNAMES = (
    "Abbott", "Barker", "Carlisle", "Dalton", "Ellison", "Fairbanks", "Garrett", "Hale",
    "Iverson", "Jarvis", "Keller", "Lambert", "Mercer", "Norwood", "Oakley", "Pearce",
    "Quinlan", "Rowe", "Sutton", "Thorne", "Underwood", "Vance", "Whitaker", "Yardley",
)  # fmt: skip


async def create_canary_unit(session: AsyncSession, *, name: str | None = None) -> Family:
    """Add a canary unit to the session and return it. The caller commits.

    Shaped like a new unit from ``create_unit`` minus the owner, so its rows look ordinary.
    It writes no audit row: a ``canary`` entry in the audit log would point straight at it.
    The recovery phrase is discarded, because nobody will ever need this unit's data.
    """
    family_id = uuid.uuid4()
    async with prepared_recovery_wrap(session, family_id, None) as prepared:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        settings = get_settings()
        family = Family(
            id=family_id,
            name=name or f"{secrets.choice(_SURNAMES)} family",
            is_personal=False,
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
        session.add(SharingPolicy(family_id=family.id))
        await mark_rollups_current(session, family.id)
        await provision_family_key(session, family.id, prepared=prepared)
    return family
