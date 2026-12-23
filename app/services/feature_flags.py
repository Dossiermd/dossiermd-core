"""Feature-flag evaluation — the one place a flag's on/off is decided.

Both clients fetch the resolved ``{key: bool}`` map from ``GET /feature-flags`` and
hide a feature when its flag is off; backend endpoints can gate themselves with
``require_flag`` (app/deps style, defined here). One definition, every surface.

Targeting precedence (see app/models/feature_flag.py for the data shape):

1. A ``deny`` match (by user id / family id / country) → **off**, always.
2. Otherwise, if the ``allow`` side has any targets configured → on **iff** the
   subject matches one (allowlist mode).
3. Otherwise → the flag's ``default_enabled``.

Target-family consumers use registered defaults without seeding rows. Each decision names
exactly one current family.

On a hosted deployment the **billing plan** composes in as an independent gate
(``target_plan_disabled_features`` — the per-plan ``features_disabled`` lists in the billing
settings): a plan-disabled key is off regardless of the flag rules, in the resolved
client map AND in ``require_flag``, so a plan-gated feature is genuinely unreachable,
not just hidden. Demo accounts are exempt (the demo showcases the full product);
billing disabled ⇒ no plan gating anywhere.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions import extension_flags
from app.models.family import Membership
from app.models.feature_flag import FeatureFlag

# The curated set of gateable product features. Listed here so the registry of
# "what can be switched" lives in one place; the admin flags list ensures these
# exist (idempotent) and clients know the keys. Ad-hoc flags can also be created.
#
# Missing rows use these defaults in the target-family policy. Admin display seeding
# is idempotent and never required to make defaults effective.
KNOWN_FLAGS: list[tuple[str, str, bool]] = [
    ("record_explanations", "Help me understand this record", False),
    ("exercise", "Exercise / workout tracking (tab, logging, routines)", True),
    ("exercise_classes", "Exercise — classes sub-page (attended + booking)", True),
    ("nutrition", "Nutrition / food diary (tab, catalog, barcode)", True),
    ("supplements", "Supplements regimen + intake tracking", True),
    ("medications", "Medications regimen + dose tracking", True),
    ("sleep", "Sleep tracking & analytics", True),
    ("journal", "Daily journal (private diary + mood)", True),
    ("cycle", "Menstrual cycle tracking & predictions", True),
    ("intimacy_log", "Private intimacy log", True),
    ("pregnancy", "Pregnancy tracking (week-by-week, kicks, contractions)", True),
    ("immunizations", "Immunisation tracker (vaccine schedule + records)", True),
    ("travel", "Travel health (destination vaccine/medication advice)", False),
    ("growth", "Child growth charts (percentiles)", True),
    ("labs", "Lab / test results", True),
    ("episodes", "Episode / flare diary (attacks, flares, seizures, hypos)", True),
    ("screening", "Screening & prevention planner", False),
    ("condition_hubs", "Per-condition hub dashboards", True),
    # DIY hubs rollout gate: creating and customising hubs. Viewing
    # template hubs rides condition_hubs. Fail-closed — see resolve_target_flags and the
    # baseline migration's flag seed.
    ("hub_builder", "Hub builder — create and customise hubs (DIY dashboards)", False),
    ("trigger_finder", "Trigger / pattern-finder (case-crossover association analysis)", True),
    ("care_team", "Care team directory (doctors, clinics, pharmacies)", True),
    ("caregiver", "Caregiver overview — per-member health pulse + adherence-drop nudges", True),
    ("insurance", "Care admin — insurance policies & renewal reminders", False),
    ("newborn", "Newborn care log (feeds, pumping, nappies)", True),
    ("data_quality", "Data completeness & quality console", True),
    ("year_review", "Year-in-review health summary", False),
    ("genetics", "Structured genetics / variant records", False),
    ("treatments", "Treatment cycles (chemo / biologics / infusions)", False),
    ("break_glass", "Break-glass emergency access (delayed release to a connected family)", True),
    ("assessments", "Clinical assessment questionnaires (PHQ-9, GAD-7, fall risk, …)", True),
    ("measurements", "Measurements / vitals time-series", True),
    ("documents", "Documents & scan collections", True),
    # The two document power-features are separately gateable: extraction gates the
    # review-and-import endpoints + client affordances; the imaging viewer is client-render-only
    # (downloads always work — the flag never gates the file itself).
    ("lab_extraction", "Auto extraction of readings & lab results from documents", True),
    ("imaging_viewer", "In-app medical imaging (DICOM) viewer — series stack + advanced", True),
    # Email in — forward emails/documents to a personal address. Default OFF and seeded off by
    # the baseline migration; also inert until DM_INBOUND_ADDRESS_DOMAIN is set
    # (app/services/inbound_mail).
    ("email_in", "Email in — forward emails & documents into an Inbox", False),
    ("connections", "Family connections & cross-unit sharing", True),
    ("family_history", "Family health tree & hereditary risk", True),
    ("reports", "Physician profile share reports", True),
    ("assistant", "AI assistant — ask questions about your records (local RAG)", True),
    ("voice", "Voice assistant — hands-free logging by speaking", True),
    ("food_estimate", "Estimate food from a typed description (offline parser)", True),
    ("food_estimate_photo", "Estimate food from a photo (needs a vision model)", True),
    ("public_api", "Public developer API — personal access tokens + /api/v1", True),
    # Patient MCP server (/mcp, /oauth/*, the OAuth well-knowns): default OFF on every install.
    # Off, those routes 404 and Settings → AI assistants is hidden.
    ("mcp_connector", "AI assistant connector (MCP) for patients", False),
    # Off until the web app and both phone apps offer it and ask for the password afterwards.
    ("family_key_change", "Change the family's keys (offered to owners)", False),
    (
        "archive_import",
        "Archive import — seed/merge a unit from an uploaded portable archive",
        True,
    ),
]
KNOWN_FLAGS += extension_flags({key for key, _, _ in KNOWN_FLAGS})


def _side(rules: dict | None, side: str) -> dict:
    return (rules or {}).get(side) or {}


def _has_targets(targets: dict) -> bool:
    return bool(targets.get("users") or targets.get("families") or targets.get("countries"))


def _matches(
    targets: dict,
    *,
    user_id: uuid.UUID | None,
    family_ids: Iterable[uuid.UUID],
    country: str | None,
) -> bool:
    users = {str(u) for u in (targets.get("users") or [])}
    families = {str(f) for f in (targets.get("families") or [])}
    countries = {str(c).upper() for c in (targets.get("countries") or [])}
    if user_id is not None and str(user_id) in users:
        return True
    if families and any(str(f) in families for f in family_ids):
        return True
    if country and country.upper() in countries:
        return True
    return False


def evaluate_flag(
    flag: FeatureFlag,
    *,
    user_id: uuid.UUID | None,
    family_ids: Iterable[uuid.UUID],
    country: str | None,
) -> bool:
    """Resolve a single flag for one subject (pure; unit-testable without a DB)."""
    family_ids = list(family_ids)
    rules = flag.rules or {}
    deny = _side(rules, "deny")
    allow = _side(rules, "allow")
    if _matches(deny, user_id=user_id, family_ids=family_ids, country=country):
        return False
    if _has_targets(allow):
        return _matches(allow, user_id=user_id, family_ids=family_ids, country=country)
    return bool(flag.default_enabled)


async def target_plan_disabled_features(
    session: AsyncSession, family_id: uuid.UUID
) -> frozenset[str]:
    """The selected family's current plan restrictions; never a membership union."""
    from app.extensions import entitlements

    return await entitlements().disabled_features(session, family_id)


