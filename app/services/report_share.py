"""Physician profile-report share links + the shared report assembler.

A capability link a clinician can open without an account: it exposes a selected
set of one person's profile sections, decrypted through the audited crypto
boundary (a ``report-link`` worker principal). Bounded by a 256-bit token, a
short default lifetime, revocation, and an audit trail — exactly like a document
share link, but the payload is an assembled, read-only report instead of a file.

``assemble_report`` is the ONE report builder: the public share link
(``build_report``), the authenticated in-app print view (``app/api/reports.py``),
and the scheduled email sender (``app/services/report_schedule.py`` — which mints
links, so it converges on ``build_report`` at view time) all produce the same
document from the same code path.
"""

from __future__ import annotations

import datetime
import json
import math
import re
import secrets
import uuid
from collections import Counter
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import record_audit
from app.localization import is_valid_timezone
from app.models.assessment import Assessment
from app.models.audit import AuditAction
from app.models.cycle import CycleLog
from app.models.document import (
    Document,
    DocumentCollection,
    DocumentType,
    RecordDocumentLink,
    ScanStatus,
)
from app.models.episode import Episode
from app.models.exercise import WorkoutExercise, WorkoutSession, WorkoutSet
from app.models.family import FamilyMember
from app.models.immunization import Immunization
from app.models.lab import LabPanel, LabResult
from app.models.lifestyle import SocialHistory
from app.models.measurement import Measurement, MeasurementChunk, MetricType

# (Measurement rows are read via the shared chunk-aware reader below)
from app.models.nutrition import FoodEntry, FoodEntrySource
from app.models.record import MedicalRecord
from app.models.report import ProfileShareLink
from app.models.sleep import SleepEntry
from app.models.supplement import Supplement
from app.models.treatment import TreatmentCycle
from app.models.user import User
from app.schemas import (
    FoodNutrientInterpretationOut,
    ReportAssessmentItem,
    ReportCycleSummary,
    ReportDocumentItem,
    ReportFoodItem,
    ReportImmunizationItem,
    ReportLabPanelItem,
    ReportLabResultItem,
    ReportLifestyle,
    ReportMeasurementItem,
    ReportNutritionDay,
    ReportOut,
    ReportProfile,
    ReportRecordItem,
    ReportSleepNight,
    ReportSleepSummary,
    ReportSupplementItem,
    ReportTreatmentItem,
    ReportTriggerFinding,
    ReportTriggerPack,
    ReportWorkoutExerciseItem,
    ReportWorkoutItem,
)
from app.schemas.measurement_window import MeasurementWindowOut
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.security.principal import Principal
from app.security.tno_metadata import (
    hydrate_document_names_with_cipher,
    hydrate_member_names_with_cipher,
    is_blinded,
)
from app.services import assessment as assessment_service
from app.services import questionnaire_catalog as qcatalog
from app.services.condition_pack_catalog import CATALOG
from app.services.day_total_sources import counted_in_day_total
from app.services.dose_schedule import describe_schedule, effective_schedule
from app.services.erasure.guard import subject_erasure_pending
from app.services.feature_flags import (
    PolicyAction,
    PolicyActor,
    evaluate_target_policy,
    require_target_policy,
)
from app.services.hereditary import compute_hereditary_risk
from app.services.immunization import decrypt_immunization
from app.services.integration_authority import subject_live
from app.services.lab import decrypt_panel, decrypt_result, resolve_flag, stored_ref_source
from app.services.measurement import (
    ChunkReading,
    MeasurementValue,
    _downsample_per_series,
    measurement_computation,
)
from app.services.measurement_policy import is_cumulative_metric
from app.services.measurement_summary import (
    MeasurementSummaryTooLarge,
    _aware,
    is_known_minor,
    summarise_with_cipher,
    summary_for_egress,
)
from app.services.measurement_window import measurement_report_window
from app.services.nutrient_interpretation import MICRONUTRIENT_KEYS, food_interpretation
from app.services.nutrition import decrypt_food
from app.services.outward_manifest import collecting, note_refs, note_series
from app.services.private_egress import (
    EgressPurpose,
    SourceRef,
    lock_source_egress_families,
    require_public_sources,
    source_predicate,
    sources_eligible,
)
from app.services.records import record_date_fields, record_date_state
from app.services.report_sections import ReportScope, ReportSelectionError, stored_report_sections
from app.services.share_link import (
    current_capability,
    hash_token,
    link_unavailable,
    prepared_hash,
)
from app.services.sleep import decrypt_sleep, eligible_asleep_minutes, sleep_payload_for_read
from app.services.supplement import decrypt_payload
from app.services.treatment import current_cycle_number
from app.services.triggers import compute_triggers, day_bounds

LINK_PRINCIPAL = Principal.worker("report-link")
MAX_DAYS = 365

# Default lookback (days) per diary-style section when no explicit window is chosen.
NUTRITION_WINDOW = 30
EXERCISE_WINDOW = 90
SLEEP_WINDOW = 30
# Wider than the diary sections: a clinician asking about cycles needs several cycles to judge
# regularity, and a year covers ~12 of them.
CYCLE_WINDOW = 365
# Labs were the ONLY clinical section with neither a window nor a cap: a "share my bloods"
# link handed over every panel ever recorded. Wider than the diary sections because a lipid
# panel or an HbA1c a year old is still clinically current — but bounded, like its neighbours.
LABS_WINDOW = 365
# Trigger-pack features sourced from CycleLog (SRC_CYCLE in condition_pack_catalog). These are
# menstrual-cycle data wearing a different hat, so they follow the "cycle" section's opt-in.
_CYCLE_TRIGGER_FEATURES = frozenset({"menstruation"})
# Caps that keep a report printable (and its assembly bounded).
EXERCISE_MAX_SESSIONS = 60
LABS_MAX_PANELS = 40
ASSESSMENTS_MAX = 20
SLEEP_MAX_NIGHTS = 31


#: Sources whose numbers a model or a parser produced rather than a person looking them up.
_ESTIMATED_SOURCES = frozenset({FoodEntrySource.text_estimate, FoodEntrySource.photo_estimate})

#: Shown above the food diary whenever the window contains estimated rows. Someone OTHER than
#: the patient reads this report, so the disclosure has to travel with the numbers — the
#: "Approx" chip only exists on the patient's own screens.
NUTRITION_ESTIMATE_NOTE = (
    "Some entries below were estimated from a photo or a written description rather than "
    "measured or looked up, and are marked \u201capprox\u201d. Treat them as rough."
)


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


def _round_half_away(value: float, places: int = 0) -> float:
    """Half away from zero. TWIN: the offline report's ``roundHalfAway``
    (viewer/src/data/report.ts) runs the same float steps, so a live and an offline sleep
    summary agree; Python's ``round`` is half-to-even and read 450.5 minutes as 450."""
    scale = 10**places
    return math.copysign(math.floor(abs(value) * scale + 0.5), value) / scale


def _by_day_source(
    items: list[tuple[Measurement | ChunkReading, MeasurementValue]],
    whole_days: list[tuple[Measurement | ChunkReading, MeasurementValue]],
    zone: ZoneInfo,
) -> tuple[
    list[tuple[Measurement | ChunkReading, MeasurementValue]],
    list[tuple[Measurement | ChunkReading, MeasurementValue]],
]:
    """The report's convertible readings: those its charts add up, then the steps, calories
    and other per-day amounts that another source already supplies for the day. The source is
    chosen from ``whole_days``, like the summaries'."""
    usable = [(m, v) for m, v in items if measurement_computation(m, v) is not None]
    daily = [
        m
        for m, v in whole_days
        if is_cumulative_metric(m.metric_type, m.custom_metric)
        and measurement_computation(m, v) is not None
    ]
    counted = {
        id(m)
        for m in counted_in_day_total(
            daily,
            lambda m: (
                m.metric_type,
                m.custom_metric,
                m.unit if m.metric_type == MetricType.other else None,
                _aware(m.measured_at).astimezone(zone).date(),
            ),
        )
    }
    left_out = {id(m) for m in daily} - counted
    return (
        [(m, v) for m, v in usable if id(m) not in left_out],
        [(m, v) for m, v in usable if id(m) in left_out],
    )


# Fixed copy twins: web src/lib/reportAvailability.ts ↔ Android ui/Roles.kt ↔ iOS UI/Roles.swift.
REPORT_UNAVAILABLE = "This report is unavailable."


class ReportUnavailableError(LookupError):
    """Internal report refusal. Adapters map it to fixed copy: the authenticated
    ``REPORT_UNAVAILABLE`` or the public ``LINK_UNAVAILABLE``, never an identity or erasure
    explanation. A LookupError, so existing public catches stay indistinguishable."""


async def require_report_subject(
    session: AsyncSession, *, family_id: uuid.UUID, member_id: uuid.UUID
) -> None:
    """Pending erasure always denies new release: before secrets, password work or decrypt.

    The caller has frozen the complete family set (``lock_source_egress_families``)."""
    if await subject_erasure_pending(session, family_id=family_id, member_id=member_id):
        raise ReportUnavailableError(REPORT_UNAVAILABLE)


def _concrete_sections(sections: list[str]) -> list[str]:
    """An already-resolved scope in canonical order. Never expands an empty list:
    callers resolve defaults from new input or stored rows before they get here."""
    return stored_report_sections(",".join(sections), legacy=False, hub_ref=None)


