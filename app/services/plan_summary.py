"""The plan card of a family's usage summary: which features this family has, and why not.

Provider-free: the feature lists come from the feature flags and the entitlement hook
(``app/extensions.py``). The plan itself is whatever the entitlement provider reports; with
none, the deployment is presented as self-hosted or early access.
"""

from __future__ import annotations

from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.extensions import PlanUsage, entitlements
from app.models.family import Family
from app.models.feature_flag import FeatureFlag
from app.models.user import User
from app.schemas import PlanFeatureOut, UsagePlanSummaryOut

# Feature highlights only; integrations and setup-dependent services have their own
# availability surfaces. This map supplies labels, never authorization or entitlements.
_USAGE_FEATURE_LABELS = {
    "measurements": "Measurements",
    "documents": "Documents",
    "medications": "Medications",
    "supplements": "Supplements",
    "labs": "Lab results",
    "sleep": "Sleep",
    "exercise": "Exercise",
    "nutrition": "Food diary",
    "journal": "Journal",
    "cycle": "Cycle",
    "pregnancy": "Pregnancy",
    "immunizations": "Immunisations",
    "growth": "Child growth",
    "episodes": "Episodes",
    "condition_hubs": "Condition hubs",
    "care_team": "Care team",
    "caregiver": "Caregiver overview",
    "family_history": "Family history",
    "connections": "Family connections",
    "reports": "Reports",
    "assessments": "Assessments",
    "treatments": "Treatment cycles",
    "genetics": "Genetics",
    "imaging_viewer": "Medical imaging viewer",
}


async def usage_plan_summary(
    session: AsyncSession, *, family: Family, user: User, plan: PlanUsage | None
) -> UsagePlanSummaryOut:
    """Provider-free presentation of existing policy for this path family and caller.
    ``plan`` is the entitlement provider's answer for this family (None: no plan applies)."""
    from app.services.feature_flags import (
        evaluate_flag,
        resolve_target_flags,
        target_plan_disabled_features,
    )

    family_ids = [family.id]
    effective = await resolve_target_flags(session, user_id=user.id, family_id=family.id)
    flags = {flag.key: flag for flag in await session.scalars(select(FeatureFlag))}
    plan_off = (
        frozenset() if user.is_demo else await target_plan_disabled_features(session, family.id)
    )
    included: list[PlanFeatureOut] = []
    excluded: list[PlanFeatureOut] = []
    for key, label in _USAGE_FEATURE_LABELS.items():
        # All display keys are registered and use the same current-family policy.
        if effective.get(key, False):
            included.append(PlanFeatureOut(key=key, label=label))
            continue
        flag = flags.get(key)
        deployment_off = flag is not None and not evaluate_flag(
            flag, user_id=user.id, family_ids=family_ids, country=user.country
        )
        reason = (
            "Not included in this plan"
            if key in plan_off and not deployment_off
            else "Not available on this deployment"
        )
        excluded.append(PlanFeatureOut(key=key, label=f"{label} — {reason}"))

    mode: Literal["early_access", "self_hosted", "billing"]
    upgrade_available = manage_available = False
    if plan is not None:
        mode, display_name = "billing", plan.display_name
        upgrade_available, manage_available = plan.upgrade_available, plan.manage_available
    elif get_settings().deployment_kind == "hosted":
        mode, display_name = "early_access", entitlements().early_access_label
    else:
        mode, display_name = "self_hosted", "Self-hosted"
    return UsagePlanSummaryOut(
        mode=mode,
        display_name=display_name,
        included_features=included,
        excluded_features=excluded,
        upgrade_available=upgrade_available,
        manage_available=manage_available,
    )