async def feature_may_be_enabled(session: AsyncSession, key: str) -> bool:
    """Coarse ingress prefilter only; a stored recipient still needs its own decision."""
    from app.config import get_settings
    from app.services.inbound_mail.gate import email_in_configured
    from app.services.integration_registry import (
        INTEGRATIONS,
        flag_key,
        integration_configured,
        is_available,
        is_switched_off,
    )

    defaults = registered_flag_defaults()
    if key not in defaults:
        return False
    if key == "email_in" and not email_in_configured():
        return False
    if key == "archive_import" and not get_settings().archive_import_enabled:
        return False
    for item in INTEGRATIONS:
        if key == flag_key(item.key) and (
            not is_available(item) or is_switched_off(item.key) or not integration_configured(item)
        ):
            return False
    with session.no_autoflush:
        row = (
            await session.execute(
                select(FeatureFlag.default_enabled, FeatureFlag.rules).where(FeatureFlag.key == key)
            )
        ).one_or_none()
    return (
        defaults[key]
        if row is None
        else bool(row.default_enabled or _has_targets(_side(row.rules, "allow")))
    )


async def ensure_known_flags(session: AsyncSession) -> None:
    """Idempotently create a row for every ``KNOWN_FLAGS`` entry that doesn't exist yet,
    so the admin console always shows the curated switches. Commits nothing — the caller
    owns the transaction."""
    existing = {k for (k,) in (await session.execute(select(FeatureFlag.key))).all()}
    for key, description, default in KNOWN_FLAGS:
        if key not in existing:
            session.add(
                FeatureFlag(key=key, description=description, default_enabled=default, rules={})
            )


