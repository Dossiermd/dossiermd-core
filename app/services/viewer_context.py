"""The feature-toggle snapshot carried in a portable archive (offline viewer plumbing).

The portable archive's offline ``index.html`` viewer must respect the feature toggles
and rendering preferences effective for the requesting user **at export time**, not
whatever the operator/plan/user settings happen to be whenever someone later opens the
archive. :func:`effective_viewer_context` builds that snapshot once, at export/enqueue
time (see ``ExportJob.viewer_context`` — captured at enqueue, since the worker itself
runs user-less).

**The show-rule the viewer applies** (the whole point of this module): a section keyed
``key`` is shown iff ``(context.flags[key] ?? true) AND key not in context.hidden_features``
— the same "absent flag ⇒ enabled" convention as ``resolve_target_flags``, composed with the
user's personal nav declutter. A ``null`` context (no ``viewer_context`` on the archive —
a legacy export, a CLI/operator archive, or a move-out transport consumed by a different
user) means **no signed-in requester — show everything**. Either way, **data is never
dropped from the archive** on account of this: every domain still exports in full; the
context only gates which sections the *viewer* chooses to RENDER.

All fields here are Tier-0 (flags, role, seat counts, unit/format prefs) — nothing in
this snapshot is medical data.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import Membership
from app.models.user import User
from app.services.feature_flags import resolve_target_flags
from app.services.quota import get_family, get_usage

VIEWER_CONTEXT_VERSION = 2


async def effective_viewer_context(
    session: AsyncSession, user: User, family_id: uuid.UUID
) -> dict[str, Any]:
    """The requesting user's effective feature toggles + rendering prefs, right now.

    Composes the same evaluator every live surface uses (``resolve_target_flags``) with the
    user's own personal nav declutter (``hidden_features``) and account prefs, plus the
    unit's seat usage and Tier-0 settings — so the offline viewer can reproduce "what
    would this user have seen" without re-deriving any of that logic itself.
    """
    membership = (
        await session.execute(
            select(Membership).where(
                Membership.user_id == user.id, Membership.family_id == family_id
            )
        )
    ).scalar_one_or_none()
    family = await get_family(session, family_id)
    flags = await resolve_target_flags(session, user_id=user.id, family_id=family_id)
    usage = await get_usage(session, family)
    return {
        "version": VIEWER_CONTEXT_VERSION,
        "captured_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
        "user": {
            "display_name": user.display_name,
            "role": membership.role.value if membership else None,
            "unit_system": user.unit_system,
            "timezone": user.timezone,
            "temperature_unit": user.temperature_unit,
            "country": user.country,
            "date_style": user.date_style,
            "time_style": user.time_style,
        },
        "flags": flags,
        "hidden_features": list(user.hidden_features or []),
        "favorite_hubs": [str(h) for h in (user.favorite_hubs or [])],
        "usage": {
            "members_used": usage.members_used,
            "member_seats": usage.member_seats,
            "users_used": usage.users_used,
            "user_seats": usage.user_seats,
        },
        "family_settings": {
            "nutrition_units": family.nutrition_units,
            "preferred_taxonomy": family.preferred_taxonomy,
            "hide_past_reminders": family.hide_past_reminders,
        },
    }