async def create_report_link(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    sections: list[str],
    expires_in_days: int,
    created_by_user_id: uuid.UUID | None,
    principal: Principal,
    password: str | None = None,
    password_hash: str | None = None,
    condition_ids: list[uuid.UUID] | None = None,
    include_tier2: bool = False,
    window_days: int | None = None,
    hub_ref: str | None = None,
    selection_policy_version: str | None = None,
    label: str | None = None,
    format_preferences: dict[str, Any] | None = None,
    expires_at: datetime.datetime | None = None,
) -> tuple[ProfileShareLink, str]:
    """Mint a report link. Returns ``(link, raw_token)`` — only the hash is stored;
    the raw token is shown to the creator once. When ``password`` is given, its hash is
    stored as a required second factor at the public viewer. ``condition_ids`` scopes the
    report to specific conditions (+ their linked documents) for a more private share.

    ``expires_at`` (a break-glass reissue) gives the replacement its predecessor's exact
    expiry instead of ``expires_in_days`` from now, so the link and its audit row state the real
    remaining lifetime.

    The ordinary HTTP mint reaches this only after ``report_review.require_review``
    in the same final transaction, passing the reviewed provenance, label and format snapshot;
    break-glass and the schedule worker call it under their own independent authority."""
    from app.services.private_egress import lock_source_egress_families

    # Password material is prepared before the lock (a locked caller passes a hash).
    password_hash = await prepared_hash(
        session, family_id=family_id, password=password, password_hash=password_hash
    )
    await lock_source_egress_families(session, family_id=family_id, sources=())
    await require_target_policy(
        session,
        PolicyActor(created_by_user_id),
        family_id,
        "reports",
        PolicyAction("mint", "report"),
    )
    if hub_ref:
        await require_target_policy(
            session,
            PolicyActor(created_by_user_id),
            family_id,
            "condition_hubs",
            PolicyAction("mint", "hub"),
        )
    await require_report_subject(session, family_id=family_id, member_id=member_id)
    if hub_ref:
        from app.services.hubs.egress import hub_blocked, private_hub_refusal

        if await hub_blocked(session, family_id=family_id, hub_id=hub_ref, member_id=member_id):
            raise private_hub_refusal()
    if not hub_ref:
        await require_public_sources(
            session,
            family_id=family_id,
            sources=tuple(
                SourceRef("medical_records", cid, member_id) for cid in (condition_ids or [])
            ),
            member_ids=frozenset({member_id}),
        )
    days = max(1, min(expires_in_days, MAX_DAYS))
    if expires_at is None:
        expires_at = _now() + datetime.timedelta(days=days)
    else:  # whole days still to run, never the default
        days = max(1, math.ceil((expires_at - _now()) / datetime.timedelta(days=1)))
    # A hub link carries only the header and hub. An ordinary link needs a
    # concrete scope: an empty or unknown-only one is refused before any token exists.
    chosen = [] if hub_ref else _concrete_sections(sections)
    if not hub_ref and not chosen:
        raise ReportSelectionError("report_sections_empty")
    cond_csv = "" if hub_ref else ",".join(str(c) for c in (condition_ids or []))
    raw_token = secrets.token_urlsafe(32)
    link = ProfileShareLink(
        family_id=family_id,
        member_id=member_id,
        token=hash_token(raw_token),  # store the hash; raw returned once
        password_hash=password_hash,
        sections=",".join(chosen),
        condition_ids=cond_csv,
        include_tier2=include_tier2,
        window_days=window_days,
        hub_ref=hub_ref,
        selection_policy_version=selection_policy_version,
        label=label,
        format_preferences=format_preferences,
        expires_at=expires_at,
        created_by_user_id=created_by_user_id,
    )
    session.add(link)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.report_link_create,
        family_id=family_id,
        resource=str(member_id),
        reason=(
            f"hub report link, {days}d" if hub_ref else f"report link [{','.join(chosen)}], {days}d"
        ),
    )
    return link, raw_token


async def list_report_links(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> list[ProfileShareLink]:
    return list(
        (
            await session.execute(
                select(ProfileShareLink)
                .where(
                    ProfileShareLink.family_id == family_id,
                    ProfileShareLink.member_id == member_id,
                    # A sealed link still waiting for its upload is not listed.
                    or_(
                        ProfileShareLink.sealing.is_(None),
                        ProfileShareLink.activated_at.is_not(None),
                    ),
                )
                .order_by(ProfileShareLink.created_at.desc())
            )
        ).scalars()
    )


async def _unexpired_report_row(
    session: AsyncSession, *conditions: ColumnElement[bool]
) -> ProfileShareLink | None:
    link = (
        await session.execute(
            select(ProfileShareLink).where(*conditions).execution_options(autoflush=False)
        )
    ).scalar_one_or_none()
    if link is None or link.revoked_at is not None:
        return None
    if link.sealing is not None and link.activated_at is None:
        return None  # a sealed link reserved for upload is no link yet (ADR-0061)
    expires = link.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=datetime.UTC)
    if expires <= _now():
        return None
    return link


async def resolve_active_report(session: AsyncSession, token: str) -> ProfileShareLink | None:
    link = await _unexpired_report_row(session, ProfileShareLink.token == hash_token(token))
    return await current_report_link(session, link) if link is not None else None


async def peek_active_report_by_reference(
    session: AsyncSession, *, link_id: uuid.UUID, token_hash: str
) -> ProfileShareLink | None:
    """Lock-free first look: unexpired and unrevoked only (see ``peek_active_by_reference``)."""
    return await _unexpired_report_row(
        session, ProfileShareLink.id == link_id, ProfileShareLink.token == token_hash
    )


async def resolve_active_report_by_reference(
    session: AsyncSession, *, link_id: uuid.UUID, token_hash: str
) -> ProfileShareLink | None:
    """A capability handle's twin: the stored row must still carry the opened hash."""
    link = await _unexpired_report_row(
        session, ProfileShareLink.id == link_id, ProfileShareLink.token == token_hash
    )
    return await current_report_link(session, link) if link is not None else None