# Every runtime consumer uses this explicit target contract.
POLICY_DENIED = "policy_denied"


@dataclass(frozen=True)
class PolicyActor:
    user_id: uuid.UUID | None
    export_mode: Literal["patient", "operator", "transport"] = "patient"
    member_ids: frozenset[uuid.UUID] = frozenset()
    # Transport only: a departing login's own copy may be taken while an owner's person
    # erasure is already pending. The family itself must
    # still be live; no other mode or caller can set it.
    allow_pending_person: bool = False


@dataclass(frozen=True)
class PolicyAction:
    kind: Literal[
        "read",
        "write",
        "mint",
        "use",
        "execute",
        "list",
        "revoke",
        "disconnect",
        "erase",
        "backup",
        "export",
    ]
    dataset: str = "family"


@dataclass(frozen=True)
class TargetPolicyDecision:
    allowed: bool
    reason: Literal["allowed", "policy_denied"]


_ACTIONS = frozenset(
    {
        "read",
        "write",
        "mint",
        "use",
        "execute",
        "list",
        "revoke",
        "disconnect",
        "erase",
        "backup",
        "export",
    }
)
_DATASETS = frozenset(
    {
        "family",
        "token",
        "integration",
        "report",
        "document",
        "hub",
        "intake_link",
        "intake_submissions",
        "archive",
        "backup",
        "explanation",
        "voice",
        "support",
        "email_in",
    }
)
_UNFLAGGED = frozenset({"family", "intake_link", "intake_submissions", "archive", "backup"})
_CLEANUP = frozenset({"list", "revoke", "disconnect", "erase", "backup", "export"})
# "support" and "feedback" are flags of the hosted extension; the names are inert without it.
_ACCOUNT_FLAGS = frozenset({"support", "feedback", "voice"})


def registered_flag_defaults() -> dict[str, bool]:
    from app.services.integration_registry import INTEGRATIONS, flag_key

    defaults = {key: enabled for key, _, enabled in KNOWN_FLAGS}
    defaults.update({flag_key(item.key): item.offer_default for item in INTEGRATIONS})
    return defaults


async def resolve_target_flags(
    session: AsyncSession, *, user_id: uuid.UUID, family_id: uuid.UUID | None
) -> dict[str, bool]:
    """Complete, metadata-only availability for exactly one current family."""
    from app.config import get_settings
    from app.extensions import entitlements
    from app.models.user import User
    from app.services.inbound_mail.gate import email_in_configured
    from app.services.integration_authority import family_actor_allowed
    from app.services.integration_registry import (
        INTEGRATIONS,
        flag_key,
        integration_configured,
        is_available,
        is_switched_off,
    )

    defaults = registered_flag_defaults()
    with session.no_autoflush:
        user = (
            await session.execute(
                select(User.country, User.is_demo, User.is_active).where(User.id == user_id)
            )
        ).one_or_none()
        if user is None or not user.is_active:
            return dict.fromkeys(defaults, False)
        if family_id is not None and not await family_actor_allowed(
            session, user_id=user_id, family_id=family_id, write=False
        ):
            return dict.fromkeys(defaults, False)
        # The entitlement provider reads identity-map objects: it reloads its metadata
        # rows before the plan is composed, including within one transaction.
        await entitlements().refresh(session, family_id)
        plan_off = (
            frozenset()
            if user.is_demo or family_id is None
            else await target_plan_disabled_features(session, family_id)
        )
        rows = (
            (await session.execute(select(FeatureFlag).execution_options(populate_existing=True)))
            .scalars()
            .all()
        )
        by_key = {row.key: row for row in rows}
        families = [] if family_id is None else [family_id]
        resolved = {
            key: (family_id is not None or key in _ACCOUNT_FLAGS)
            and key not in plan_off
            and evaluate_flag(
                by_key.get(key) or FeatureFlag(key=key, default_enabled=default, rules={}),
                user_id=user_id,
                family_ids=families,
                country=user.country,
            )
            for key, default in defaults.items()
        }
        for item in INTEGRATIONS:
            if (
                not is_available(item)
                or is_switched_off(item.key)
                or not integration_configured(item)
            ):
                resolved[flag_key(item.key)] = False
        if not email_in_configured():
            resolved["email_in"] = False
        if not get_settings().archive_import_enabled:
            resolved["archive_import"] = False
        return resolved


