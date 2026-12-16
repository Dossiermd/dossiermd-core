"""The doctor-v1 report section policy: new input, stored rows and effective scope.

New input goes through :func:`normalise_sections` (the schemas' single validator): omitted means
the safe defaults, ``[]`` and unknown keys are refused, and nothing is ever broadened. Stored
links/templates go through :func:`stored_report_sections`, which never applies fresh defaults:
an unknown-only row is unavailable, not widened. Twins of the selection constants: web
``web/src/lib/report.ts`` ↔ Android ``ui/ReportSections.kt`` ↔ iOS ``UI/ReportSections.swift``,
pinned by ``tests/fixtures/report_sections_doctor_v1.json``.
"""

from __future__ import annotations

import datetime
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas import (
    REPORT_SECTIONS,
    SAFE_REPORT_SECTIONS,
    RenderPreferencesOut,
    ReportSelectionError,
    validate_report_selection,
)

if TYPE_CHECKING:
    from app.models.report import ProfileShareLink, ReportTemplate

__all__ = [
    "CONDITION_SCOPED_SECTIONS",
    "DOCTOR_SELECTION_POLICY",
    "LEGACY_DEFAULT_SECTIONS",
    "LEGACY_LINK_REVIEW",
    "LEGACY_SAFE_SELECTION_POLICY",
    "REPORT_SECTION_FEATURES",
    "REVIEW_REQUIRED_STATUS",
    "ReportScope",
    "ReportSelectionError",
    "ReviewIdentity",
    "ReviewedReport",
    "available_report_sections",
    "effective_report_sections",
    "legacy_selection_needs_review",
    "link_review_required",
    "normalise_sections",
    "require_available_sections",
    "selection_error_detail",
    "stored_report_sections",
    "template_needs_review",
    "template_schedulable",
]

DOCTOR_SELECTION_POLICY = "doctor-v1"
LEGACY_SAFE_SELECTION_POLICY = "legacy-safe-v1"
REVIEW_REQUIRED_STATUS = "Review this report’s sections before scheduled sending resumes."
LEGACY_LINK_REVIEW = "Review this link’s sections"

# What an EMPTY stored CSV meant before doctor-v1 (every section except cycle). Frozen: the
# the baseline migration keeps its own byte-identical copy and never imports this.
LEGACY_DEFAULT_SECTIONS = (
    "profile",
    "records",
    "measurements",
    "labs",
    "hereditary",
    "supplements",
    "treatments",
    "lifestyle",
    "nutrition",
    "exercise",
    "sleep",
    "assessments",
    "documents",
    "triggers",
)

# A condition-scoped report can only narrow these two domains to the chosen conditions.
CONDITION_SCOPED_SECTIONS = frozenset({"records", "documents"})

# Each section's availability flag(s) (app/services/feature_flags.py KNOWN_FLAGS); any one on is
# enough. Profile, records and social history have no flag and are always available. Twin:
# web lib/report.ts ↔ Android ui/ReportSections.kt ↔ iOS UI/ReportSections.swift
# `REPORT_SECTION_FEATURES`, pinned by tests/fixtures/report_sections_doctor_v1.json "features".
REPORT_SECTION_FEATURES: dict[str, tuple[str, ...]] = {
    "measurements": ("measurements",),
    "labs": ("labs",),
    "hereditary": ("family_history",),
    "supplements": ("supplements", "medications"),
    "treatments": ("treatments",),
    "nutrition": ("nutrition",),
    "exercise": ("exercise",),
    "sleep": ("sleep",),
    "assessments": ("assessments",),
    "documents": ("documents",),
    "cycle": ("cycle",),
    "triggers": ("trigger_finder",),
}


@dataclass(frozen=True)
class ReportScope:
    """A validated report definition: what a review previews and a mint repeats.

    ``sections`` is the normalised request; ``effective_sections`` what the report can carry
    (a condition scope narrows to records/documents; a hub report carries none)."""

    sections: tuple[str, ...]
    effective_sections: tuple[str, ...]
    condition_ids: frozenset[uuid.UUID]
    hub_ref: str | None
    window_days: int | None
    expires_in_days: int


@dataclass(frozen=True)
class ReviewIdentity:
    """Who reviewed: the validated session binding, never a header or body value.
    A normal refresh keeps every field; another sign-in, a token-version, device, browser or
    deployment epoch change does not."""

    user_id: uuid.UUID
    session_id: uuid.UUID
    token_version: int
    device_id: uuid.UUID | None
    device_epoch: int | None
    browser_context_id: uuid.UUID | None
    browser_epoch: int | None
    realm: str
    issuer: str
    audience: str
    deployment_epoch: str