async def current_report_link(
    session: AsyncSession, link: ProfileShareLink
) -> ProfileShareLink | None:
    from app.models.breakglass import BreakGlassRequest
    from app.services.breakglass import _grant_allowed, _locked_grant

    # Emergency links retain the genuine grant/connection authority, including
    # both families' lock order; a worker attribution never supplies that grant.
    bridge = (
        await session.execute(
            select(BreakGlassRequest.id, BreakGlassRequest.grant_id)
            .where(BreakGlassRequest.released_link_id == link.id)
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    grant = None
    if bridge is not None:
        grant, connection = await _locked_grant(session, bridge.grant_id)
        request = await session.get(BreakGlassRequest, bridge.id, populate_existing=True)
        if (
            grant is None
            or connection is None
            or request is None
            or request.status != "released"
            or request.released_link_id != link.id
            or not await _grant_allowed(session, grant, connection, request.requested_by_user_id)
        ):
            return None
    # Source rows precede capability rows: raw privacy triggers update capabilities.
    metadata = (
        await session.execute(
            select(
                ProfileShareLink.family_id,
                ProfileShareLink.member_id,
                ProfileShareLink.hub_ref,
                ProfileShareLink.condition_ids,
            )
            .where(ProfileShareLink.id == link.id)
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if metadata is None:
        return None
    await lock_source_egress_families(session, family_id=metadata.family_id, sources=())
    # Before any source, hub or capability work: an erasing subject is never served.
    if await subject_erasure_pending(
        session, family_id=metadata.family_id, member_id=metadata.member_id
    ):
        return None
    try:
        conditions = tuple(
            uuid.UUID(cid) for cid in (metadata.condition_ids or "").split(",") if cid
        )
    except ValueError:
        return None
    if not metadata.hub_ref and not await sources_eligible(
        session,
        family_id=metadata.family_id,
        sources=tuple(SourceRef("medical_records", cid, metadata.member_id) for cid in conditions),
        member_ids=frozenset({metadata.member_id}),
        purpose=EgressPurpose.PUBLIC_SHARE,
    ):
        return None
    if metadata.hub_ref:
        from app.services.hubs.egress import hub_blocked

        try:
            if await hub_blocked(
                session,
                family_id=metadata.family_id,
                hub_id=metadata.hub_ref,
                member_id=metadata.member_id,
            ):
                return None
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return None
    current = await current_capability(session, link, feature="reports", dataset="report")
    if current is None or not await subject_live(
        session, family_id=current.family_id, member_id=current.member_id
    ):
        return None
    if (current.family_id, current.member_id, current.hub_ref, current.condition_ids) != tuple(
        metadata
    ):
        return None
    link = current
    if link.include_tier2 and grant is None:
        return None
    if grant is not None and (
        grant.family_id != link.family_id
        or grant.member_id != link.member_id
        or grant.created_by_user_id != link.created_by_user_id
    ):
        return None
    if (
        link.hub_ref
        and not (
            await evaluate_target_policy(
                session,
                PolicyActor(link.created_by_user_id),
                link.family_id,
                "condition_hubs",
                PolicyAction("use", "hub"),
            )
        ).allowed
    ):
        return None
    return link


def link_sections(link: ProfileShareLink) -> list[str]:
    """A stored link's scope, never re-defaulted; ``[]`` = unavailable."""
    return stored_report_sections(
        link.sections,
        legacy=link.selection_policy_version is None,
        hub_ref=link.hub_ref,
    )


async def build_report(session: AsyncSession, link: ProfileShareLink) -> ReportOut:
    """Assemble the decrypted report for a valid link; records the access."""
    # Direct callers get the typed refusal; never trust the detached link's own fields.
    stored = (
        await session.execute(
            select(ProfileShareLink.family_id, ProfileShareLink.member_id)
            .where(ProfileShareLink.id == link.id)
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if stored is None:
        raise link_unavailable()
    await lock_source_egress_families(session, family_id=stored.family_id, sources=())
    await require_report_subject(session, family_id=stored.family_id, member_id=stored.member_id)
    current = await current_report_link(session, link)
    if current is None or current.sealing is not None:
        # A sealed copy is served only as ciphertext (POST /capabilities/report/sealed).
        raise link_unavailable()
    link = current
    cond_ids: set[uuid.UUID] = set()
    for c in (link.condition_ids or "").split(","):
        c = c.strip()
        if c:
            try:
                cond_ids.add(uuid.UUID(c))
            except ValueError:
                pass
    expires = link.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=datetime.UTC)
    if link.hub_ref:
        # A hub link is HUB-ONLY: the report's header + the live hub block;
        # no section is assembled. Imported here — app.services.hubs imports report models.
        from app.services.hubs.share import build_hub_share

        member = await session.get(FamilyMember, link.member_id)
        if member is None or member.family_id != link.family_id:
            raise ReportUnavailableError(REPORT_UNAVAILABLE)
        if member.display_name_ciphertext:
            async with open_family_cipher(
                session,
                link.family_id,
                LINK_PRINCIPAL,
                reason="report-link hub header",
                for_write=False,
            ) as hc:
                hydrate_member_names_with_cipher(hc, member)
        report = ReportOut(
            member_name=member.display_name,
            generated_at=_now(),
            expires_at=expires,
            sections=[],
            window_days=link.window_days,
            hub=await build_hub_share(session, link, principal=LINK_PRINCIPAL),
        )
    else:
        if not link_sections(link):
            # An unknown-only stored scope is unavailable, never broadened to defaults.
            raise ReportUnavailableError(REPORT_UNAVAILABLE)
        creator = (
            await session.get(User, link.created_by_user_id) if link.created_by_user_id else None
        )
        report = await assemble_report(
            session,
            family_id=link.family_id,
            member_id=link.member_id,
            sections=link_sections(link),
            principal=LINK_PRINCIPAL,
            reason="report-link view",
            cond_ids=cond_ids,
            include_tier2=bool(getattr(link, "include_tier2", False)),
            window_days=link.window_days,
            expires_at=expires,
            # A stored zone that is not a valid IANA name falls back to UTC, like a blank one
            # (hubs/zones.py user_zone): the link holder gets the report, never a 500.
            measurement_tz=creator.timezone
            if creator and creator.timezone and is_valid_timezone(creator.timezone)
            else None,
        )
    link.access_count += 1
    link.last_accessed_at = _now()
    await record_audit(
        session,
        actor_type=LINK_PRINCIPAL.actor_type,
        actor_id=LINK_PRINCIPAL.actor_id,
        action=AuditAction.report_link_access,
        family_id=link.family_id,
        resource=str(link.member_id),
        reason=str(link.id),
    )
    return report


async def assemble_egress_report(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    scope: ReportScope,
    principal: Principal,
    reason: str,
    as_of: datetime.datetime,
    created_by_user_id: uuid.UUID | None,
    expires_at: datetime.datetime | None = None,
) -> ReportOut:
    """The public-shaped report for a concrete scope: the review preview and
    the reviewed mint's reassembly. Same assembler, the same Tier-2 exclusion and the same
    creator timezone as the public read; a hub scope carries only its header and live hub."""
    creator = await session.get(User, created_by_user_id) if created_by_user_id else None
    if scope.hub_ref:
        from app.services.hubs.share import hub_share_block

        await lock_source_egress_families(session, family_id=family_id, sources=())
        await require_report_subject(session, family_id=family_id, member_id=member_id)
        member = await session.get(FamilyMember, member_id, populate_existing=True)
        if member is None or member.family_id != family_id:
            raise ReportUnavailableError(REPORT_UNAVAILABLE)
        if member.display_name_ciphertext:
            async with open_family_cipher(
                session, family_id, principal, reason=reason, for_write=False
            ) as hc:
                hydrate_member_names_with_cipher(hc, member)
        return ReportOut(
            member_name=member.display_name,
            generated_at=as_of,
            expires_at=expires_at or as_of,
            sections=[],
            window_days=scope.window_days,
            hub=await hub_share_block(
                session,
                family_id=family_id,
                member_id=member_id,
                hub_ref=scope.hub_ref,
                window_days=scope.window_days,
                created_by_user_id=created_by_user_id,
                principal=principal,
                now=as_of,
            ),
        )
    return await assemble_report(
        session,
        family_id=family_id,
        member_id=member_id,
        sections=list(scope.effective_sections),
        principal=principal,
        reason=reason,
        cond_ids=set(scope.condition_ids),
        window_days=scope.window_days,
        expires_at=expires_at,
        measurement_tz=creator.timezone
        if creator and creator.timezone and is_valid_timezone(creator.timezone)
        else None,
        as_of=as_of,
    )


# An extension no scanner writes. A name such as "IM0001" or "1.2.840.113" has none.
_OTHER_EXTENSION = re.compile(
    r"\.(?!(?:dcm|dicom|ima|img|mr|ct)$)[a-z][a-z0-9]*$", re.IGNORECASE | re.ASCII
)


def _is_scan_image(content_type: str, filename: str) -> bool:
    """An image slice, including one off a hospital CD, which is often stored as plain bytes.
    TWIN: ``isScanImage`` in viewer/src/data/report.ts."""
    if content_type == "application/octet-stream":
        return not _OTHER_EXTENSION.search(filename)
    return content_type == "application/dicom" or content_type.startswith("image/")


async def assemble_report(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    sections: list[str],
    principal: Principal,
    reason: str,
    cond_ids: set[uuid.UUID] | None = None,
    include_tier2: bool = False,
    window_days: int | None = None,
    expires_at: datetime.datetime | None = None,
    measurement_tz: str | None = None,
    as_of: datetime.datetime | None = None,
) -> ReportOut:
    """The ONE physician-report assembler (share link, in-app print, schedules).

    ``window_days`` bounds the diary-style sections (nutrition/exercise/sleep);
    None = each section's own default. The caller owns auditing the *access*
    (link access / authenticated view) — the crypto-boundary open is audited
    here via ``reason`` as always. ``as_of`` is the report's one clock: a
    reviewed mint reassembles at its receipt's issued instant, so crossing midnight does not
    move a window while an edited or backdated row inside it still changes the report."""
    as_of = as_of or _now()
    await lock_source_egress_families(session, family_id=family_id, sources=())
    # Outside every per-section catch: a denial can never become an empty report.
    await require_report_subject(session, family_id=family_id, member_id=member_id)
    await require_public_sources(
        session,
        family_id=family_id,
        sources=tuple(SourceRef("medical_records", cid, member_id) for cid in (cond_ids or ())),
        member_ids=frozenset({member_id}),
    )
    member = await session.get(FamilyMember, member_id, populate_existing=True)
    if member is None or member.family_id != family_id:
        raise ReportUnavailableError(REPORT_UNAVAILABLE)
    sections = _concrete_sections(list(sections))
    if not sections:
        # Callers resolve defaults first; an empty scope is never widened here.
        raise ReportUnavailableError(REPORT_UNAVAILABLE)
    want = set(sections)
    cond_ids = cond_ids or set()

    # Condition-scoped report → only condition records + their linked documents are
    # shareable. Measurements/labs/supplements/hereditary CAN'T be narrowed to a
    # condition, so including them would silently over-share the person's whole profile
    # far beyond the chosen condition (a privacy violation on an unauthenticated link).
    if cond_ids:
        want &= {"records", "documents"}
    # Discover permitted metadata before any encrypted column or boundary. The whole
    # dependency set is locked parent-first, including relatives used by hereditary risk.
    models = {
        "records": (MedicalRecord, Immunization),
        "documents": (Document,),
        "measurements": (Measurement,),
        "labs": (LabPanel, LabResult),
        "supplements": (Supplement,),
        "treatments": (TreatmentCycle,),
        "lifestyle": (SocialHistory,),
        "nutrition": (FoodEntry,),
        "exercise": (WorkoutSession,),
        "sleep": (SleepEntry,),
        "assessments": (Assessment,),
        "cycle": (CycleLog,),
        "hereditary": (MedicalRecord,),
        "triggers": (Episode, CycleLog, SleepEntry, Measurement),
    }
    refs: set[SourceRef] = set()
    candidate_queries = []
    locked_ids: dict[type, set[uuid.UUID]] = {}
    # One clock read for the whole report: the lock cohort uses the same instant.
    today = as_of.date()
    # The trigger analysis reads the account's days, so its sources are found over the same ones.
    trigger_zone = ZoneInfo(
        measurement_tz if measurement_tz and is_valid_timezone(measurement_tz) else "UTC"
    )
    trigger_end = as_of.astimezone(trigger_zone).date()
    trigger_start = trigger_end - datetime.timedelta(days=180)
    trigger_from = day_bounds(trigger_start, trigger_end, trigger_zone)[0]
    encrypted_input = False
    for section in sorted(want):
        for model in models.get(section, ()):
            if cond_ids and model is Immunization:
                continue
            purpose = (
                EgressPurpose.COPY_OF_RECORD
                if include_tier2 and section in {"records", "documents"}
                else EgressPurpose.PUBLIC_SHARE
            )
            query = select(model.id, model.member_id).where(
                source_predicate(
                    model.__tablename__,
                    family_id=family_id,
                    purpose=purpose,
                    check_scan=section != "documents",
                )
            )
            if section != "hereditary":
                query = query.where(model.member_id == member_id)
            else:
                query = query.where(MedicalRecord.is_hereditary.is_(True))
            if model is MedicalRecord and cond_ids:
                query = query.where(MedicalRecord.id.in_(cond_ids))
            # Match the actual section's cohort before locking; dense device histories
            # must never turn a recent report into a lifetime metadata walk.
            if model is Measurement:
                metadata_start = (
                    trigger_from
                    if section == "triggers"
                    else datetime.datetime.combine(
                        today - datetime.timedelta(days=window_days or 90),
                        datetime.time.min,
                        tzinfo=datetime.UTC,
                    )
                )
                query = query.where(
                    Measurement.measured_at >= metadata_start, Measurement.measured_at <= as_of
                )
            elif model is Supplement:
                query = query.where(Supplement.active.is_(True))
            elif model is FoodEntry:
                query = query.where(
                    FoodEntry.logged_on
                    >= today - datetime.timedelta(days=window_days or NUTRITION_WINDOW)
                )
            elif model is WorkoutSession:
                query = (
                    query.where(
                        WorkoutSession.performed_on
                        >= today - datetime.timedelta(days=window_days or EXERCISE_WINDOW)
                    )
                    .order_by(WorkoutSession.performed_on.desc(), WorkoutSession.position)
                    .limit(EXERCISE_MAX_SESSIONS)
                )
            elif model is SleepEntry:
                query = query.where(
                    SleepEntry.night_of
                    >= (
                        trigger_start
                        if section == "triggers"
                        else today - datetime.timedelta(days=window_days or SLEEP_WINDOW)
                    )
                )
            elif model is CycleLog:
                query = query.where(
                    CycleLog.logged_on
                    >= (
                        trigger_start
                        if section == "triggers"
                        else today - datetime.timedelta(days=window_days or CYCLE_WINDOW)
                    )
                )
            elif model is Assessment:
                query = query.order_by(Assessment.taken_on.desc()).limit(ASSESSMENTS_MAX)
            elif model in (LabPanel, LabResult):
                metadata_panels = (
                    select(LabPanel.id)
                    .where(
                        LabPanel.family_id == family_id,
                        LabPanel.member_id == member_id,
                        source_predicate("lab_panels", family_id=family_id),
                        LabPanel.collected_on
                        >= today - datetime.timedelta(days=window_days or LABS_WINDOW),
                    )
                    .order_by(LabPanel.collected_on.desc())
                    .limit(LABS_MAX_PANELS)
                )
                query = query.where(
                    (LabPanel.id if model is LabPanel else LabResult.panel_id).in_(metadata_panels)
                )
            if model is LabResult:
                query = query.where(LabResult.panel_id.in_(locked_ids[LabPanel]))
            if model is Measurement:
                # Measurements have no private marker or parent dependencies. One bulk
                # SHARE query fences their bounded metadata without N per-row round trips.
                metadata_rows = (await session.execute(query.with_for_update(read=True))).all()
            else:
                metadata_rows = (await session.execute(query)).all()
                refs.update(SourceRef(model.__tablename__, rid, mid) for rid, mid in metadata_rows)
            ids = {rid for rid, _ in metadata_rows}
            locked_ids.setdefault(model, set()).update(ids)
            candidate_queries.append((section, query.where(model.id.in_(ids))))
    if not await sources_eligible(
        session,
        family_id=family_id,
        sources=tuple(refs),
        member_ids=frozenset(
            {member_id, *(ref.member_id for ref in refs if ref.member_id is not None)}
        ),
        purpose=EgressPurpose.COPY_OF_RECORD,
        check_scan=False,
    ):
        raise link_unavailable()
    # Re-evaluate the permitted cohort after the locks; a privacy transition while
    # waiting can leave no encrypted input even though discovery found candidates.
    # Pin every recheck and capped read to discovered IDs: never promote an unlocked row.
    for section, query in candidate_queries:
        if section != "documents" and await session.scalar(query.limit(1)) is not None:
            encrypted_input = True
    if "measurements" in want or "triggers" in want:
        window_from = datetime.datetime.combine(
            today - datetime.timedelta(days=window_days or 90),
            datetime.time.min,
            tzinfo=datetime.UTC,
        )
        metadata_start = min(
            ([trigger_from] if "triggers" in want else [])
            + ([window_from] if "measurements" in want else [])
        )
        chunks = await session.scalars(
            select(MeasurementChunk.id)
            .where(
                MeasurementChunk.family_id == family_id,
                MeasurementChunk.member_id == member_id,
                MeasurementChunk.end_at >= metadata_start,
                MeasurementChunk.start_at <= as_of,
            )
            .with_for_update(read=True)
        )
        encrypted_input |= bool(list(chunks))
    if collecting():
        # A device-sealed copy records what it was built from (ADR-0061): every rendered
        # row, and each charted measurement series (never one entry per reading).
        note_refs(refs)
        if "measurements" in want or "triggers" in want:
            series_start = min(trigger_from, window_from) if "triggers" in want else window_from
            series_query: Any
            for series_query in (
                select(Measurement.metric_type, Measurement.custom_metric).where(
                    Measurement.family_id == family_id,
                    Measurement.member_id == member_id,
                    Measurement.measured_at >= series_start,
                    Measurement.measured_at <= as_of,
                ),
                select(MeasurementChunk.metric_type, MeasurementChunk.custom_metric).where(
                    MeasurementChunk.family_id == family_id,
                    MeasurementChunk.member_id == member_id,
                    MeasurementChunk.end_at >= series_start,
                    MeasurementChunk.start_at <= as_of,
                ),
            ):
                series_rows = (await session.execute(series_query.distinct())).all()
                note_series(
                    (member_id, str(getattr(metric, "value", metric)), custom)
                    for metric, custom in series_rows
                )
    # Documents linked to the scoped conditions (via RecordDocumentLink).
    allowed_doc_ids: set[uuid.UUID] = set()
    if cond_ids:
        allowed_doc_ids = {
            did
            for (did,) in (
                await session.execute(
                    select(RecordDocumentLink.document_id).where(
                        RecordDocumentLink.record_id.in_(cond_ids),
                        RecordDocumentLink.family_id == family_id,
                    )
                )
            ).all()
        }

    records: list[ReportRecordItem] = []
    measurement_excluded = 0
    measurement_unavailable = None
    measurements: list[ReportMeasurementItem] = []
    measurement_summaries = []
    labs: list[ReportLabPanelItem] = []
    immunizations: list[ReportImmunizationItem] = []
    supplements: list[ReportSupplementItem] = []
    treatments: list[ReportTreatmentItem] = []
    lifestyle: ReportLifestyle | None = None
    nutrition: list[ReportNutritionDay] = []
    nutrition_note = ""
    exercise: list[ReportWorkoutItem] = []
    sleep: ReportSleepSummary | None = None
    assessments: list[ReportAssessmentItem] = []
    documents: list[ReportDocumentItem] = []
    hereditary = []
    cycle: ReportCycleSummary | None = None
    triggers: list[ReportTriggerPack] = []
    today = as_of.date()
    measurement_window = (
        measurement_report_window(window_days, measurement_tz, as_of)
        if "measurements" in want
        else None
    )

    # Tier-2 (exclude_from_processing) records/documents are filtered out of EVERY normal
    # report. The ONLY exception is a break-glass release whose grant explicitly opted
    # in (include_tier2) — see app/models/breakglass.py. `_original_filter` retains
    # family/subject checks in that audited, owner-authorised case.
    def _original_filter(kind: str) -> ColumnElement[bool]:
        return source_predicate(
            kind,
            family_id=family_id,
            check_scan=False,
            purpose=(EgressPurpose.COPY_OF_RECORD if include_tier2 else EgressPurpose.PUBLIC_SHARE),
        )

    drows: list[Document] = []
    if "documents" in want:
        drows = list(
            (
                await session.execute(
                    select(Document)
                    .where(
                        Document.family_id == family_id,
                        Document.member_id == member_id,
                        _original_filter("documents"),
                        Document.scan_status != ScanStatus.blocked,
                        *([Document.id.in_(allowed_doc_ids)] if cond_ids else []),
                    )
                    # A full order: the review digest covers this list, and a study's slices all
                    # share one date.
                    .order_by(
                        Document.document_date.desc().nullslast(), Document.created_at, Document.id
                    )
                )
            ).scalars()
        )
    needs_cipher = (
        encrypted_input
        or bool(member.display_name_ciphertext)
        or any(bool(d.filename_ciphertext) for d in drows)
    )

    if needs_cipher:
        async with open_family_cipher(session, family_id, principal, reason=reason) as cipher:
            hydrate_member_names_with_cipher(cipher, member)
            if "documents" in want and drows:
                hydrated_docs: list[Document] = []
                for d in drows:
                    try:
                        hydrate_document_names_with_cipher(cipher, d)
                    except PrivateSlotUnavailableError:
                        if cipher._dk_private is None:
                            continue
                        raise
                    except Exception:  # noqa: BLE001, S112 — best-effort; never 500 the report
                        continue
                    hydrated_docs.append(d)
                drows = hydrated_docs
            if "records" in want:
                rows = list(
                    (
                        await session.execute(
                            select(MedicalRecord)
                            .where(
                                MedicalRecord.family_id == family_id,
                                MedicalRecord.member_id == member_id,
                                # Tier-2 (exclude_from_processing) records must never leave
                                # through a report — except an opted-in break-glass release
                                # (see _original_filter above).
                                _original_filter("medical_records"),
                                # Condition-scoped report → only the chosen condition records.
                                *([MedicalRecord.id.in_(cond_ids)] if cond_ids else []),
                            )
                            .order_by(MedicalRecord.occurred_on.desc().nullslast())
                        )
                    ).scalars()
                )
                for r in rows:
                    # Decrypt type-specific detail (allergy reaction/severity, medication
                    # dose/route/frequency/prescriber) so the report shows more than a title.
                    details = None
                    if r.details_ciphertext:
                        try:
                            details = json.loads(
                                cipher.decrypt_str(
                                    r.details_ciphertext,
                                    context=r.aad_context("details_ciphertext"),
                                )
                            )
                        except Exception:  # noqa: BLE001 — best-effort; never 500 the whole report
                            details = None
                    try:
                        records.append(
                            ReportRecordItem(
                                record_type=r.record_type.value,
                                title=cipher.decrypt_str(
                                    r.title_ciphertext, context=r.aad_context("title_ciphertext")
                                ),
                                body=(
                                    cipher.decrypt_str(
                                        r.body_ciphertext, context=r.aad_context("body_ciphertext")
                                    )
                                    if r.body_ciphertext
                                    else None
                                ),
                                **record_date_fields(record_date_state(r)),
                                is_hereditary=r.is_hereditary,
                                details=details if isinstance(details, dict) else None,
                            )
                        )
                    except Exception:  # noqa: BLE001, S112 — one bad row must not 500 the report
                        continue

            if measurement_window is not None:
                # Interpret the complete window once, then thin only its drawing projection.
                try:
                    batch = await summarise_with_cipher(
                        session,
                        family_id=family_id,
                        member_id=member_id,
                        metric_type=None,
                        custom_metric=None,
                        cipher=cipher,
                        window=measurement_window,
                        generated_at=as_of,
                    )
                except MeasurementSummaryTooLarge:
                    measurement_unavailable = "too_much_data"
                else:
                    merged = batch.readings
                    measurement_summaries = [summary_for_egress(s) for s in batch.summaries]
                    measurement_excluded = sum(
                        measurement_computation(m, v) is None for m, v in merged.items
                    )
                    if merged.items and measurement_excluded == len(merged.items):
                        measurement_unavailable = "no_convertible_values"
                    # Excluded observations stay out of the drawing rows (they are counted above);
                    # the downsampler itself now passes them through for the measurement list.
                    # Steps and calories another source already supplies that day are listed but
                    # marked, so the report's chart leaves them out. Each part is thinned on its
                    # own: one source must not push the other's days off the chart.
                    counted, left_out = _by_day_source(
                        merged.items, batch.whole_days, ZoneInfo(measurement_window.tz)
                    )
                    rows_out = [
                        (m, val, in_total)
                        for part, in_total in ((counted, True), (left_out, False))
                        for m, val in _downsample_per_series(part, 200)
                    ]
                    rows_out.sort(key=lambda row: _aware(row[0].measured_at), reverse=True)
                    for m, val, in_total in rows_out:  # newest first
                        # A non-numeric / absent reading value must never 500 the whole report.
                        if val.value is None:
                            continue
                        measurements.append(
                            ReportMeasurementItem(
                                metric_type=m.metric_type.value
                                if hasattr(m.metric_type, "value")
                                else str(m.metric_type),
                                custom_metric=m.custom_metric,
                                unit=m.unit,
                                measured_at=m.measured_at,
                                original_unit=m.original_unit,
                                canonical_value=val.canonical_value,
                                canonical_value2=val.canonical_value2,
                                canonical_unit=val.canonical_unit,
                                canonical_status=val.canonical_status,
                                canonical_version=val.canonical_version,
                                value=val.value,
                                value2=val.value2,
                                counted_in_day_total=in_total,
                            )
                        )

            if "records" in want and not cond_ids:
                # Structured vaccine doses (the Immunisations register) join the report's
                # Immunisations block alongside record_type=immunization records. Rides the
                # records section; skipped on condition-scoped links (doses can't be
                # narrowed to a condition — same over-share rule as measurements/labs).
                for imm in (
                    await session.execute(
                        select(Immunization)
                        .where(
                            Immunization.family_id == family_id,
                            Immunization.member_id == member_id,
                            source_predicate("immunizations", family_id=family_id),
                        )
                        .order_by(Immunization.given_on.desc().nullslast())
                    )
                ).scalars():
                    prov = lot = None
                    if imm.payload_ciphertext:
                        try:
                            # Also puts back the real code a self-keyed family's column blinds.
                            ip = decrypt_immunization(cipher, imm)
                            prov, lot = ip.get("provider"), ip.get("lot")
                        except Exception:  # noqa: BLE001, S110 — best-effort
                            pass
                    if is_blinded(imm.vaccine_code):
                        continue  # no readable code: a blind index means nothing to a reader
                    immunizations.append(
                        ReportImmunizationItem(
                            vaccine_code=imm.vaccine_code,
                            dose_number=imm.dose_number,
                            given_on=imm.given_on,
                            provider=prov,
                            lot=lot,
                        )
                    )

            if "labs" in want:
                l_start = today - datetime.timedelta(days=window_days or LABS_WINDOW)
                panels = list(
                    (
                        await session.execute(
                            select(LabPanel)
                            .where(
                                LabPanel.family_id == family_id,
                                LabPanel.member_id == member_id,
                                LabPanel.id.in_(locked_ids[LabPanel]),
                                source_predicate("lab_panels", family_id=family_id),
                                # "Keep private" holds on every egress (SECURITY.md invariant 1).
                                LabPanel.exclude_from_processing.is_(False),
                                LabPanel.collected_on >= l_start,
                            )
                            .order_by(LabPanel.collected_on.desc())
                            .limit(LABS_MAX_PANELS)
                        )
                    ).scalars()
                )
                # Bulk-load every panel's results in ONE query (the workout section below already
                # does this), not one query per panel — a patient with years of monthly panels
                # otherwise fires hundreds of round-trips per report render.
                results_by_panel: dict[uuid.UUID, list[LabResult]] = {}
                if panels:
                    all_results = (
                        await session.execute(
                            select(LabResult).where(
                                LabResult.panel_id.in_([p.id for p in panels]),
                                LabResult.id.in_(locked_ids[LabResult]),
                                source_predicate("lab_results", family_id=family_id),
                            )
                        )
                    ).scalars()
                    for res in all_results:
                        results_by_panel.setdefault(res.panel_id, []).append(res)
                for p in panels:
                    try:
                        content = decrypt_panel(cipher, p)
                        results = results_by_panel.get(p.id, [])
                        ritems = []
                        for res in results:
                            data = decrypt_result(cipher, res)
                            ritems.append(
                                ReportLabResultItem(
                                    analyte=res.analyte,
                                    value=data.get("value"),
                                    value_text=data.get("value_text"),
                                    unit=data.get("unit"),
                                    ref_low=data.get("ref_low"),
                                    ref_high=data.get("ref_high"),
                                    ref_source=stored_ref_source(data),
                                    # Derived on read like every other lab surface, so a
                                    # clinician's report can't show a REACTIVE serology as
                                    # "normal" off a stale write-time flag.
                                    flag=resolve_flag(data, res.analyte).value,
                                )
                            )
                        labs.append(
                            ReportLabPanelItem(
                                panel_type=p.panel_type,
                                panel_name=content.panel_name,
                                collected_on=p.collected_on,
                                fasting=p.fasting,
                                results=ritems,
                            )
                        )
                    except Exception:  # noqa: BLE001, S112 — one bad panel must not 500 the report
                        continue

            if "treatments" in want:
                treatments = await collect_treatments(
                    session, family_id=family_id, member_id=member_id, cipher=cipher, today=today
                )

            if "supplements" in want:
                srows = list(
                    (
                        await session.execute(
                            select(Supplement).where(
                                Supplement.family_id == family_id,
                                Supplement.member_id == member_id,
                                source_predicate("supplements", family_id=family_id),
                                Supplement.active.is_(True),
                                # Private medications never leave in a report.
                                Supplement.exclude_from_processing.is_(False),
                            )
                        )
                    ).scalars()
                )
                for s in srows:
                    try:
                        p = decrypt_payload(cipher, s)
                        # dose is stored numeric in the payload — coerce to clean text for the
                        # report (a number here used to raise a ValidationError and 500 the whole
                        # report; show "1000" not "1000.0" for whole numbers).
                        raw_dose = p.get("dose")
                        if isinstance(raw_dose, float) and raw_dose.is_integer():
                            dose_text: str | None = str(int(raw_dose))
                        elif raw_dose is None:
                            dose_text = None
                        else:
                            dose_text = str(raw_dose)
                        supplements.append(
                            ReportSupplementItem(
                                # `or` (not a default) so a present-but-null name can't violate
                                # the required str field.
                                name=p.get("name") or "Supplement",
                                brand=p.get("brand"),
                                dose=dose_text,
                                dose_unit=p.get("dose_unit"),
                                form=p.get("form"),
                                # The readable schedule ("Mon, Wed, Fri · 08:00"): every client
                                # renders an unknown frequency value as-is.
                                frequency=describe_schedule(effective_schedule(s)),
                                intake_timing=p.get("intake_timing")
                                or ("with_food" if p.get("with_food") else None),
                                kind=s.kind,
                                route=p.get("route"),
                                prescriber=p.get("prescriber"),
                            )
                        )
                    except Exception:  # noqa: BLE001, S112 — one bad row must not 500 the report
                        continue

            if "lifestyle" in want:
                sh = (
                    await session.execute(
                        select(SocialHistory).where(
                            SocialHistory.family_id == family_id,
                            SocialHistory.member_id == member_id,
                            source_predicate("social_histories", family_id=family_id),
                        )
                    )
                ).scalar_one_or_none()
                if sh is not None and sh.payload_ciphertext:
                    try:
                        sp = json.loads(
                            cipher.decrypt_str(
                                sh.payload_ciphertext, context=sh.aad_context("payload_ciphertext")
                            )
                        )
                    except Exception:  # noqa: BLE001 — best-effort; never 500 the report
                        sp = None
                    if sp:
                        quit_iso = sp.get("smoking_quit_date")
                        quit_date = None
                        smoke_free = None
                        if quit_iso:
                            try:
                                quit_date = datetime.date.fromisoformat(quit_iso)
                                smoke_free = max(0, (today - quit_date).days)
                            except ValueError:
                                quit_date = None
                        # Smoking + alcohol STATUS only. The drug-use fields and all
                        # free-text notes are DELIBERATELY never included in any report
                        # egress — the most sensitive data in the product stays in-app.
                        lifestyle = ReportLifestyle(
                            smoking_status=sp.get("smoking_status"),
                            smoking_quit_date=quit_date,
                            smoke_free_days=smoke_free,
                            cigarettes_per_day=sp.get("cigarettes_per_day"),
                            smoking_years=sp.get("smoking_years"),
                            alcohol_units_per_week=sp.get("alcohol_units_per_week"),
                        )

            if "nutrition" in want:
                n_start = today - datetime.timedelta(days=window_days or NUTRITION_WINDOW)
                frows = list(
                    (
                        await session.execute(
                            select(FoodEntry)
                            .where(
                                FoodEntry.family_id == family_id,
                                FoodEntry.member_id == member_id,
                                source_predicate("food_entries", family_id=family_id),
                                FoodEntry.logged_on >= n_start,
                            )
                            .order_by(
                                FoodEntry.logged_on.desc(), FoodEntry.meal, FoodEntry.position
                            )
                        )
                    ).scalars()
                )
                days: dict[datetime.date, ReportNutritionDay] = {}
                # Unrounded FOOD micronutrient totals per day, and the days whose
                # diary could not be fully read (never reported as a complete zero).
                micro_totals: dict[datetime.date, dict[str, float]] = {}
                incomplete_days: set[datetime.date] = set()
                for fe in frows:
                    try:
                        p = decrypt_food(cipher, fe)
                    except Exception:  # noqa: BLE001, S112 — best-effort; never 500 the report
                        incomplete_days.add(fe.logged_on)
                        continue
                    day = days.setdefault(fe.logged_on, ReportNutritionDay(day=fe.logged_on))
                    # The diary payload nests the (already amount-scaled) nutrients dict.
                    nut = p.get("nutrients") or {}
                    totals = micro_totals.setdefault(fe.logged_on, {})
                    for key in MICRONUTRIENT_KEYS:
                        v = nut.get(key)
                        if v is None or v == 0:
                            continue
                        if (
                            isinstance(v, bool)
                            or not isinstance(v, int | float)
                            or not (math.isfinite(v) and v > 0)
                        ):
                            incomplete_days.add(fe.logged_on)
                            continue
                        totals[key] = totals.get(key, 0.0) + float(v)
                    source = (
                        fe.source
                        if isinstance(fe.source, FoodEntrySource)
                        else (FoodEntrySource(str(fe.source)))
                    )
                    day.entries.append(
                        ReportFoodItem(
                            meal=fe.meal.value if hasattr(fe.meal, "value") else str(fe.meal),
                            name=p.get("name") or "Food",
                            calories=nut.get("calories"),
                            protein_g=nut.get("protein_g"),
                            carbs_g=nut.get("carbs_g"),
                            fat_g=nut.get("fat_g"),
                            source=source,
                            estimated=source in _ESTIMATED_SOURCES,
                        )
                    )

                def _day_total(day: ReportNutritionDay, attr: str) -> float | None:
                    vals = [v for e in day.entries if (v := getattr(e, attr)) is not None]
                    return round(sum(vals), 1) if vals else None

                for day in days.values():
                    day.total_calories = _day_total(day, "calories")
                    day.total_protein_g = _day_total(day, "protein_g")
                    day.total_carbs_g = _day_total(day, "carbs_g")
                    day.total_fat_g = _day_total(day, "fat_g")
                    # Weighted by calories, not by row count: one estimated main course matters
                    # more to a day's total than three logged-exactly condiments.
                    day_kcal = sum(e.calories or 0 for e in day.entries)
                    est_kcal = sum(e.calories or 0 for e in day.entries if e.estimated)
                    day.estimated_share = round(est_kcal / day_kcal, 3) if day_kcal else 0.0
                    day.nutrient_interpretation = FoodNutrientInterpretationOut.model_validate(
                        food_interpretation(
                            {day.day: micro_totals.get(day.day, {})},
                            keys=MICRONUTRIENT_KEYS,
                            complete=day.day not in incomplete_days,
                        )
                    )
                nutrition = [days[d] for d in sorted(days, reverse=True)]
                if any(e.estimated for d in nutrition for e in d.entries):
                    nutrition_note = NUTRITION_ESTIMATE_NOTE

            if "exercise" in want:
                e_start = today - datetime.timedelta(days=window_days or EXERCISE_WINDOW)
                wrows = list(
                    (
                        await session.execute(
                            select(WorkoutSession)
                            .where(
                                WorkoutSession.family_id == family_id,
                                WorkoutSession.member_id == member_id,
                                WorkoutSession.id.in_(locked_ids[WorkoutSession]),
                                source_predicate("workout_sessions", family_id=family_id),
                                WorkoutSession.performed_on >= e_start,
                            )
                            .order_by(WorkoutSession.performed_on.desc(), WorkoutSession.position)
                            .limit(EXERCISE_MAX_SESSIONS)
                        )
                    ).scalars()
                )
                # Bulk-load the hierarchy (two queries, not N+1 per session).
                ex_rows: list[WorkoutExercise] = []
                if wrows:
                    ex_rows = list(
                        (
                            await session.execute(
                                select(WorkoutExercise)
                                .where(WorkoutExercise.session_id.in_([w.id for w in wrows]))
                                .order_by(WorkoutExercise.position)
                            )
                        ).scalars()
                    )
                sets_by_ex: dict[uuid.UUID, list[WorkoutSet]] = {}
                if ex_rows:
                    for st in (
                        await session.execute(
                            select(WorkoutSet)
                            .where(WorkoutSet.exercise_id.in_([e.id for e in ex_rows]))
                            .order_by(WorkoutSet.position)
                        )
                    ).scalars():
                        sets_by_ex.setdefault(st.exercise_id, []).append(st)
                ex_by_session: dict[uuid.UUID, list[WorkoutExercise]] = {}
                for ex in ex_rows:
                    ex_by_session.setdefault(ex.session_id, []).append(ex)

                for ws in wrows:
                    title: str | None = None
                    smeta: dict[str, Any] = {}
                    if ws.payload_ciphertext:
                        try:
                            smeta = json.loads(
                                cipher.decrypt_str(
                                    ws.payload_ciphertext,
                                    context=ws.aad_context("payload_ciphertext"),
                                )
                            )
                            title = smeta.get("title")
                        except Exception:  # noqa: BLE001 — best-effort
                            smeta = {}
                            title = None
                    set_secs = 0.0
                    set_distance = 0.0
                    items: list[ReportWorkoutExerciseItem] = []
                    for ex in ex_by_session.get(ws.id, []):
                        name = "Exercise"
                        if ex.payload_ciphertext:
                            try:
                                name = (
                                    json.loads(
                                        cipher.decrypt_str(
                                            ex.payload_ciphertext,
                                            context=ex.aad_context("payload_ciphertext"),
                                        )
                                    ).get("name")
                                    or name
                                )
                            except Exception:  # noqa: BLE001, S110 — best-effort
                                pass
                        lines: list[str] = []
                        for st in sets_by_ex.get(ex.id, []):
                            if not st.completed or not st.payload_ciphertext:
                                continue
                            try:
                                sp = json.loads(
                                    cipher.decrypt_str(
                                        st.payload_ciphertext,
                                        context=st.aad_context("payload_ciphertext"),
                                    )
                                )
                            except Exception:  # noqa: BLE001, S112 — best-effort
                                continue
                            line = _set_line(sp)
                            if line:
                                lines.append(line)
                            seconds = _finite_number(sp.get("duration_seconds"))
                            if seconds is not None and seconds > 0:
                                set_secs += seconds
                            distance = _finite_number(sp.get("distance_m"))
                            if distance is not None and distance > 0:
                                set_distance += distance
                        items.append(ReportWorkoutExerciseItem(name=name, sets=lines))
                    duration = session_duration_seconds(
                        moving_seconds=ws.moving_seconds,
                        source=ws.source,
                        started_at=ws.started_at,
                        ended_at=ws.ended_at,
                        duration_min=smeta.get("duration_min"),
                        completed_set_seconds=set_secs,
                    )
                    # TWIN: web sessionDistanceM — completed set distances, else route summary.
                    distance_m = set_distance if set_distance > 0 else ws.total_distance_m
                    exercise.append(
                        ReportWorkoutItem(
                            performed_on=ws.performed_on,
                            activity_type=ws.activity_type,
                            title=title,
                            duration_seconds=duration,
                            # Compatibility only: installed clients still decode integer minutes.
                            duration_minutes=(
                                math.floor(duration / 60 + 0.5) if duration is not None else None
                            ),
                            distance_km=distance_m / 1000 if distance_m else None,
                            exercises=items,
                        )
                    )

            if "sleep" in want:
                s_start = today - datetime.timedelta(days=window_days or SLEEP_WINDOW)
                nights: list[ReportSleepNight] = []
                durs: list[float] = []
                in_bed: list[float] = []
                eligible_days: set[datetime.date] = set()
                timed_days: set[datetime.date] = set()
                quals: list[int] = []
                for se in (
                    await session.execute(
                        select(SleepEntry)
                        .where(
                            SleepEntry.family_id == family_id,
                            SleepEntry.member_id == member_id,
                            source_predicate("sleep_entries", family_id=family_id),
                            SleepEntry.night_of >= s_start,
                        )
                        .order_by(SleepEntry.night_of.desc())
                    )
                ).scalars():
                    try:
                        p = sleep_payload_for_read(decrypt_sleep(cipher, se))
                    except Exception:  # noqa: BLE001, S112 — best-effort
                        continue
                    d, q = p.get("duration_min"), p.get("quality")
                    nights.append(
                        ReportSleepNight(
                            night_of=se.night_of,
                            duration_min=d,
                            duration_basis=p["duration_basis"],
                            in_bed_min=p["in_bed_min"],
                            legacy_duration_min=p.get("legacy_duration_min"),
                            quality=q,
                            awakenings=p.get("awakenings"),
                        )
                    )
                    eligible = eligible_asleep_minutes(p)
                    if eligible is not None:
                        durs.append(eligible)
                        eligible_days.add(se.night_of)
                    if p["in_bed_min"] is not None:
                        in_bed.append(p["in_bed_min"])
                        timed_days.add(se.night_of)
                    if q is not None:
                        quals.append(int(q))
                if nights:
                    sleep = ReportSleepSummary(
                        nights_logged=len({n.night_of for n in nights}),
                        eligible_nights=len(eligible_days),
                        avg_in_bed_min=(
                            _round_half_away(sum(in_bed) / len(in_bed)) if in_bed else None
                        ),
                        in_bed_nights=len(timed_days),
                        avg_duration_min=(
                            _round_half_away(sum(durs) / len(durs)) if durs else None
                        ),
                        avg_quality=(
                            _round_half_away(sum(quals) / len(quals), 1) if quals else None
                        ),
                        nights=nights[:SLEEP_MAX_NIGHTS],
                    )

            if "assessments" in want:
                for a in (
                    await session.execute(
                        select(Assessment)
                        .where(
                            Assessment.family_id == family_id,
                            Assessment.member_id == member_id,
                            Assessment.id.in_(locked_ids[Assessment]),
                            source_predicate("assessments", family_id=family_id),
                        )
                        .order_by(Assessment.taken_on.desc())
                        .limit(ASSESSMENTS_MAX)
                    )
                ).scalars():
                    try:
                        data = json.loads(
                            cipher.decrypt_str(
                                a.payload_ciphertext, context=a.aad_context("payload_ciphertext")
                            )
                        )
                    except Exception:  # noqa: BLE001, S112 — best-effort
                        continue
                    q_key = assessment_service.stored_questionnaire_key(a, data)
                    q = qcatalog.get(q_key)
                    # The ESCALATED severity, resolved through the one shared reader — a take
                    # written before item flags existed must not read "none" to a clinician
                    # while the app itself shows "high".
                    severity, _band, _flags = assessment_service.resolve_stored(q_key, data)
                    assessments.append(
                        ReportAssessmentItem(
                            questionnaire_key=q_key,
                            label=q.name if q else q_key,
                            taken_on=a.taken_on,
                            score=int(data.get("score", 0)),
                            max_score=int(data.get("max_score", 0)),
                            severity=severity,
                            interpretation=data.get("interpretation"),
                        )
                    )

            if "hereditary" in want:
                # Drop relative names on this egress — a third party never consented to a
                # clinician seeing their name, and it adds nothing clinically (relationship +
                # condition + onset is what matters).
                hereditary = await compute_hereditary_risk(
                    session, family_id, member_id, cipher, include_relative_names=False
                )

            if "cycle" in want:
                # Bounded by the report's own window like its neighbours, and Tier-2 filtered: a day
                # the user marked "Keep private" never reaches a clinician link.
                c_start = today - datetime.timedelta(days=window_days or CYCLE_WINDOW)
                crows = list(
                    (
                        await session.execute(
                            select(CycleLog).where(
                                CycleLog.family_id == family_id,
                                CycleLog.member_id == member_id,
                                source_predicate("cycle_logs", family_id=family_id),
                                CycleLog.logged_on >= c_start,
                                CycleLog.exclude_from_processing.is_(False),
                            )
                        )
                    ).scalars()
                )
                cycle = _cycle_summary(cipher, crows)

            if "triggers" in want:
                # Whole-history (like hereditary/measurements): decrypt the person's episodes once
                # to learn which attack kinds they log, then run each condition pack whose symptom
                # kinds intersect — including locked packs, so the clinician sees "N more attacks
                # to unlock". The engine (compute_triggers) owns the same open cipher.
                kinds: set[str] = set()
                for ep in (
                    await session.execute(
                        select(Episode).where(
                            Episode.family_id == family_id,
                            Episode.member_id == member_id,
                            source_predicate("episodes", family_id=family_id),
                        )
                    )
                ).scalars():
                    try:
                        payload = json.loads(
                            cipher.decrypt_str(
                                ep.payload_ciphertext, context=ep.aad_context("payload_ciphertext")
                            )
                        )
                    except Exception:  # noqa: BLE001, S112 — best-effort; never 500 the whole report
                        continue
                    kind = payload.get("kind")
                    if kind:
                        kinds.add(kind)
                for pack in CATALOG.values():
                    if not (set(pack.symptom_kinds) & kinds):
                        continue
                    result = await compute_triggers(
                        session,
                        family_id,
                        member_id,
                        cipher,
                        pack,
                        start=trigger_start,
                        end=trigger_end,
                        exclude_private=True,
                        zone=trigger_zone,
                    )
                    triggers.append(
                        ReportTriggerPack(
                            pack=pack.key,
                            label=pack.label,
                            status=result["status"],
                            mode=result.get("mode", "case_crossover"),
                            attacks_logged=result["attacks_logged"],
                            attacks_needed=result["attacks_needed"],
                            window_days=result["window_days"],
                            disclaimer=pack.disclaimer,
                            change_label=result.get("change_label"),
                            findings=[
                                ReportTriggerFinding(
                                    feature=f["feature"],
                                    label=f["label"],
                                    tier=f["tier"],
                                    odds_ratio=f.get("odds_ratio"),
                                    ci_low=f.get("ci_low"),
                                    ci_high=f.get("ci_high"),
                                    direction=f.get("direction", ""),
                                    before=f.get("before"),
                                    after=f.get("after"),
                                    delta=f.get("delta"),
                                )
                                for f in result["findings"]
                                # A cycle-derived finding ("Menstruation", with an odds ratio) is
                                # menstrual-cycle data arriving by a second door. Deselecting the
                                # cycle section has to close that door too, or the opt-in is a
                                # fiction.
                                if "cycle" in want or f["feature"] not in _CYCLE_TRIGGER_FEATURES
                            ],
                        )
                    )

    # Documents: Tier-0 metadata only — no file bytes leave through a report.
    if "documents" in want:
        # A condition-scoped report lists only the files linked to the condition, each by its own
        # name: one linked file must not bring in the name of the whole study.
        collections: dict[uuid.UUID, DocumentCollection] = {}
        if not cond_ids:
            collections = {
                c.id: c
                for c in (
                    await session.execute(
                        select(DocumentCollection).where(
                            DocumentCollection.family_id == family_id,
                            DocumentCollection.member_id == member_id,
                            DocumentCollection.id.in_({d.collection_id for d in drows}),
                            DocumentCollection.document_type == DocumentType.imaging,
                            # A study holding anything private, or whose private file an import
                            # left behind, keeps its name out of the report; its other files are
                            # then listed one by one.
                            _original_filter("document_collections"),
                        )
                    )
                ).scalars()
            }
        # Each study line with its name and file count.
        studies: dict[
            tuple[uuid.UUID, datetime.date | None], tuple[ReportDocumentItem, str, int]
        ] = {}
        for d in drows:
            # One line per scan study, not one per image slice. A written report filed with the
            # scan, an image the person named, images dated differently and every other folder's
            # files stay apart. The line counts its files, so none is folded in unseen. TWIN: the
            # offline viewer's `documentsOf` (viewer/src/data/report.ts).
            study = (
                collections.get(d.collection_id)
                if d.collection_id
                and d.document_type == DocumentType.imaging
                and _is_scan_image(d.content_type, d.filename)
                and not d.display_name
                else None
            )
            if study is not None and (study.id, d.document_date) in studies:
                line, name, count = studies[study.id, d.document_date]
                line.size_bytes += d.size_bytes
                line.display_name = f"{name} ({count + 1} files)"
                studies[study.id, d.document_date] = (line, name, count + 1)
                continue
            item = ReportDocumentItem(
                filename=d.filename,
                display_name=study.name if study else d.display_name,
                document_type=d.document_type.value,
                document_date=d.document_date,
                size_bytes=d.size_bytes,
            )
            documents.append(item)
            if study is not None:
                studies[study.id, d.document_date] = (item, study.name, 1)
        if studies:
            # A sealed copy prints these names, so it goes when a study does.
            note_refs(SourceRef("document_collections", sid, member_id) for sid, _ in studies)

    profile = None
    if "profile" in want:
        profile = ReportProfile(
            name=member.display_name,
            sex=member.sex.value if member.sex else None,
            birth_year=member.birth_year,
            is_deceased=member.is_deceased,
            deceased_on=member.deceased_on,
            deceased_on_approximate=member.deceased_on_approximate,
            blood_type=member.blood_type,
        )

    return ReportOut(
        member_name=member.display_name,
        generated_at=as_of,
        expires_at=expires_at or as_of,
        sections=sections,
        window_days=window_days,
        measurement_window=(
            MeasurementWindowOut(
                start=measurement_window.start,
                end_exclusive=measurement_window.end_exclusive,
                tz=measurement_window.tz,
                assumed_utc=measurement_window.assumed_utc,
            )
            if measurement_window is not None
            else None
        ),
        profile=profile,
        records=records,
        measurements=measurements,
        measurement_summaries=measurement_summaries,
        measurement_excluded_unconvertible=measurement_excluded,
        measurement_unavailable_reason=measurement_unavailable,
        adult_bmi_bands=not (
            any(m.metric_type == "bmi" for m in measurements)
            and is_known_minor(member, measurement_tz, as_of)
        ),
        labs=labs,
        immunizations=immunizations,
        hereditary=hereditary,
        supplements=supplements,
        treatments=treatments,
        lifestyle=lifestyle,
        nutrition=nutrition,
        nutrition_note=nutrition_note,
        exercise=exercise,
        sleep=sleep,
        assessments=assessments,
        documents=documents,
        cycle=cycle,
        triggers=triggers,
    )


def _finite_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def session_duration_seconds(
    *,
    moving_seconds: int | None,
    source: str,
    started_at: datetime.datetime | None,
    ended_at: datetime.datetime | None,
    duration_min: Any,
    completed_set_seconds: float,
) -> float | None:
    """TWIN: web workouts.ts / Android ExerciseScreen.kt / iOS ExerciseCards.swift.

    Keep exact seconds and distinguish an absent duration from a supplied moving zero.
    The minutes-to-seconds conversion is normalised to whole milliseconds.
    """
    moving = _finite_number(moving_seconds)
    if moving is not None and moving >= 0:
        return moving
    minutes = _finite_number(duration_min)
    milliseconds = _finite_number(minutes * 60000) if minutes is not None and minutes >= 0 else None
    explicit = math.floor(milliseconds + 0.5) / 1000 if milliseconds is not None else None
    if source == "strava" and explicit is not None and explicit >= 0:
        return explicit
    if started_at is not None and ended_at is not None:
        # SQLite returns naive UTC; aware inputs must use elapsed instants across DST.
        start = started_at.replace(tzinfo=datetime.UTC) if started_at.tzinfo is None else started_at
        end = ended_at.replace(tzinfo=datetime.UTC) if ended_at.tzinfo is None else ended_at
        # Floor each UTC instant to milliseconds, including instants before the epoch.
        start = start.astimezone(datetime.UTC)
        end = end.astimezone(datetime.UTC)
        start = start.replace(microsecond=start.microsecond // 1000 * 1000)
        end = end.replace(microsecond=end.microsecond // 1000 * 1000)
        span = (end - start).total_seconds()
        if math.isfinite(span) and span > 0:
            return span
    if explicit is not None and explicit > 0:
        return explicit
    sets = _finite_number(completed_set_seconds)
    return sets if sets is not None and sets > 0 else None


def _set_line(p: dict[str, Any]) -> str:
    """One logged set as a compact display-ready line ("60 × 8", "5.20 km · 28:30")."""
    parts: list[str] = []
    weight, reps = p.get("weight"), p.get("reps")
    if weight is not None and reps is not None:
        w = int(weight) if isinstance(weight, float) and weight.is_integer() else weight
        parts.append(f"{w} × {reps}")
    elif reps is not None:
        parts.append(f"× {reps}")
    dist = p.get("distance_m")
    if dist:
        parts.append(f"{dist / 1000:.2f} km")
    dur = _finite_number(p.get("duration_seconds"))
    if dur is not None and dur > 0:
        mm, ss = divmod(int(dur), 60)
        parts.append(f"{mm}:{ss:02d}")
    return " · ".join(parts)


def _cycle_summary(cipher: FamilyCipher, logs: list[CycleLog]) -> ReportCycleSummary | None:
    """Compute a clinician-facing cycle summary from the decrypted daily logs: period starts,
    average cycle/period length, regularity and frequent symptoms. Server-side snapshot (the
    app's own predictions are computed client-side); no flow value leaves except as a stat."""
    if not logs:
        return None
    flow_by_day: dict[datetime.date, str | None] = {}
    symptoms: list[str] = []
    for cl in logs:
        try:
            p = json.loads(
                cipher.decrypt_str(
                    cl.payload_ciphertext, context=cl.aad_context("payload_ciphertext")
                )
            )
        except Exception:  # noqa: BLE001, S112
            continue
        flow_by_day[cl.logged_on] = p.get("flow")
        symptoms.extend(p.get("symptoms") or [])
    bleeding = {d for d, f in flow_by_day.items() if f}
    # Spotting alone is not a period. Ovulation spotting, implantation spotting and
    # breakthrough bleeding each forge a false cycle start, which shortens the average and can
    # flip regularity to "irregular". A start must reach `light`, or open a run that does.
    # Twin of `detectPeriodStarts` in web/src/lib/cycle.ts — keep the rule identical.
    strong = {d for d, f in flow_by_day.items() if f and f != "spotting"}
    starts = sorted(
        d
        for d in bleeding
        if (d - datetime.timedelta(days=1)) not in bleeding
        and (d in strong or (d + datetime.timedelta(days=1)) in strong)
    )

    def _period_len(start: datetime.date) -> int:
        n, cur = 0, start
        while cur in bleeding:
            n, cur = n + 1, cur + datetime.timedelta(days=1)
        return n

    cycle_gaps = [(starts[i] - starts[i - 1]).days for i in range(1, len(starts))]
    period_lens = [n for s in starts if (n := _period_len(s)) > 0]
    avg_cycle = round(sum(cycle_gaps) / len(cycle_gaps)) if cycle_gaps else None
    avg_period = round(sum(period_lens) / len(period_lens)) if period_lens else None
    regularity = None
    if len(cycle_gaps) >= 2:
        regularity = "regular" if (max(cycle_gaps) - min(cycle_gaps)) <= 7 else "irregular"
    return ReportCycleSummary(
        logged_days=len(logs),
        last_period_start=starts[-1] if starts else None,
        avg_cycle_length=avg_cycle,
        avg_period_length=avg_period,
        regularity=regularity,
        recent_period_starts=starts[-6:],
        recent_symptoms=[s for s, _ in Counter(symptoms).most_common(6)],
    )


async def collect_treatments(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    cipher: FamilyCipher | None = None,
    principal: Principal | None = None,
    today: datetime.date | None = None,
) -> list[ReportTreatmentItem]:
    """A person's cycle-based regimens, for the physician report.

    **Tier-2 holds here.** A regimen name is a diagnosis in a word, so a cycle the user
    flagged "Keep private" is filtered in the QUERY — not after decrypting, not by the
    caller — exactly as `Supplement.exclude_from_processing` is above. This filter was
    written in the same unit of work as the section itself; adding the egress first and
    the filter later is how these leaks happen.

    Pass an already-open `cipher` to ride the report's single unwrap, or a `principal` to
    open one for a standalone call.
    """
    rows = list(
        (
            await session.execute(
                select(TreatmentCycle)
                .where(
                    TreatmentCycle.family_id == family_id,
                    TreatmentCycle.member_id == member_id,
                    source_predicate("treatment_cycles", family_id=family_id),
                    TreatmentCycle.exclude_from_processing.is_(False),
                )
                .order_by(TreatmentCycle.started_on.desc())
            )
        ).scalars()
    )
    if not rows:
        return []

    on = today or datetime.date.today()

    def _build(c: FamilyCipher) -> list[ReportTreatmentItem]:
        items: list[ReportTreatmentItem] = []
        for row in rows:
            try:
                data = json.loads(
                    c.decrypt_str(
                        row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                    )
                )
            except Exception:  # noqa: BLE001, S112 — one bad row must not 500 the report
                continue
            items.append(
                ReportTreatmentItem(
                    regimen=data.get("regimen") or "Treatment",
                    status=row.status,
                    started_on=row.started_on,
                    cycle_length_days=row.cycle_length_days,
                    cycles_planned=row.cycles_planned,
                    current_cycle=(
                        current_cycle_number(row, on) if row.status == "active" else None
                    ),
                    notes=data.get("notes"),
                )
            )
        return items

    if cipher is not None:
        return _build(cipher)
    if principal is None:
        raise ValueError("collect_treatments needs either an open cipher or a principal")
    async with open_family_cipher(
        session, family_id, principal, reason="read treatments for report"
    ) as opened:
        return _build(opened)