async def evaluate_target_policy(
    session: AsyncSession,
    actor: PolicyActor,
    target_family_id: uuid.UUID | None,
    feature: str | None,
    action: PolicyAction,
) -> TargetPolicyDecision:
    """Current authority and availability; callers own their complete lock set."""
    from app.models.family import Family, FamilyMember, Role
    from app.models.user import User
    from app.services.erasure.guard import pending_erasure_predicate
    from app.services.integration_authority import family_actor_allowed, subject_live

    denied = TargetPolicyDecision(False, POLICY_DENIED)
    allowed = TargetPolicyDecision(True, "allowed")
    if action.kind not in _ACTIONS or action.dataset not in _DATASETS:
        return denied
    if feature is None:
        if action.dataset not in _UNFLAGGED:
            return denied
    elif feature not in registered_flag_defaults():
        return denied
    # Explicit internal copy modes are confined to readable archive datasets.
    # A worker principal alone never selects these modes.
    if actor.export_mode in ("operator", "transport"):
        if (
            feature is not None
            or action.kind != "export"
            or action.dataset not in ("archive", "intake_submissions")
            or target_family_id is None
        ):
            return denied
        with session.no_autoflush:
            if (
                await session.scalar(
                    select(Family.id).where(
                        Family.id == target_family_id, Family.erasure_requested_at.is_(None)
                    )
                )
                is None
            ):
                return denied
            if actor.export_mode == "transport":
                if not actor.member_ids:
                    return denied
                for member_id in actor.member_ids:
                    if actor.allow_pending_person:
                        live = (
                            await session.scalar(
                                select(FamilyMember.id).where(
                                    FamilyMember.id == member_id,
                                    FamilyMember.family_id == target_family_id,
                                    ~pending_erasure_predicate(family_id=target_family_id),
                                )
                            )
                            is not None
                        )
                    else:
                        live = await subject_live(
                            session, family_id=target_family_id, member_id=member_id
                        )
                    if not live:
                        return denied
        return allowed
    if actor.export_mode != "patient" or actor.user_id is None:
        return denied
    with session.no_autoflush:
        user = (
            await session.execute(
                select(User.is_active, User.is_demo).where(User.id == actor.user_id)
            )
        ).one_or_none()
        if user is None or not user.is_active:
            return denied
        demo_read = action.kind in ("read", "list") or (
            action.kind == "use" and action.dataset in ("report", "document", "hub")
        )
        if user.is_demo and not demo_read:
            return denied
        # Own-token management is login/row-owned and survives departure; adapters
        # still enforce ownership of the exact token.
        if action.dataset == "token" and action.kind in ("list", "revoke"):
            return allowed
        if target_family_id is None:
            if feature not in _ACCOUNT_FLAGS or action.kind not in ("read", "list"):
                return denied
        else:
            write = action.kind in ("write", "execute", "erase", "revoke", "disconnect")
            write |= action.dataset in ("report", "intake_submissions")
            write |= action.kind == "mint" and action.dataset != "token"
            write |= action.kind == "use" and action.dataset in ("document", "hub")
            if not await family_actor_allowed(
                session, user_id=actor.user_id, family_id=target_family_id, write=write
            ):
                return denied
            if (
                action.kind == "backup"
                or (action.dataset == "archive" and action.kind == "execute")
                or (action.dataset == "intake_link" and action.kind in ("mint", "use", "execute"))
            ):
                role = await session.scalar(
                    select(Membership.role).where(
                        Membership.user_id == actor.user_id,
                        Membership.family_id == target_family_id,
                    )
                )
                if role not in (Role.owner, Role.admin):
                    return denied
        if action.kind in _CLEANUP or feature is None:
            return allowed
        flags = await resolve_target_flags(
            session, user_id=actor.user_id, family_id=target_family_id
        )
        return allowed if flags[feature] else denied


async def require_target_policy(
    session: AsyncSession,
    actor: PolicyActor,
    target_family_id: uuid.UUID | None,
    feature: str | None,
    action: PolicyAction,
) -> None:
    from fastapi import HTTPException

    if not (
        await evaluate_target_policy(session, actor, target_family_id, feature, action)
    ).allowed:
        raise HTTPException(404, "feature not available")