@dataclass(frozen=True)
class ReviewedReport:
    """Internal proof that a current review matches the current report. Never a request DTO;
    only report_review.require_review builds one."""

    family_id: uuid.UUID
    member_id: uuid.UUID
    identity: ReviewIdentity
    scope: ReportScope
    as_of: datetime.datetime
    digest: str
    format_preferences: RenderPreferencesOut


def normalise_sections(sections: list[str] | None, *, hub_ref: str | None = None) -> list[str]:
    """The sole rule for NEW input; see ``app.schemas.validate_report_selection``."""
    return validate_report_selection(sections, hub_ref=hub_ref)


def effective_report_sections(sections: list[str], *, condition_scoped: bool) -> list[str]:
    """The scope a report can actually carry. A condition-scoped report keeps only records and
    documents; if nothing is left the selection is refused rather than sent empty."""
    if not condition_scoped:
        return list(sections)
    effective = [s for s in sections if s in CONDITION_SCOPED_SECTIONS]
    if not effective:
        raise ReportSelectionError("report_sections_empty")
    return effective


def stored_report_sections(csv: str, *, legacy: bool, hub_ref: str | None) -> list[str]:
    """Read a stored link/template scope. Known keys in canonical order, unknown keys dropped,
    never defaulted: an unknown-only row reads as ``[]`` (unavailable). A blank ordinary CSV is
    the historical "everything except cycle" only for a legacy (null-policy) row; a hub link
    is hub-only."""
    if hub_ref:
        return []
    keys = {s.strip() for s in (csv or "").split(",") if s.strip()}
    if not keys:
        return list(LEGACY_DEFAULT_SECTIONS) if legacy else []
    return [s for s in REPORT_SECTIONS if s in keys]


def legacy_selection_needs_review(csv: str) -> bool:
    """True when a stored legacy scope holds anything beyond the safe defaults — a blank CSV
    (which meant hereditary and every sensitive domain), an optional/sensitive key, or a key
    this server does not know."""
    keys = [s.strip() for s in (csv or "").split(",") if s.strip()]
    return not keys or any(k not in SAFE_REPORT_SECTIONS for k in keys)


def link_review_required(link: ProfileShareLink) -> bool:
    """A legacy (null-policy) ordinary link whose scope goes beyond the safe defaults. Read
    from the stored CSV only — never from report content."""
    return (
        link.selection_policy_version is None
        and not link.hub_ref
        and legacy_selection_needs_review(link.sections)
    )


def template_needs_review(template: ReportTemplate) -> bool:
    """A legacy (null-policy) template whose stored scope goes beyond the safe defaults: its
    schedules may not be resumed by hand until it is edited to a safe scope or reviewed."""
    return template.selection_policy_version is None and legacy_selection_needs_review(
        template.sections
    )


def template_schedulable(template: ReportTemplate, *, manual: bool) -> bool:
    """May this definition be sent on a schedule? A deliberate create or resume
    needs a reviewed (doctor-v1) definition. The worker also keeps sending an already-active
    schedule on an unchanged legacy-safe definition while its stored list stays non-empty,
    known and safe. Null and unknown versions never send."""
    policy = template.selection_policy_version
    if policy == DOCTOR_SELECTION_POLICY:
        return True
    if manual or policy != LEGACY_SAFE_SELECTION_POLICY:
        return False
    keys = [s.strip() for s in (template.sections or "").split(",") if s.strip()]
    return bool(keys) and all(k in SAFE_REPORT_SECTIONS for k in keys)


async def available_report_sections(
    session: AsyncSession, *, user_id: uuid.UUID, family_id: uuid.UUID
) -> list[str]:
    """The sections this person's current feature availability allows, in canonical order."""
    from app.services.feature_flags import resolve_target_flags

    flags = await resolve_target_flags(session, user_id=user_id, family_id=family_id)
    return [
        s
        for s in REPORT_SECTIONS
        if s not in REPORT_SECTION_FEATURES
        or any(flags.get(f, False) for f in REPORT_SECTION_FEATURES[s])
    ]


async def require_available_sections(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    sections: list[str] | None,
) -> list[str]:
    """Resolve new input against availability. Omitted → the safe defaults that are available;
    an explicit unavailable section → 404 (never silently dropped, never broadened)."""
    available = set(await available_report_sections(session, user_id=user_id, family_id=family_id))
    if sections is None:
        return [s for s in normalise_sections(None) if s in available]
    chosen = normalise_sections(sections)
    if any(s not in available for s in chosen):
        raise HTTPException(404, "feature not available")
    return chosen


def selection_error_detail(exc: ReportSelectionError) -> dict[str, str]:
    """The typed 422 body a service/GET refusal carries."""
    return {"code": exc.code, "message": str(exc)}
