"""Supplement regimen + intake log service.

The name/dose live in an encrypted Tier-1 payload (decrypted through the audited
boundary); the schedule (the dose-schedule JSON — ``app/services/dose_schedule.py`` — plus
active/dates) is Tier-0 so "due today" and adherence are computable without a key.
Reminders reuse the calendar: optional recurring ``CalendarEvent``s (event_type=supplement)
are created alongside. Logging a dose never completes or advances one — a reminder's doneness
for a day is computed from the doses logged on it (``covered_dose_reminders``), as a
measurement reminder's is from the readings.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
import math
import unicodedata
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from types import SimpleNamespace
from typing import Any, Literal
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidTag
from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import Row, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.audit.log import AUDIT_FIXED_REASON, record_audit
from app.localization import is_valid_timezone
from app.models.audit import AuditAction
from app.models.schedule import CalendarEvent, EventStatus, EventType
from app.models.supplement import (
    INTAKE_STATUSES,
    Supplement,
    SupplementCatalogItem,
    SupplementIntake,
    SupplementSpan,
    SupplementStockEvent,
)
from app.schemas import (
    MEDICATION_CLASS_LABELS,
    SUPPLEMENT_CLASSES,
    AdherenceAvailabilityOut,
    DoseSchedule,
    DoseSlot,
    RegimenDuplicateCandidate,
    RegimenDuplicateReviewDetail,
    SupplementCreate,
    SupplementOut,
    SupplementSpanOut,
    SupplyIn,
    SupplyOut,
)
from app.security.boundary import family_cipher_scope, open_family_cipher
from app.security.envelope import PRIVATE_UNREADABLE, FamilyCipher, PrivateSlotUnavailableError
from app.security.principal import Principal
from app.services.catalogue_budget import (
    LIKE_ESCAPE,
    catalogue_is_short,
    catalogue_statement_budget,
    literal_catalogue_query,
    suggestion_candidate_ids,
)
from app.services.dose_schedule import (
    AVAILABILITY_HORIZON_DAYS,
    adherence_availability,
    derived_frequency,
    effective_schedule,
    expected_doses,
    is_clock_time,
    is_dose_day,
    legacy_schedule,
    local_today,
    reminder_event_specs,
    require_consistent_timing,
    with_anchor,
)
from app.services.dose_schedule import (
    ScheduleLabelTimeConflict as ScheduleLabelTimeConflict,
)
from app.services.schedule import (
    MAX_RECURRENCE_COUNT,
    EventContent,
    create_event,
    next_occurrence_date,
    recurs_from,
)
from app.services.supplement_classify import classify_supplement as classify_supplement
from app.services.supply import (
    apply_supply_settings,
    check_supply,
    clear_supply_alerts,
    count_day_zone,
    supply_by_supplement,
)

_PAYLOAD_KEYS = (
    "name",
    "brand",
    "dose",
    "dose_unit",
    "form",
    "timing",
    "intake_timing",
    "route",  # medication route (oral/topical/injection/…)
    "prescriber",  # medication prescriber
    "source_url",
    "notes",
    "storage",  # optional storage instructions ("Keep refrigerated", etc.)
    "nutrients",  # optional {nutrient_key: amount/day} this supplement provides
    "unii_code",  # FDA UNII substance code (Tier-1: as revealing as the name)
    "unii_display",  # the coded substance's display name
    # Ingredient / medication class (Tier-1: a medication class such as "ssri" or "insulin"
    # is as revealing as a diagnosis, so it never sits in a plaintext column).
    "supplement_class",
)

MEDICATION_REMINDER_TITLE = "Medication reminder"
SUPPLEMENT_REMINDER_TITLE = "Supplement reminder"


def reminder_title(supp: Supplement, name: str) -> str:
    if supp.exclude_from_processing:
        return SUPPLEMENT_REMINDER_TITLE if supp.kind == "supplement" else MEDICATION_REMINDER_TITLE
    return f"Take {name}"


async def repair_private_reminder_title_batch(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    batch_size: int = 200,
    after: uuid.UUID | None = None,
    cipher: FamilyCipher | None = None,
) -> tuple[int, uuid.UUID | None]:
    """Repair one bounded batch without committing; return the count and next cursor.
    ``cipher``: restore's one transaction-local cipher, reused per batch.
    Reads only linked private event titles, never the private regimen payload. Unchanged
    neutral titles retain their ciphertext. Restore owns the enclosing transaction."""
    from app.security.locks import acquire_family_crypto_lock

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    stmt = (
        select(CalendarEvent, Supplement.kind)
        .join(Supplement, CalendarEvent.supplement_id == Supplement.id)
        .where(
            CalendarEvent.family_id == family_id,
            Supplement.family_id == family_id,
            Supplement.exclude_from_processing.is_(True),
        )
        .order_by(CalendarEvent.id)
        .limit(batch_size)
        .execution_options(populate_existing=True)
    )
    if after is not None:
        stmt = stmt.where(CalendarEvent.id > after)
    rows = (await session.execute(stmt)).all()
    if not rows:
        return 0, None
    changed = 0
    async with family_cipher_scope(
        session, family_id, principal, reason="normalize private reminder titles", cipher=cipher
    ) as batch_cipher:
        for event, kind in rows:
            title = SUPPLEMENT_REMINDER_TITLE if kind == "supplement" else MEDICATION_REMINDER_TITLE
            if (
                batch_cipher.decrypt_str(
                    event.title_ciphertext, context=event.aad_context("title_ciphertext")
                )
                != title
            ):
                event.title_ciphertext = batch_cipher.encrypt_str(
                    title, context=event.aad_context("title_ciphertext"), private=True
                )
                changed += 1
    return changed, rows[-1][0].id


_ADHERENCE_WINDOW = 30

#: An adherence figure needs enough history to mean anything. Without these, a medication created
#: two minutes ago reported "100% (30d)" from a denominator of one dose -- and its mirror, 0% on
#: day one, crossed the client's non-adherence threshold (web/src/lib/signals.ts) and set a
#: caregiver tile's worst-case adherence (services/caregiver.py). `_active_days` deliberately does
#: not count the days before the supplement existed, which is precisely what leaves the
#: denominator at 1. Both floors are needed: the days floor catches a four-times-daily regimen on
#: day one, the doses floor catches a weekly one three days in (expected 0.43 -- above zero, so
#: the old `expected <= 0` guard let it through). Since the dose schedule
#: the expected count is the sum of `expected_doses` over the active days, so a weekly
#: regimen now clears the doses floor on its third dose day rather than on day 21.
#: Why 3 and not the cron's 7: the doses floor does the statistical work (a denominator below 3
#: lets one missed dose swing the figure by a third or more), while the days floor exists only to
#: catch high-frequency regimens, which clear 3 expected doses on day one. 7 would leave a daily
#: medication the user is actively logging saying "not enough history yet" for a week.
#: The stricter, nudge-specific `caregiver._DROP_MIN_ACTIVE_DAYS = 7` stays as it is: that one
#: guards an unsolicited push, which warrants more caution than a figure the user asked to see.
_MIN_ACTIVE_DAYS = 3
_MIN_EXPECTED_DOSES = 3.0

# Single-ingredient supplements (Vitamin C, Iron, …) usually carry no explicit per-dose
# `nutrients` map — the user just names them and sets a dose. So when `nutrients` is empty we
# derive the contribution from the name + dose: a "Vitamin C" at 500 mg counts as 500 mg of
# vitamin C in the nutrition micronutrient view. Conservative: only fires for a recognised
# single-nutrient name AND a mass/IU dose unit (never guesses from "1 tablet"), and explicit
# user-entered nutrients always win (this only runs when `nutrients` is empty).
# name substring (lowercased) -> Nutrients key; longer/more-specific aliases first.
_NUTRIENT_ALIASES: tuple[tuple[str, str], ...] = (
    ("vitamin b12", "vitamin_b12_ug"),
    ("cobalamin", "vitamin_b12_ug"),
    ("vitamin d3", "vitamin_d_iu"),
    ("vitamin d2", "vitamin_d_iu"),
    ("vitamin d", "vitamin_d_iu"),
    ("cholecalciferol", "vitamin_d_iu"),
    ("vitamin c", "vitamin_c_mg"),
    ("ascorbic acid", "vitamin_c_mg"),
    ("vitamin a", "vitamin_a_ug"),
    ("folate", "folate_ug"),
    ("folic acid", "folate_ug"),
    ("iron", "iron_mg"),
    ("calcium", "calcium_mg"),
    ("magnesium", "magnesium_mg"),
    ("zinc", "zinc_mg"),
    ("potassium", "potassium_mg"),
    ("sodium", "sodium_mg"),
    ("fibre", "fiber_g"),
    ("fiber", "fiber_g"),
    ("protein", "protein_g"),
)
# A normalised mass dose unit -> micrograms (the base for mass conversion).
_MASS_UG = {"g": 1_000_000.0, "mg": 1000.0, "mcg": 1.0}


def _norm_dose_unit(unit: str | None) -> str:
    u = (unit or "").strip().lower()
    if u in ("mcg", "µg", "ug", "microgram", "micrograms"):
        return "mcg"
    if u in ("mg", "milligram", "milligrams"):
        return "mg"
    if u in ("g", "gram", "grams", "gm"):
        return "g"
    if u in ("iu", "i.u.", "iu.", "international unit", "international units"):
        return "iu"
    return u


def _nutrient_canonical_unit(key: str) -> str:
    for suffix in ("_iu", "_mg", "_ug", "_g"):
        if key.endswith(suffix):
            return suffix[1:]
    return ""


def _dose_to_nutrient_amount(key: str, dose: float, dose_unit: str | None) -> float | None:
    """A dose (`dose` in `dose_unit`) as the amount for nutrient `key`, in the key's canonical
    unit (mg/µg/IU/g). None when the units can't be reconciled (so we don't guess)."""
    canon = _nutrient_canonical_unit(key)
    du = _norm_dose_unit(dose_unit)
    if canon == "iu":
        # Vitamin D: IU stays IU; a mass dose converts via 1 µg = 40 IU (D2/D3 convention).
        if du == "iu":
            return dose
        if du in _MASS_UG:
            return dose * _MASS_UG[du] * 40.0  # -> µg -> IU
        return None
    if canon in ("mg", "ug", "g"):
        if du not in _MASS_UG:
            return None  # e.g. an IU dose for a mass nutrient, or "1 tablet" — don't guess
        micrograms = dose * _MASS_UG[du]
        if canon == "g":
            return micrograms / 1_000_000.0
        if canon == "mg":
            return micrograms / 1000.0
        return micrograms  # µg
    return None


def derive_supplement_nutrients(
    name: str | None, dose: float | None, dose_unit: str | None
) -> dict[str, float]:
    """Best-effort per-dose `nutrients` for a single-ingredient supplement that has none set,
    from its name + dose (e.g. 'Vitamin C' @ 500 mg -> {'vitamin_c_mg': 500.0}). Empty when the
    name isn't a recognised single nutrient or the dose/unit can't be converted."""
    if not name or dose is None:
        return {}
    try:
        dose_val = float(dose)
    except (TypeError, ValueError):
        return {}
    if dose_val <= 0:
        return {}
    low = name.lower()
    key = next((k for alias, k in _NUTRIENT_ALIASES if alias in low), None)
    if key is None:
        return {}
    amount = _dose_to_nutrient_amount(key, dose_val, dose_unit)
    if amount is None or amount <= 0:
        return {}
    return {key: round(amount, 4)}


def _active_bounds(
    supp: Supplement, today: datetime.date, window: int = _ADHERENCE_WINDOW
) -> tuple[datetime.date, datetime.date]:
    """The first and last of the last `window` days the supplement was actually active —
    bounded by started_on/ended_on — so a brand-new supplement isn't penalised for days
    before it existed. Empty when last < first."""
    window_start = today - datetime.timedelta(days=window - 1)
    return max(supp.started_on or window_start, window_start), min(supp.ended_on or today, today)


def _active_days(supp: Supplement, today: datetime.date, window: int = _ADHERENCE_WINDOW) -> int:
    """How many of the last `window` days the supplement was actually active."""
    eff_start, eff_end = _active_bounds(supp, today, window)
    if eff_end < eff_start:
        return 0
    return (eff_end - eff_start).days + 1


def _in_force(supp: Supplement, spans: Sequence[SupplementSpan], day: datetime.date) -> bool:
    """Whether ``day`` is inside a recorded period (a pause between two periods expects nothing;
    an item without period rows has only its dates) and under the current schedule
    (``Supplement.schedule_from``). TWIN: web/src/lib/supplements.ts, Android
    ui/RegimenPresentation.kt and iOS Screens/SupplementDialogs.swift ``inForce``."""
    if supp.schedule_from is not None and day < supp.schedule_from:
        return False
    return not spans or any(
        s.started_on <= day and (s.ended_on is None or day <= s.ended_on) for s in spans
    )


def scored_days(
    supp: Supplement,
    spans: Sequence[SupplementSpan],
    today: datetime.date,
    window: int = _ADHERENCE_WINDOW,
) -> list[datetime.date]:
    """The days of the last ``window`` that adherence is measured on: active days ``_in_force``.
    TWIN: web/src/lib/supplements.ts and Android ui/RegimenPresentation.kt ``scoredDays``."""
    first, last = _active_bounds(supp, today, window)
    days = (first + datetime.timedelta(days=i) for i in range((last - first).days + 1))
    return [day for day in days if _in_force(supp, spans, day)]


def course_complete(supp: Supplement, today: datetime.date) -> bool:
    """A course whose planned end has passed (``SupplementOut.course_complete``). An ongoing
    item never completes."""
    return bool(supp.is_course and supp.ended_on and supp.ended_on < today)


def has_measurable_schedule(supp: Supplement) -> bool:
    """Whether the regimen has a dose schedule at all — something adherence COULD be measured
    against. True for any scheduled pattern (daily, weekdays, cycles, …), False for as-needed.
    Deliberately not the same question as "can we report a figure": ``compute_adherence`` also
    returns None for a scheduled regimen with too little history, and a caregiver
    counting only the ones that produced a number told a carer "no regimen" for a person on a
    weekly medication."""
    return effective_schedule(supp).pattern != "as_needed"


def compute_adherence(
    supp: Supplement,
    daily_counts: Mapping[datetime.date, int],
    today: datetime.date,
    *,
    spans: Sequence[SupplementSpan],
    window: int = _ADHERENCE_WINDOW,
    schedule: DoseSchedule | None = None,
) -> float | None:
    """Schedule-aware adherence over the last ``window`` days: doses logged / the sum of
    ``expected_doses(schedule, day)`` across ``scored_days``, a skipped dose counting as not
    taken (twice-daily needs 2/day for 100%;
    Mon/Wed/Fri expects nothing on the other days; days before the start, in a pause or under an
    older schedule count on neither side). A dose still due ``today`` is not missed yet, so today
    expects no more than was taken. None for as-needed (nothing to be
    adherent to), an unknown start, when no dose was expected, or when the regimen has
    not been active long enough for the ratio to mean anything
    (``_MIN_ACTIVE_DAYS``/``_MIN_EXPECTED_DOSES``). ONE definition — used by
    ``list_supplements`` (30-day, per-supplement Out) and the caregiver adherence-drop cron (a
    shorter recent window). Tier-0: reads only SupplementIntake counts + Tier-0 schedule
    columns, so it never needs the crypto boundary. Doses count only on the days the
    denominator covers. ``spans``: the item's periods (``spans_for``/``spans_by_supplement``).
    ``schedule`` is the effective schedule when the caller already has it (the list derives a
    pre-0156 row's from its reminder events); else it's derived.
    TWIN: web/src/lib/supplements.ts adherenceOver (the caller supplies the window)."""
    schedule = schedule or effective_schedule(supp, today=today)
    if schedule.pattern == "as_needed" or supp.started_on is None:
        return None
    days = scored_days(supp, spans, today, window)
    expected = 0
    for day in days:
        due = expected_doses(schedule, day) or 0
        expected += min(due, daily_counts.get(day, 0)) if day == today else due
    if len(days) < _MIN_ACTIVE_DAYS or expected < _MIN_EXPECTED_DOSES:
        return None
    return min(1.0, sum(daily_counts.get(day, 0) for day in days) / expected)


def _availability(
    supp: Supplement,
    spans: Sequence[SupplementSpan],
    schedule: DoseSchedule,
    day: datetime.date,
    adherence: float | None,
) -> dict[str, Any] | None:
    """``adherence_availability`` for a 30-day figure that ``compute_adherence`` already gave or
    withheld, so the two never disagree: a withheld one is projected from yesterday, because
    today's doses count only once taken or once the day is over."""
    if adherence is not None:
        return {"status": "available"}
    return adherence_availability(
        schedule,
        supp.started_on,
        supp.ended_on,
        day - datetime.timedelta(days=1),
        day - datetime.timedelta(days=_ADHERENCE_WINDOW - 1),
        counts=lambda on: _in_force(supp, spans, on),
    )


def _record_schedule_change(
    supp: Supplement,
    old: DoseSchedule,
    new: DoseSchedule,
    day: datetime.date,
    *,
    correction: bool,
) -> None:
    """Keep ``Supplement.schedule_from`` right after an edit on ``day``: the next day when the new
    schedule asks for other doses on a day already scored, else unchanged (a new reminder time or
    label changes no dose). An edit on the item's first day, or a ``correction`` within
    a day of adding it, applies from the start: the wrong schedule never set a dose. A second
    edit on the same day is compared with the schedule before the first, so undoing a mistake
    gives the history back."""
    if correction or (supp.started_on is not None and supp.started_on >= day):
        return
    tomorrow = day + datetime.timedelta(days=1)
    since = supp.schedule_from
    if supp.previous_schedule is not None and since == tomorrow:
        old = DoseSchedule.model_validate(supp.previous_schedule["schedule"])
        before = supp.previous_schedule["schedule_from"]
        since = datetime.date.fromisoformat(before) if before else None
    first = max(
        supp.started_on or datetime.date.min,
        since or datetime.date.min,
        day - datetime.timedelta(days=AVAILABILITY_HORIZON_DAYS),
    )
    past = (first + datetime.timedelta(days=i) for i in range((day - first).days + 1))
    if any(expected_doses(old, on) != expected_doses(new, on) for on in past):
        supp.schedule_from = tomorrow
        supp.previous_schedule = {
            "schedule": old.model_dump(mode="json"),
            "schedule_from": since.isoformat() if since else None,
        }
    else:
        supp.schedule_from = since
        supp.previous_schedule = None


# The one clock-time check lives with the schedule model; kept under this name for the event-time
# readers here and in app/export/portable.py.
_is_clock_time = is_clock_time


def _require_clock_times(times: list[str] | None) -> None:
    """A legacy request's reminder times must be real clock times. ``legacy_schedule`` skips a
    malformed one (a stored one must never fail a read), but one a client SENDS is its 422
    rather than a reminder silently dropped. Blank entries are ignored, as they always were.
    Raises pydantic ``ValidationError``."""
    for t in times or []:
        if t:
            DoseSlot(time=t)


def _payload_of(req: SupplementCreate) -> dict:
    payload = {k: getattr(req, k) for k in _PAYLOAD_KEYS}
    # The caller's chosen class, else derived from the name (medications default to Other).
    payload["supplement_class"] = _effective_class(req.kind, req.supplement_class, req.name)
    return payload


def _effective_class(kind: str, chosen: str | None, name: str | None) -> str:
    return chosen or ("other" if kind == "medication" else classify_supplement(name))


def decrypt_payload(cipher: FamilyCipher, supp: Supplement) -> dict:
    if not supp.payload_ciphertext:
        return {}
    return json.loads(
        cipher.decrypt_str(supp.payload_ciphertext, context=supp.aad_context("payload_ciphertext"))
    )


class RegimenClassInvalid(ValueError):
    """An explicit new/changed class is outside this kind's registry; no input echo."""


class RegimenDoseInvalid(ValueError):
    """A changed dose must be a positive known pair or explicitly unknown; no input echo."""

    detail = {
        "code": "regimen_dose_invalid",
        "message": "Enter an amount and unit, or choose Dose not known.",
    }


def validate_regimen_dose(dose: float | None, unit: str | None) -> tuple[float | None, str | None]:
    if dose is None and unit is None:
        return None, None
    normalized_unit = unit.strip() if unit is not None else ""
    if dose is None or not math.isfinite(dose) or dose <= 0 or not normalized_unit:
        raise RegimenDoseInvalid()
    return dose, normalized_unit


class RegimenDatesReversed(ValueError):
    """An item's last day falls before its first (the API's 422)."""

    def __init__(self) -> None:
        super().__init__("The end date can't be before the start date.")


def validate_regimen_class(kind: str, value: str | None) -> None:
    registry = MEDICATION_CLASS_LABELS if kind == "medication" else SUPPLEMENT_CLASSES
    if value is not None and value not in registry:
        raise RegimenClassInvalid()


_REVIEW_FIELDS = {"confirm_duplicate", "review_version"}
_REVIEW_CONTEXT = b"regimen-duplicate-review:v1"


def normalize_regimen_name(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _canonical_intent(value: dict[str, Any]) -> dict[str, Any]:
    value = {k: v for k, v in value.items() if k not in _REVIEW_FIELDS}
    if isinstance(value.get("name"), str):
        value["name"] = normalize_regimen_name(value["name"])
    if isinstance(value.get("dose_unit"), str):
        value["dose_unit"] = value["dose_unit"].strip()
    return value


def _create_intent(req: SupplementCreate) -> dict[str, Any]:
    """The creation-intent snapshot a create stores and its replay compares. A field added later
    is left out while it is unused, so a create stores exactly what it did before."""
    unused = {name for name in ("supply", "save_to_catalog") if not getattr(req, name)}
    return _canonical_intent(req.model_dump(mode="json", exclude=unused))


def _intent_digest(value: Any) -> str:
    # Clinical digests only exist inside the authenticated review ciphertext.
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


class RegimenDuplicateReviewRequired(ValueError):
    def __init__(self, detail: RegimenDuplicateReviewDetail):
        self.detail = detail.model_dump(mode="json")
        super().__init__(detail.code)


class RegimenDuplicateReviewChanged(RegimenDuplicateReviewRequired):
    pass


class RegimenIntentChanged(ValueError):
    def __init__(self, supp: Supplement):
        self.detail = {
            "code": "regimen_intent_changed",
            "resource_id": str(supp.id),
            "member_id": str(supp.member_id),
        }
        super().__init__("regimen_intent_changed")


def live_on(supp: Supplement, now: datetime.datetime, legacy_today: datetime.date) -> bool:
    day = schedule_today(effective_schedule(supp, today=legacy_today), now, legacy_today)
    return supp.active and not (supp.is_course and supp.ended_on and supp.ended_on < day)


async def duplicate_candidates(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    kind: str,
    name: str,
    exclude_id: uuid.UUID | None,
    now: datetime.datetime,
    today: datetime.date,
    principal: Principal,
    disclosure: Literal["direct", "automated"],
    cipher: FamilyCipher | None = None,
    beside: Collection[uuid.UUID] = (),
) -> list[RegimenDuplicateCandidate]:
    stmt = select(Supplement).where(
        Supplement.family_id == family_id,
        Supplement.member_id == member_id,
        Supplement.kind == kind,
        Supplement.active.is_(True),
    )
    if exclude_id is not None:
        stmt = stmt.where(Supplement.id != exclude_id)
    if beside:
        stmt = stmt.where(Supplement.id.not_in(beside))
    if disclosure == "automated":
        # A hidden possible collision refuses creation without reading its payload.
        private_stmt = stmt.where(Supplement.exclude_from_processing.is_(True)).options(
            load_only(
                Supplement.id,
                Supplement.active,
                Supplement.is_course,
                Supplement.ended_on,
                Supplement.started_on,
                Supplement.schedule,
                Supplement.frequency,
                Supplement.created_at,
            )
        )
        private_after = None
        while True:
            page = (
                private_stmt.where(Supplement.id > private_after)
                if private_after is not None
                else private_stmt
            )
            private = list(
                (
                    await session.scalars(
                        page.order_by(Supplement.id)
                        .limit(100)
                        .execution_options(populate_existing=True)
                    )
                ).all()
            )
            if not private:
                break
            if any(live_on(s, now, today) for s in private):
                raise RegimenDuplicateReviewRequired(
                    RegimenDuplicateReviewDetail(
                        code="regimen_duplicate_review_required",
                        message="A regimen entry needs review. Open the regimen form to review it.",
                        member_id=member_id,
                        kind=kind,
                        candidates=[],
                        review_version=None,
                    )
                )
            private_after = private[-1].id
        stmt = stmt.where(Supplement.exclude_from_processing.is_(False))
    wanted = normalize_regimen_name(name)
    after = None
    matches = []
    while True:
        page = stmt.where(Supplement.id > after) if after is not None else stmt
        rows = list(
            (
                await session.scalars(
                    page.order_by(Supplement.id)
                    .limit(100)
                    .execution_options(populate_existing=True)
                )
            ).all()
        )
        if not rows:
            break
        eligible = [s for s in rows if live_on(s, now, today)]
        if eligible:
            async with family_cipher_scope(
                session, family_id, principal, reason=AUDIT_FIXED_REASON, cipher=cipher
            ) as scoped:
                for row in eligible:
                    try:
                        payload = decrypt_payload(scoped, row)
                    except PrivateSlotUnavailableError:
                        if scoped.has_private_key:
                            raise
                        continue  # a locked private item cannot be compared
                    if normalize_regimen_name(payload.get("name", "")) == wanted:
                        matches.append(
                            RegimenDuplicateCandidate(
                                id=row.id,
                                member_id=row.member_id,
                                kind=row.kind,
                                name=payload.get("name", ""),
                                dose=payload.get("dose"),
                                dose_unit=payload.get("dose_unit"),
                                is_course=row.is_course,
                                started_on=row.started_on,
                                ended_on=row.ended_on,
                            )
                        )
        after = rows[-1].id
    return sorted(matches, key=lambda row: row.id)


async def check_duplicate_review(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    kind: str,
    name: str,
    intent: dict[str, Any],
    exclude_id: uuid.UUID | None,
    operation: Literal["create", "reactivate"],
    confirm_duplicate: bool,
    review_version: str | None,
    principal: Principal,
    now: datetime.datetime,
    today: datetime.date,
    disclosure: Literal["direct", "automated"],
    cipher: FamilyCipher | None = None,
    beside: Collection[uuid.UUID] = (),
) -> None:
    """``cipher``: the family's open cipher when the caller holds one (Inbox filing's single
    unwrap); else one opens. ``beside``: the items the same filing already added or changed.
    The person sees those next to this one, and a refusal rolls them back, so a review that
    named one could never be confirmed."""
    candidates = await duplicate_candidates(
        session,
        family_id=family_id,
        member_id=member_id,
        kind=kind,
        name=name,
        exclude_id=exclude_id,
        now=now,
        today=today,
        principal=principal,
        disclosure=disclosure,
        cipher=cipher,
        beside=beside,
    )
    if not candidates and not confirm_duplicate:
        return
    if disclosure == "automated":
        raise RegimenDuplicateReviewRequired(
            RegimenDuplicateReviewDetail(
                code="regimen_duplicate_review_required",
                message="A regimen entry needs review. Open the regimen form to review it.",
                member_id=member_id,
                kind=kind,
                candidates=[],
                review_version=None,
            )
        )
    revisions = list(
        (
            await session.execute(
                select(Supplement.id, Supplement.updated_at)
                .where(
                    Supplement.family_id == family_id, Supplement.id.in_([c.id for c in candidates])
                )
                .order_by(Supplement.id)
            )
        ).all()
    )
    content = {
        "v": 1,
        "actor": principal.actor_id,
        "family": str(family_id),
        "member": str(member_id),
        "kind": kind,
        "operation": operation,
        "target": str(exclude_id) if exclude_id else None,
        "intent": _intent_digest(_canonical_intent(intent)),
        "candidates": _intent_digest([list(r) for r in revisions]),
    }
    async with family_cipher_scope(
        session, family_id, principal, reason=AUDIT_FIXED_REASON, cipher=cipher
    ) as scoped:
        if confirm_duplicate and review_version:
            try:
                previous = json.loads(
                    scoped.decrypt_str(
                        base64.urlsafe_b64decode(review_version.encode()),
                        context=_REVIEW_CONTEXT,
                        expected=True,
                    )
                )
            except (ValueError, InvalidTag, UnicodeError):
                previous = None
            if previous == content:
                return
        version = base64.urlsafe_b64encode(
            scoped.encrypt_str(json.dumps(content), context=_REVIEW_CONTEXT)
        ).decode()
    changed = confirm_duplicate
    detail = RegimenDuplicateReviewDetail(
        code="regimen_duplicate_review_changed" if changed else "regimen_duplicate_review_required",
        message="Review the current regimen entries before continuing.",
        member_id=member_id,
        kind=kind,
        candidates=candidates,
        review_version=version,
    )
    raise (RegimenDuplicateReviewChanged if changed else RegimenDuplicateReviewRequired)(detail)


async def assert_create_replay(
    session: AsyncSession,
    *,
    supp: Supplement,
    req: SupplementCreate,
    principal: Principal,
) -> None:
    intent = _create_intent(req)
    async with open_family_cipher(
        session, supp.family_id, principal, reason=AUDIT_FIXED_REASON
    ) as cipher:
        payload = decrypt_payload(cipher, supp)
    original = payload.get("_creation_request")
    if original is not None:
        if original != intent:
            raise RegimenIntentChanged(supp)
        return
    # Old receipts have no snapshot. Compare every reconstructable request field against
    # authorized current state; uncertainty is a conflict, never permission to insert.
    start = req.started_on or supp.started_on or supp.created_at.date()
    schedule = with_anchor(
        req.schedule or legacy_schedule(req.frequency, start, req.reminder_times), start
    )
    events = list(
        (
            await session.scalars(
                select(CalendarEvent)
                .where(
                    CalendarEvent.family_id == supp.family_id,
                    CalendarEvent.supplement_id == supp.id,
                    CalendarEvent.status == EventStatus.scheduled,
                )
                .order_by(CalendarEvent.scheduled_for, CalendarEvent.scheduled_time)
            )
        ).all()
    )
    # The class is compared on its effective value below (a legacy row may store none).
    actual = {
        k: payload.get(k, {} if k == "nutrients" else None)
        for k in _PAYLOAD_KEYS
        if k != "supplement_class"
    }
    expected = {k: v for k, v in _payload_of(req).items() if k != "supplement_class"}
    tier0_matches = (
        supp.member_id == req.member_id
        and supp.kind == req.kind
        and supp.started_on == start
        and supp.is_course == req.is_course
        and supp.ended_on == (req.ended_on if req.is_course else None)
        and supp.exclude_from_processing == req.exclude_from_processing
        and _effective_class(supp.kind, payload.get("supplement_class"), payload.get("name"))
        == _effective_class(req.kind, req.supplement_class, req.name)
        and effective_schedule(
            supp,
            today=start,
            reminder_times=list(
                dict.fromkeys(e.scheduled_time for e in events if _is_clock_time(e.scheduled_time))
            ),
            first_event_day=events[0].scheduled_for if events else None,
        )
        == schedule
        and all(e.reminder_days_before == req.reminder_days_before for e in events)
        and (bool(events) or req.reminder_days_before == 0)
    )
    if not tier0_matches or _canonical_intent(actual) != _canonical_intent(expected):
        raise RegimenIntentChanged(supp)


async def create_supplement(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    req: SupplementCreate,
    principal: Principal,
    today: datetime.date,
    now: datetime.datetime | None = None,
    account_tz: str | None = None,
    disclosure: Literal["direct", "automated"] = "automated",
    cipher: FamilyCipher | None = None,
    beside: Collection[uuid.UUID] = (),
) -> Supplement:
    """``today`` is the caller's account day at ``now``; a back-dated start is ``started_on``.
    ``account_tz``: the zone reminder times sent without one are in.
    ``cipher``: the family's open cipher when the caller holds one (Inbox filing), for the
    payload and the reminders alike; else each opens its own.
    ``beside``: as for ``check_duplicate_review``."""
    from app.security.locks import acquire_family_crypto_lock
    from app.services.private_egress import creation_private

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    private = await creation_private(
        session,
        family_id=family_id,
        member_id=req.member_id,
        explicit=(
            req.exclude_from_processing
            if "exclude_from_processing" in req.model_fields_set
            else None
        ),
    )
    now = now or datetime.datetime.now(datetime.UTC)
    validate_regimen_class(req.kind, req.supplement_class)
    dose, unit = validate_regimen_dose(req.dose, req.dose_unit)
    if req.schedule is not None:
        # A new schedule must not pair a label with another time.
        # Checked before the duplicate review, so a refusal writes nothing.
        require_consistent_timing(req.schedule)
    if req.supply is not None:
        check_supply(req.supply, None)  # tracking starts with a count; refused before any write
    # The day its first dose is filed on (``intake_day``), so no dose precedes the start.
    started = req.started_on or (
        schedule_today(req.schedule, now, today) if req.schedule else today
    )
    if req.ended_on is not None and req.ended_on < started:
        raise RegimenDatesReversed
    req = req.model_copy(update={"dose": dose, "dose_unit": unit})
    intent = _create_intent(req)
    await check_duplicate_review(
        session,
        family_id=family_id,
        member_id=req.member_id,
        kind=req.kind,
        name=req.name,
        intent=intent,
        exclude_id=None,
        operation="create",
        confirm_duplicate=req.confirm_duplicate,
        review_version=req.review_version,
        principal=principal,
        now=now,
        today=today,
        disclosure=disclosure,
        cipher=cipher,
        beside=beside,
    )
    # The schedule is the source of truth; a legacy client's frequency + reminder times are
    # translated once, here. Always anchored: is_dose_day reads a
    # missing anchor as "the queried day", which would make every day a dose day.
    if req.schedule is None:
        _require_clock_times(req.reminder_times)
    schedule = with_anchor(
        req.schedule or legacy_schedule(req.frequency, started, req.reminder_times), started
    )
    # Else an item added in the evening west of UTC would lose its first reminder.
    schedule = _with_reminder_zone(schedule, account_tz)
    supp = Supplement(
        family_id=family_id,
        member_id=req.member_id,
        kind=req.kind,
        active=True,
        frequency=derived_frequency(schedule),
        schedule=schedule.model_dump(mode="json"),
        is_course=req.is_course,
        started_on=started,
        # A course carries its planned end; ongoing meds have no end.
        ended_on=req.ended_on if req.is_course else None,
        # The coding system is 'unii' only when a UNII code was supplied (Tier-0). The class
        # rides the encrypted payload (_payload_of).
        code_system="unii" if req.unii_code else None,
        exclude_from_processing=private,
        payload_ciphertext=b"",
    )
    session.add(supp)
    await session.flush()
    # Record the first period. A course carries its planned end from the start.
    if supp.started_on is not None:
        await open_span(session, supp, supp.started_on, supp.ended_on)
    if req.save_to_catalog and not private:
        # In the item's own transaction: neither is stored without the other. The catalogue is the
        # whole family's and not encrypted, so a private item never leaves a copy there.
        session.add(
            SupplementCatalogItem(
                family_id=family_id,
                kind=req.kind,
                name=req.name,
                default_dose=dose,
                default_unit=unit,
                form=req.form,
                category=_effective_class(req.kind, req.supplement_class, req.name),
                source="custom",  # a family's own entry (never a seed/import)
            )
        )
    async with family_cipher_scope(
        session, family_id, principal, reason="create supplement", cipher=cipher
    ) as scoped:
        payload = {**_payload_of(req), "_creation_request": intent}
        # Supply settings ride the payload (never _PAYLOAD_KEYS); the first count and dose
        # size go to the ledger at one database-clock instant.
        await apply_supply_settings(
            session,
            supp=supp,
            payload=payload,
            supply=req.supply,
            explicit_null=False,
            cipher=scoped,
        )
        supp.payload_ciphertext = scoped.encrypt_str(
            json.dumps(payload),
            context=supp.aad_context("payload_ciphertext"),
            private=bool(supp.exclude_from_processing),
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.supplement_create,
        family_id=family_id,
        resource=str(supp.id),
    )

    # One recurring reminder per timed slot (so twice/thrice-daily can nudge multiple
    # times a day). Each surfaces in the calendar + notifications and logs an intake when
    # completed.
    if schedule.remind:
        await set_reminders(
            session,
            supp=supp,
            schedule=schedule,
            name=req.name,
            days_before=req.reminder_days_before,
            principal=principal,
            today=_reminder_start(schedule, supp.started_on, today),
            until=supp.ended_on,  # a course's reminders stop on its last day
            cipher=cipher,
        )
    return supp


def schedule_today(
    schedule: DoseSchedule, now: datetime.datetime, today: datetime.date
) -> datetime.date:
    """The day a schedule is on at ``now`` — one day basis for its doses and its reminders: its own
    zone's date when it carries a timezone, the day its reminders are
    keyed on; else the server's ``today``, as a legacy schedule's day-granular
    reminders are. A naive ``now`` is UTC."""
    if not schedule.tz:
        return today
    return local_today(schedule.tz, now if now.tzinfo else now.replace(tzinfo=datetime.UTC))


def account_day(account_tz: str | None, now: datetime.datetime) -> datetime.date:
    """The ``today`` a caller's request judges a zoneless (legacy) schedule on: ``now``'s date in
    the caller's account timezone, the day every client counts it on (``scheduleDayOf``: a
    zoneless schedule is on the viewer's day). The UTC date when the account has no valid zone,
    as ``supply.count_day_zone`` reads it: the clients then use the device's day, which the
    server cannot know. A naive ``now`` is UTC."""
    return local_today(account_tz, now if now.tzinfo else now.replace(tzinfo=datetime.UTC))


def intake_day(
    supp: Supplement,
    taken_at: datetime.datetime | None,
    *,
    now: datetime.datetime,
    account_tz: str | None,
) -> datetime.date:
    """The day a dose logged without a ``taken_on`` is filed under: its schedule's own day, the
    one its reminder is keyed on, at ``taken_at`` when one is sent. So an offline replay or a
    late retry files under the dose's own day, clamped to today against a client clock that
    runs fast. A zoneless (legacy) schedule is on the caller's account day (``account_day``)."""
    today = account_day(account_tz, now)
    schedule = effective_schedule(supp, today=today)
    now_day = schedule_today(schedule, now, today)
    if taken_at is None:
        return now_day
    return min(schedule_today(schedule, taken_at, account_day(account_tz, taken_at)), now_day)


def _reminder_start(
    schedule: DoseSchedule, started_on: datetime.date | None, today: datetime.date
) -> datetime.date:
    """The first day a reminder may land on: today in the schedule's timezone (the server's
    ``today`` for a legacy schedule without one), never before the item starts."""
    base = local_today(schedule.tz, datetime.datetime.now(datetime.UTC)) if schedule.tz else today
    return max(base, started_on) if started_on else base


async def spans_for(session: AsyncSession, supp: Supplement) -> list[SupplementSpan]:
    """Every recorded period for this item, oldest first."""
    rows = await session.execute(
        select(SupplementSpan)
        .execution_options(populate_existing=True)
        .where(SupplementSpan.supplement_id == supp.id)
        .order_by(SupplementSpan.started_on, SupplementSpan.created_at)
    )
    return list(rows.scalars())


async def spans_by_supplement(
    session: AsyncSession, supplement_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[SupplementSpan]]:
    """One query for a whole list — avoids an N+1 in ``list_supplements``."""
    if not supplement_ids:
        return {}
    rows = await session.execute(
        select(SupplementSpan)
        .where(SupplementSpan.supplement_id.in_(supplement_ids))
        .order_by(SupplementSpan.started_on, SupplementSpan.created_at)
    )
    grouped: dict[uuid.UUID, list[SupplementSpan]] = {}
    for span in rows.scalars():
        grouped.setdefault(span.supplement_id, []).append(span)
    return grouped


class CurrentPeriodConflict(ValueError):
    """The dates cannot safely identify which recorded period to edit."""

    def __init__(self) -> None:
        super().__init__(
            "We can't identify the current period. Add a new item with the dates you want."
        )


def schedule_rejected(exc: ValidationError) -> HTTPException:
    """Legacy `frequency` + `reminder_times` that can't form a dose schedule (e.g. a
    malformed clock time) are the client's 422, never a 500. Messages only — no input echo.
    The one wording of that refusal: the supplements routes and Inbox filing both raise it."""
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_ENTITY, "; ".join(e["msg"] for e in exc.errors())
    )


def _current_span(supp: Supplement, spans: list[SupplementSpan]) -> SupplementSpan | None:
    """Identify the current period before edits, independently of its mutable start."""
    opened = [span for span in spans if span.ended_on is None]
    if opened:
        if len(opened) != 1:
            raise CurrentPeriodConflict
        return opened[0]
    if supp.started_on is None:
        return None
    if not spans:
        return None
    # The summary may still hold a planned end after an early stop. Both date bounds
    # can be edited: only immutable creation order identifies a closed current period.
    newest = max(span.created_at for span in spans)
    matches = [span for span in spans if span.created_at == newest]
    if len(matches) == 1:
        return matches[0]
    # Older imports tied creation times. Require an end consistent with the summary,
    # then choose its latest start; no matching end or duplicate bounds is ambiguous.
    matches = [span for span in matches if span.ended_on == supp.ended_on]
    if matches:
        latest_start = max(span.started_on for span in matches)
        matches = [span for span in matches if span.started_on == latest_start]
    if len(matches) != 1:
        raise CurrentPeriodConflict
    return matches[0]


async def open_span(
    session: AsyncSession,
    supp: Supplement,
    on: datetime.date,
    ended_on: datetime.date | None = None,
) -> SupplementSpan:
    """Start a new period. The caller guarantees no other span is open."""
    from app.security.locks import acquire_family_crypto_lock

    await acquire_family_crypto_lock(session, supp.family_id, blocking=True)
    newest = await session.scalar(
        select(func.max(SupplementSpan.created_at)).where(SupplementSpan.supplement_id == supp.id)
    )
    created_at = datetime.datetime.now(datetime.UTC)
    if newest is not None:
        newest = newest.replace(tzinfo=datetime.UTC) if newest.tzinfo is None else newest
        created_at = max(created_at, newest + datetime.timedelta(microseconds=1))
    span = SupplementSpan(
        family_id=supp.family_id,
        supplement_id=supp.id,
        member_id=supp.member_id,
        started_on=on,
        ended_on=ended_on,
        # DB now() can tie within a transaction (or a SQLite second). Keep a stable
        # creation order even if a clock adjustment or a backdate changes date order.
        created_at=created_at,
    )
    session.add(span)
    await session.flush()
    return span


async def _pull_back_future_doses(
    session: AsyncSession, supp: Supplement, schedule: DoseSchedule, today: datetime.date
) -> None:
    """After a move west, a dose already taken can be dated tomorrow: file it on ``today``, so
    tomorrow's reminder still comes. Every other dose keeps its date. Which dose time it stands
    for in the new zone can't be known, so the editor asks the person to check today's doses.

    When today is no dose day the dose stays, and covers the day it was meant for: a weekly dose
    isn't asked for twice. So does the last dose of a course or of a run of dose days, which
    would else ask for one more."""
    if not expected_doses(schedule, today):
        return
    ahead = await session.scalars(
        select(SupplementIntake).where(
            SupplementIntake.supplement_id == supp.id,
            SupplementIntake.family_id == supp.family_id,
            SupplementIntake.taken_on > today,
        )
    )
    for intake in ahead:
        after = intake.taken_on + datetime.timedelta(days=1)
        if (supp.is_course and intake.taken_on == supp.ended_on) or not expected_doses(
            schedule, after
        ):
            continue
        intake.taken_on = today
        # A reminder has one dose a day, and today's may already have its own.
        intake.reminder_event_id = intake.reminder_on = intake.reminder_time = None
    await session.flush()


async def clear_reminders(session: AsyncSession, supp: Supplement) -> None:
    """Delete this supplement's scheduled reminder events (cascades their notifications).
    Used when replacing reminders and when a supplement is deactivated/deleted so it stops
    nudging for something no longer in the stack."""
    existing = list(
        (
            await session.execute(
                select(CalendarEvent).where(
                    CalendarEvent.supplement_id == supp.id,
                    CalendarEvent.status == EventStatus.scheduled,
                )
            )
        ).scalars()
    )
    for ev in existing:
        await session.delete(ev)
    await session.flush()


def _slot_times(schedule: DoseSchedule) -> list[str]:
    return sorted({slot.time for slot in schedule.slots if slot.time})


def _retimed(old: Sequence[str | None], new: Sequence[str]) -> dict[str | None, str]:
    """Which new time each changed one became, in the order of the day. Empty when an edit also
    added or removed times, as nothing then says which is which."""
    was = [t for t in old if t not in new]
    now = [t for t in new if t not in old]
    return dict(zip(was, now, strict=True)) if len(was) == len(now) else {}


async def set_reminders(
    session: AsyncSession,
    *,
    supp: Supplement,
    schedule: DoseSchedule,
    name: str,
    days_before: int,
    principal: Principal,
    today: datetime.date,
    until: datetime.date | None = None,
    previous_times: Sequence[str] = (),
    cipher: FamilyCipher | None = None,
) -> None:
    """Replace this supplement's reminders with the recurring events its schedule asks for
    (``dose_schedule.reminder_event_specs``: one per timed slot, a cycle one per on-day per
    slot), each carrying the schedule's timezone so its clock time means that zone's wall
    clock. ``today`` is the first day a reminder may land on (see ``_reminder_start``).
    ``until`` stops the recurrence on that date — a finite course doesn't nudge forever, and
    a cycle phase whose first day falls after it is never armed at all.
    ``previous_times`` are the schedule's times before this edit, for when no reminder is left
    to say what they were."""
    from app.security.locks import acquire_family_crypto_lock

    await acquire_family_crypto_lock(session, supp.family_id, blocking=True)
    # Doses logged from the reminders replaced here, late ones included, by those reminders' times.
    # One whose reminder is already gone (a pause, or reminders off) kept the time itself.
    answers = (
        await session.execute(
            select(
                SupplementIntake,
                func.coalesce(CalendarEvent.scheduled_time, SupplementIntake.reminder_time),
            )
            .outerjoin(
                CalendarEvent,
                (SupplementIntake.reminder_event_id == CalendarEvent.id)
                & (CalendarEvent.supplement_id == supp.id),
            )
            .where(
                SupplementIntake.supplement_id == supp.id,
                SupplementIntake.reminder_event_id.is_not(None),
                SupplementIntake.taken_on >= today - datetime.timedelta(days=1),
                or_(CalendarEvent.id.is_(None), CalendarEvent.status == EventStatus.scheduled),
            )
        )
    ).all()
    old_times = (
        await session.scalars(
            select(CalendarEvent.scheduled_time)
            .where(
                CalendarEvent.supplement_id == supp.id,
                CalendarEvent.status == EventStatus.scheduled,
            )
            .distinct()
            .order_by(CalendarEvent.scheduled_time)
        )
    ).all()
    await clear_reminders(session, supp)

    created_events: list[CalendarEvent] = []
    for spec in reminder_event_specs(schedule, today):
        if until is not None and spec.scheduled_for > until:
            continue
        ev = await create_event(
            session,
            family_id=supp.family_id,
            member_id=supp.member_id,
            event_type=EventType.supplement,
            scheduled_for=spec.scheduled_for,
            scheduled_time=spec.time,
            content=EventContent(title=reminder_title(supp, name), notes=None, location=None),
            recurrence_interval=spec.interval,
            recurrence_unit=spec.unit,
            recurrence_weekdays=spec.weekdays,
            recurrence_until=until,
            reminder_days_before=days_before,
            record_id=None,
            supplement_id=supp.id,
            principal=principal,
            cipher=cipher,
        )
        ev.timezone = schedule.tz
        created_events.append(ev)
    # They answer the new reminder at the same time, or the one that time was changed to, so an edit
    # doesn't ask for them again.
    new_times = sorted({ev.scheduled_time for ev in created_events if ev.scheduled_time})
    retimed = _retimed(old_times or previous_times, new_times)
    moved: set[tuple[uuid.UUID, datetime.date | None]] = set()
    for intake, old_clock in answers:
        clock = old_clock if old_clock in new_times else retimed.get(old_clock)
        same = [ev for ev in created_events if ev.scheduled_time == clock]
        same.sort(key=lambda ev: ev.scheduled_for != intake.taken_on)
        if same and (intake.reminder_on is None or (same[0].id, intake.reminder_on) not in moved):
            moved.add((same[0].id, intake.reminder_on))
            intake.reminder_event_id = same[0].id
            intake.reminder_time = clock
    if supp.exclude_from_processing and created_events:
        async with family_cipher_scope(
            session,
            supp.family_id,
            principal,
            reason="set private supplement reminders",
            cipher=cipher,
        ) as scoped:
            title = reminder_title(supp, name)
            for ev in created_events:
                ev.title_ciphertext = scoped.encrypt_str(
                    title,
                    context=ev.aad_context("title_ciphertext"),
                    private=bool(ev.exclude_from_processing or supp.exclude_from_processing),
                )


def _with_reminder_zone(schedule: DoseSchedule, tz: str | None) -> DoseSchedule:
    """``schedule`` in ``tz`` when it reminds without a zone of its own: the reminder worker
    would be on the UTC date for it, not the day the person is on."""
    if schedule.remind and not schedule.tz and tz and is_valid_timezone(tz):
        return schedule.model_copy(update={"tz": tz})
    return schedule


def apply_schedule_write(
    supp: Supplement,
    fields: dict[str, Any],
    current: DoseSchedule,
    now: datetime.datetime,
    today: datetime.date,
    account_tz: str | None = None,
) -> DoseSchedule | None:
    """The schedule an edit asks for, or None when it leaves the schedule alone. Old clients
    re-send ``frequency`` + ``reminder_times`` on every save, so those count only when they
    differ from what ``current`` already says:

    1. ``schedule`` present -> it (anchored).
    2. else ``frequency`` differs from the derived one -> the legacy schedule it means, in the
       current timezone, from the request's reminder times (else the current timed slots). A
       frequency alone never switches reminders back on. ``custom`` is never a change: it only
       says "richer than the legacy values", and rebuilding from it would erase the schedule.
    3. else ``reminder_times`` differ from the current reminder times -> ``[]`` turns
       reminders off (slots kept); otherwise the slots become those times (a label survives
       where its index and time still match), reminders on, pattern unchanged. The request's
       frequency is by now the current one or absent — neither names another dose count — so
       untimed slots pad the times up to the current count. Times beside ``custom`` are
       ignored: an old client shows no time pickers for a frequency it doesn't
       know, so it re-sends ``[]`` there, which says nothing about reminders.
    4. else None: unchanged, so no reminder rebuild.

    Raises pydantic ``ValidationError`` when legacy fields can't form a schedule (a malformed
    clock time) — the API's 422. Raises ``ScheduleLabelTimeConflict`` when the result differs
    from ``current`` and still pairs a label with another time: an
    unchanged contradictory schedule, echoed by an unrelated edit, stays accepted, and so does
    turning its reminders off.

    A changed schedule that reminds without a zone gets the caller's ``account_tz``."""
    new = _schedule_write(supp, fields, current, now, today)
    if new is not None and new != current:
        new = _with_reminder_zone(new, account_tz)
        if new != current.model_copy(update={"remind": False, "tz": new.tz}):
            require_consistent_timing(new)
    return new


def _schedule_write(
    supp: Supplement,
    fields: dict[str, Any],
    current: DoseSchedule,
    now: datetime.datetime,
    today: datetime.date,
) -> DoseSchedule | None:
    if fields.get("schedule") is not None:
        # A client that sends no zone keeps the item's own.
        new = _with_reminder_zone(DoseSchedule.model_validate(fields["schedule"]), current.tz)
        return with_anchor(new, supp.started_on or schedule_today(new, now, today))
    times = fields.get("reminder_times")
    freq = fields.get("frequency")
    _require_clock_times(times)
    timed = [s.time for s in current.slots if s.time]
    if freq is not None and freq != "custom" and freq != derived_frequency(current):
        anchor = current.anchor_date or supp.started_on or today
        new = legacy_schedule(freq, anchor, times if times is not None else timed)
        remind = new.remind and (times is not None or current.remind)
        return new.model_copy(update={"tz": current.tz, "remind": remind})
    if times is not None and freq != "custom":
        given = sorted(dict.fromkeys(t for t in times if t))
        if given == (timed if current.remind else []):
            return None
        if not given:
            return current.model_copy(update={"remind": False})
        pad = max(0, len(current.slots) - len(given))
        new_times: list[str | None] = [*given, *([None] * pad)]
        slots = [
            DoseSlot(
                time=t,
                label=current.slots[i].label
                if i < len(current.slots) and current.slots[i].time == t
                else None,
            )
            for i, t in enumerate(new_times)
        ]
        return DoseSchedule.model_validate(
            {**current.model_dump(), "slots": [s.model_dump() for s in slots], "remind": True}
        )
    return None


async def update_supplement(
    session: AsyncSession,
    *,
    supp: Supplement,
    fields: dict,
    principal: Principal,
    today: datetime.date,
    now: datetime.datetime | None = None,
    account_tz: str | None = None,
    disclosure: Literal["direct", "automated"] = "automated",
    cipher: FamilyCipher | None = None,
    beside: Collection[uuid.UUID] = (),
) -> Supplement:
    """``cipher``, ``account_tz`` and ``beside``: as for ``create_supplement``."""
    from app.schemas.record_explanations import SourceRef
    from app.security.locks import acquire_family_crypto_lock
    from app.services.record_explanations.lifecycle import invalidate_source

    await acquire_family_crypto_lock(session, supp.family_id, blocking=True)
    # Preserve a payload written earlier in this transaction before refreshing.
    await session.flush([supp])
    await session.refresh(supp)
    previous_update = supp.updated_at
    now = now or datetime.datetime.now(datetime.UTC)
    confirm_duplicate = fields.get("confirm_duplicate", False)
    review_version = fields.get("review_version")
    fields = {k: v for k, v in fields.items() if k not in _REVIEW_FIELDS}
    if fields.get("supply") is not None and not supp.tracks_supply:
        # Tracking starts with a count: refused before anything else is applied. (A unit change
        # on a tracked item needs the stored settings, so it is checked once they are decrypted.)
        check_supply(SupplyIn.model_validate(fields["supply"]), None)
    if fields.get("supplement_class") is not None:
        async with family_cipher_scope(
            session, supp.family_id, principal, reason=AUDIT_FIXED_REASON, cipher=cipher
        ) as scoped:
            stored_class = decrypt_payload(scoped, supp).get("supplement_class")
        if fields["supplement_class"] != stored_class:
            validate_regimen_class(supp.kind, fields["supplement_class"])
    if {"dose", "dose_unit"} & fields.keys():
        async with family_cipher_scope(
            session, supp.family_id, principal, reason=AUDIT_FIXED_REASON, cipher=cipher
        ) as scoped:
            payload = decrypt_payload(scoped, supp)
            previous_pair = (payload.get("dose"), payload.get("dose_unit"))
            pair = (fields.get("dose", previous_pair[0]), fields.get("dose_unit", previous_pair[1]))
            # Old clients echo incomplete historical pairs on unrelated edits.
            if pair != previous_pair:
                dose, unit = validate_regimen_dose(*pair)
                fields = {**fields, "dose": dose, "dose_unit": unit}
    # Read the PREVIOUS active state before the attribute loop below overwrites it — the
    # span history depends on distinguishing "reactivated" from "saved while already active".
    was_active = supp.active
    if not was_active and not fields.get("active"):
        # The edit form sends no end for an ongoing item: that says nothing about the day a
        # stopped one was stopped.
        fields = {k: v for k, v in fields.items() if k != "ended_on" or v is not None}
    was_live = live_on(supp, now, today)
    proposed_course = fields.get("is_course", supp.is_course)
    proposed_end = fields.get("ended_on", None if fields.get("active") is True else supp.ended_on)
    write = fields
    if not was_active and fields.get("reminder_times") == []:
        # A paused item has no reminder events, so an old client is shown reminder_times []
        # and re-sends it on every save: that says nothing about its reminders.
        write = {k: v for k, v in fields.items() if k != "reminder_times"}
    # Checked here, before any write: a changed schedule that still pairs a label with
    # another time raises ScheduleLabelTimeConflict (the API's typed 422).
    proposed_schedule = apply_schedule_write(
        supp, write, effective_schedule(supp, today=today), now, today, account_tz
    )
    # The day this item's doses are filed on (``intake_day``): a period opened or closed by
    # this edit is dated on it, so a dose logged right after is never outside its period.
    item_day = schedule_today(
        proposed_schedule or effective_schedule(supp, today=today), now, today
    )
    will_live = fields.get("active", supp.active) and not (
        proposed_course and proposed_end and proposed_end < item_day
    )
    reactivated = not was_live and bool(will_live)
    if reactivated:
        async with family_cipher_scope(
            session, supp.family_id, principal, reason=AUDIT_FIXED_REASON, cipher=cipher
        ) as scoped:
            payload = decrypt_payload(scoped, supp)
        intent = {
            **{k: v for k, v in payload.items() if k != "_creation_request"},
            "active": supp.active,
            "is_course": supp.is_course,
            "started_on": supp.started_on,
            "ended_on": supp.ended_on,
            "schedule": supp.schedule,
            "exclude_from_processing": supp.exclude_from_processing,
            **fields,
        }
        await check_duplicate_review(
            session,
            family_id=supp.family_id,
            member_id=supp.member_id,
            kind=supp.kind,
            name=fields.get("name", payload.get("name", "")),
            intent=intent,
            exclude_id=supp.id,
            operation="reactivate",
            confirm_duplicate=confirm_duplicate,
            review_version=review_version,
            principal=principal,
            now=now,
            today=today,
            disclosure=disclosure,
            cipher=cipher,
            beside=beside,
        )
    started_before, ended_before = supp.started_on, supp.ended_on
    current_span = None
    if {"active", "is_course", "started_on", "ended_on"} & fields.keys():
        existing = await spans_for(session, supp)
        if not (reactivated and not any(span.ended_on is None for span in existing)):
            current_span = _current_span(supp, existing)
        if not existing and supp.started_on is not None:
            # Pre-history items still need a matching period when their summary is edited.
            current_span = await open_span(session, supp, supp.started_on, supp.ended_on)
    if "exclude_from_processing" in fields:
        await invalidate_source(session, supp.family_id, SourceRef(kind="supplement", id=supp.id))
    privacy_changed = (
        fields.get("exclude_from_processing") is not None
        and fields["exclude_from_processing"] != supp.exclude_from_processing
    )
    until_before = supp.ended_on if supp.is_course else None
    # The schedule in force before this edit — read before deactivation clears the reminders
    # a pre-0156 row derives its schedule from (one query).
    events = (
        await session.execute(
            select(
                CalendarEvent.scheduled_for,
                CalendarEvent.scheduled_time,
                CalendarEvent.reminder_days_before,
            )
            .where(
                CalendarEvent.supplement_id == supp.id,
                CalendarEvent.status == EventStatus.scheduled,
            )
            .order_by(CalendarEvent.scheduled_for, CalendarEvent.scheduled_time)
        )
    ).all()
    current_schedule = effective_schedule(
        supp,
        reminder_times=list(dict.fromkeys(t for _, t, _ in events if _is_clock_time(t))),
        first_event_day=events[0][0] if events else None,
        today=today,
    )
    # Tier-0 fields apply directly (`frequency` is derived from the schedule, below).
    for k in (
        "active",
        "is_course",
        "started_on",
        "ended_on",
        "exclude_from_processing",
    ):
        if k in fields and (k in {"started_on", "ended_on"} or fields[k] is not None):
            setattr(supp, k, fields[k])
    new_schedule = apply_schedule_write(supp, write, current_schedule, now, today, account_tz)
    if "started_on" in fields and fields["started_on"] is None and not supp.schedule:
        # A legacy schedule derives its anchor from started_on: retain its dose days when
        # that bound is cleared instead of silently moving them to the creation date.
        new_schedule = new_schedule or current_schedule
    # A new client re-sends an unchanged `schedule` on every save: stored, never rebuilt.
    schedule_changed = new_schedule is not None and new_schedule != current_schedule
    if new_schedule is not None:
        added = supp.created_at
        added = added if added.tzinfo else added.replace(tzinfo=datetime.UTC)
        correction = supp.schedule_from is None and (
            datetime.timedelta(0) <= now - added < datetime.timedelta(days=1)
        )
        if correction:
            # An imported item is new here, but its schedule set real doses: only one created
            # in the app carries its creation request.
            async with family_cipher_scope(
                session, supp.family_id, principal, reason=AUDIT_FIXED_REASON, cipher=cipher
            ) as scoped:
                correction = "_creation_request" in decrypt_payload(scoped, supp)
        _record_schedule_change(
            supp,
            current_schedule,
            new_schedule,
            schedule_today(new_schedule, now, today),
            correction=correction,
        )
        supp.schedule = new_schedule.model_dump(mode="json")
        supp.frequency = derived_frequency(new_schedule)
    # Coding system tracks whether a UNII is set (Tier-0); the code itself is in the payload.
    if "unii_code" in fields:
        supp.code_system = "unii" if fields.get("unii_code") else None
    # Reactivating (active -> True) clears the end date so it returns to the live stack.
    # The PREVIOUS period is left intact and a NEW one opens on the item's day —
    # this is the history the two date columns cannot hold.
    if fields.get("active") is True or reactivated:
        if "ended_on" not in fields:
            supp.ended_on = None
        if reactivated:
            if current_span is not None and current_span.ended_on is None:
                current_span.ended_on = max(item_day, current_span.started_on)
            # Restarted ahead of a planned start, it still begins on that day.
            begins = max(item_day, supp.started_on or item_day)
            current_span = await open_span(session, supp, begins, supp.ended_on)
            if supp.started_on is None and "started_on" not in fields:
                supp.started_on = item_day
        elif current_span is not None:
            current_span.ended_on = None
    # Apply an ongoing-course edit to the new period after reactivation. An inactive
    # form may echo this flag; that must not reopen its already recorded stop.
    if fields.get("is_course") is False and supp.active:
        supp.ended_on = None
        if current_span is not None:
            current_span.ended_on = None
    # Deactivating (active -> False) removes its reminders so they stop nudging for
    # something no longer in the stack (reactivating re-arms them from the schedule, below).
    if fields.get("active") is False:
        if was_active and "ended_on" not in fields:
            # A course that already finished keeps its own end.
            supp.ended_on = min(supp.ended_on or item_day, item_day)
        if current_span is not None and (was_active or "ended_on" in fields):
            current_span.ended_on = max(supp.ended_on or item_day, current_span.started_on)
        await clear_reminders(session, supp)
    # A direct edit of the dates adjusts the CURRENT period, never the history.
    if "started_on" in fields:
        if supp.started_on is None:
            if current_span is not None:
                await session.delete(current_span)
                current_span = None
        elif current_span is not None:
            current_span.started_on = supp.started_on
        else:
            current_span = await open_span(session, supp, supp.started_on, supp.ended_on)
    if "ended_on" in fields and fields.get("active") is not False and current_span is not None:
        current_span.ended_on = supp.ended_on
    # Judged on the dates as they now stand: an edit may send only one of them, and a restarted
    # item's period has its own start. Stopping is never refused: before the start, it says the item
    # never began. Nor is an edit that leaves the dates of an already reversed row alone.
    begins = current_span.started_on if current_span is not None else supp.started_on
    if (
        {"started_on", "ended_on"} & fields.keys()
        and not (was_active and fields.get("active") is False)
        and (reactivated or (supp.started_on, supp.ended_on) != (started_before, ended_before))
        and begins is not None
        and supp.ended_on is not None
        and supp.ended_on < begins
    ):
        raise RegimenDatesReversed
    if new_schedule is not None and new_schedule.tz and new_schedule.tz != current_schedule.tz:
        await _pull_back_future_doses(
            session, supp, new_schedule, local_today(new_schedule.tz, now)
        )
    # Reminders are rebuilt only when something they depend on changed: the schedule, a
    # reactivation, a start bound, or a course end date (`recurrence_until`).
    schedule = new_schedule or current_schedule
    until = supp.ended_on if supp.is_course else None
    rearm = (
        supp.active
        and schedule.remind
        and (
            schedule_changed
            or reactivated
            or supp.started_on != started_before
            or until != until_before
        )
    )
    # Tier-1 fields are re-encrypted if any were supplied.
    payload_changes = {k: fields[k] for k in _PAYLOAD_KEYS if k in fields and fields[k] is not None}
    # An explicit null clears an optional field (an omitted one is unchanged: `fields` is
    # exclude_unset). The name is required and its schema rejects null.
    cleared = [k for k in _PAYLOAD_KEYS if k != "name" and k in fields and fields[k] is None]
    # `supply` is not a _PAYLOAD_KEYS member: its own rules apply.
    supply_write = "supply" in fields
    # The item's supply alerts go when its situation changes, it turns private (no
    # background alert may name a private item) or it leaves the stack.
    clear_alerts = fields.get("active") is False or (
        privacy_changed and fields["exclude_from_processing"] is True
    )
    if privacy_changed and fields["exclude_from_processing"] is True:
        # ADR-0061: a device-sealed copy that showed this item goes now.
        await _retire_sealed_supplement(session, supp)
    # We need the current name (for reminder titles) whenever reminders are being
    # replaced; decrypt once if either the payload changed or reminders are re-armed.
    name: str | None = None
    if payload_changes or cleared or rearm or privacy_changed or supply_write:
        async with family_cipher_scope(
            session, supp.family_id, principal, reason="update supplement", cipher=cipher
        ) as scoped:
            current = decrypt_payload(scoped, supp)
            # Old clients re-send the name on every save; only a real rename retitles.
            renamed = "name" in payload_changes and payload_changes["name"] != current.get("name")
            if privacy_changed and supp.exclude_from_processing:
                # Nor does the family's own catalogue, which is not encrypted, keep its copy.
                # The copy has the name the item was added under, which may since have changed.
                added_as = (current.get("_creation_request") or {}).get("name")
                names = {
                    normalize_regimen_name(n)
                    for n in (added_as, current.get("name"), payload_changes.get("name"))
                    if n
                }
                for copy in await session.scalars(
                    select(SupplementCatalogItem).where(
                        SupplementCatalogItem.family_id == supp.family_id,
                        SupplementCatalogItem.kind == supp.kind,
                    )
                ):
                    if normalize_regimen_name(copy.name) in names:
                        await session.delete(copy)
            current.update(payload_changes)
            for k in cleared:
                current.pop(k, None)
            if "intake_timing" in cleared:
                # A legacy row's `with_food` bool reads back as intake_timing "with_food".
                current.pop("with_food", None)
            supply_before = current.get("supply")
            if supply_write:
                requested = fields["supply"]
                clear_alerts |= await apply_supply_settings(
                    session,
                    supp=supp,
                    payload=current,
                    supply=None if requested is None else SupplyIn.model_validate(requested),
                    explicit_null=requested is None,
                    cipher=scoped,
                )
            if (
                payload_changes
                or cleared
                or privacy_changed
                or current.get("supply") != supply_before
            ):
                supp.payload_ciphertext = scoped.encrypt_str(
                    json.dumps(current),
                    context=supp.aad_context("payload_ciphertext"),
                    private=bool(supp.exclude_from_processing),
                )
            name = current.get("name", "Supplement")
            if privacy_changed:
                new_priv = bool(supp.exclude_from_processing)
                intakes = (
                    await session.execute(
                        select(SupplementIntake).where(
                            SupplementIntake.supplement_id == supp.id,
                            SupplementIntake.family_id == supp.family_id,
                            SupplementIntake.dose_ciphertext.is_not(None),
                        )
                    )
                ).scalars()
                for intake in intakes:
                    assert intake.dose_ciphertext is not None  # noqa: S101
                    pt_dose = scoped.decrypt(
                        intake.dose_ciphertext, context=intake.aad_context("dose_ciphertext")
                    )
                    intake.dose_ciphertext = scoped.encrypt(
                        pt_dose, context=intake.aad_context("dose_ciphertext"), private=new_priv
                    )
                stock_events = (
                    await session.execute(
                        select(SupplementStockEvent).where(
                            SupplementStockEvent.supplement_id == supp.id,
                            SupplementStockEvent.family_id == supp.family_id,
                        )
                    )
                ).scalars()
                for sev in stock_events:
                    if sev.quantity_ciphertext:
                        pt_qty = scoped.decrypt(
                            sev.quantity_ciphertext, context=sev.aad_context("quantity_ciphertext")
                        )
                        sev.quantity_ciphertext = scoped.encrypt(
                            pt_qty, context=sev.aad_context("quantity_ciphertext"), private=new_priv
                        )
            if renamed or privacy_changed:
                # Retitle history too: a privacy flip must remove the old name everywhere.
                kept = await session.execute(
                    select(CalendarEvent).where(
                        CalendarEvent.supplement_id == supp.id,
                        CalendarEvent.family_id == supp.family_id,
                    )
                )
                for ev in kept.scalars():
                    ev_priv = bool(ev.exclude_from_processing or supp.exclude_from_processing)
                    ev.title_ciphertext = scoped.encrypt_str(
                        reminder_title(supp, name),
                        context=ev.aad_context("title_ciphertext"),
                        private=ev_priv,
                    )
                    if privacy_changed:
                        if ev.notes_ciphertext:
                            pt_notes = scoped.decrypt_str(
                                ev.notes_ciphertext, context=ev.aad_context("notes_ciphertext")
                            )
                            ev.notes_ciphertext = scoped.encrypt_str(
                                pt_notes,
                                context=ev.aad_context("notes_ciphertext"),
                                private=ev_priv,
                            )
                        if ev.location_ciphertext:
                            pt_loc = scoped.decrypt_str(
                                ev.location_ciphertext,
                                context=ev.aad_context("location_ciphertext"),
                            )
                            ev.location_ciphertext = scoped.encrypt_str(
                                pt_loc,
                                context=ev.aad_context("location_ciphertext"),
                                private=ev_priv,
                            )
    if clear_alerts:
        await clear_supply_alerts(session, supp.family_id, supp.id)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.supplement_update,
        family_id=supp.family_id,
        resource=str(supp.id),
    )
    if rearm:
        await set_reminders(
            session,
            supp=supp,
            schedule=schedule,
            name=name or "Supplement",
            days_before=fields.get("reminder_days_before", events[0][2] if events else 0),
            principal=principal,
            today=_reminder_start(schedule, supp.started_on, today),
            until=until,
            previous_times=_slot_times(current_schedule),
            cipher=cipher,
        )
    elif schedule_changed:
        # Reminders turned off, or the item is inactive: nothing left to nudge for. A logged dose
        # still follows its time, for when they come back.
        await clear_reminders(session, supp)
        retimed = _retimed(_slot_times(current_schedule), _slot_times(schedule))
        for intake in await session.scalars(
            select(SupplementIntake).where(
                SupplementIntake.supplement_id == supp.id,
                SupplementIntake.reminder_time.in_([t for t in retimed if t]),
                SupplementIntake.taken_on >= today - datetime.timedelta(days=1),
            )
        ):
            intake.reminder_time = retimed[intake.reminder_time]
    previous_update = (
        previous_update.replace(tzinfo=datetime.UTC)
        if previous_update.tzinfo is None
        else previous_update
    )
    supp.updated_at = max(
        datetime.datetime.now(datetime.UTC), previous_update + datetime.timedelta(microseconds=1)
    )
    return supp


async def regimen_schedules(
    session: AsyncSession, supps: list[Supplement], today: datetime.date
) -> tuple[
    dict[uuid.UUID, DoseSchedule],
    dict[uuid.UUID, uuid.UUID],
    dict[uuid.UUID, list[str]],
    list[Row[Any]],
]:
    """Each row's effective schedule, its first scheduled reminder event and its reminder clock
    times, and those with a clock time as rows, from ONE query over the rows' scheduled reminder
    events (a pre-0156 row's slot times and weekly weekday come from them). The list and the
    refill-alert worker share it, so an alert projects a supply on the schedule the person's list
    shows."""
    reminder_rows = (
        await session.execute(
            select(
                CalendarEvent.supplement_id,
                CalendarEvent.id,
                CalendarEvent.scheduled_time,
                CalendarEvent.scheduled_for,
                CalendarEvent.recurrence_interval,
                CalendarEvent.recurrence_unit,
                CalendarEvent.recurrence_weekdays,
                CalendarEvent.recurrence_until,
                CalendarEvent.recurrence_count,
            )
            .where(
                CalendarEvent.supplement_id.in_([s.id for s in supps]),
                CalendarEvent.status == EventStatus.scheduled,
            )
            .order_by(CalendarEvent.scheduled_for.asc(), CalendarEvent.scheduled_time.asc())
        )
    ).all()
    reminder_of: dict[uuid.UUID, uuid.UUID] = {}
    reminder_times_of: dict[uuid.UUID, list[str]] = {}
    # A pre-0156 weekly row's weekday is the one its reminder fires on.
    first_event_day: dict[uuid.UUID | None, datetime.date] = {}
    for sid, eid, stime, sday, *_ in reminder_rows:
        reminder_of.setdefault(sid, eid)
        first_event_day.setdefault(sid, sday)
        if _is_clock_time(stime) and stime not in reminder_times_of.setdefault(sid, []):
            reminder_times_of[sid].append(stime)
    schedule_of = {
        s.id: effective_schedule(
            s,
            reminder_times=reminder_times_of.get(s.id, []),
            first_event_day=first_event_day.get(s.id),
            today=today,
        )
        for s in supps
    }
    timed: list[Any] = [row for row in reminder_rows if _is_clock_time(row.scheduled_time)]
    return schedule_of, reminder_of, reminder_times_of, timed


def _occurrences_until(reminder: Row[Any], last: datetime.date) -> set[datetime.date]:
    """The dates a reminder still falls on, from its current one to ``last``. One further behind
    than the bound isn't due yet either: the reminder job moves on by the same number a time."""
    at: Any = SimpleNamespace(**reminder._mapping)
    days: set[datetime.date] = set()
    for _ in range(MAX_RECURRENCE_COUNT):
        if at.scheduled_for > last:
            break
        days.add(at.scheduled_for)
        following = next_occurrence_date(at)
        if following is None:
            break
        at.scheduled_for = following
        if at.recurrence_count is not None:
            at.recurrence_count -= 1
    return days


def reminder_times_by_day(
    reminders: Sequence[Row[Any]], times: list[str], today: datetime.date
) -> dict[datetime.date, list[str]]:
    """The reminder times of each day the phones look at, yesterday's late doses to the week they
    schedule ahead, where they differ from ``times``, the item's as a whole. A cycle has one
    reminder per on-day, so one moved in the calendar changes that day alone."""
    out: dict[datetime.date, list[str]] = {}
    if not reminders:  # paused: ``times`` are the ones its schedule turns on again
        return out
    ahead = [(r, _occurrences_until(r, today + datetime.timedelta(days=6))) for r in reminders]
    for offset in range(-1, 7):
        day = today + datetime.timedelta(days=offset)
        # A reminder already answered has moved on, so today and yesterday also look back.
        found = {
            r.scheduled_time
            for r, days in ahead
            if day in days or (offset <= 0 and day < r.scheduled_for and recurs_from(r, day))
        }
        if found != set(times):
            out[day] = sorted(found)
    return out


async def supply_snapshot(
    session: AsyncSession,
    cipher: FamilyCipher,
    rows: list[tuple[Supplement, dict[str, Any]]],
    *,
    now: datetime.datetime,
    account_tz: str | None,
) -> dict[uuid.UUID, SupplyOut]:
    """The supply ``list_supplements`` would show at ``now`` to a caller in ``account_tz``, for
    the tracked items among ``rows`` (item, decrypted payload), keyed by item: the same
    effective schedule, schedule day, count-day zone, today's doses and course state. For a
    caller holding its own cipher and rows: the portable archive's as-of-export snapshot and
    the demo tick's refill. A zoneless schedule with no valid ``account_tz`` reads ``now``'s
    UTC date."""
    tracked = [(s, p) for s, p in rows if s.tracks_supply]
    if not tracked:
        return {}
    supps = [s for s, _ in tracked]
    today = account_day(account_tz, now)
    schedule_of, _, _, _ = await regimen_schedules(session, supps, today)
    day_of = {sid: schedule_today(schedule, now, today) for sid, schedule in schedule_of.items()}
    doses_today = dict.fromkeys(day_of, 0)
    for sid, taken_on, n in (
        await session.execute(
            select(SupplementIntake.supplement_id, SupplementIntake.taken_on, func.count())
            .where(
                SupplementIntake.supplement_id.in_(list(day_of)),
                SupplementIntake.taken_on.in_(set(day_of.values())),
            )
            .group_by(SupplementIntake.supplement_id, SupplementIntake.taken_on)
        )
    ).all():
        if taken_on == day_of[sid]:
            doses_today[sid] = n
    return await supply_by_supplement(
        session,
        cipher,
        tracked,
        schedules=schedule_of,
        days=day_of,
        count_days_zone={sid: count_day_zone(s, account_tz) for sid, s in schedule_of.items()},
        doses_today=doses_today,
        course_complete={s.id: course_complete(s, day_of[s.id]) for s in supps},
    )


async def list_supplements(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    include_inactive: bool,
    principal: Principal,
    today: datetime.date,
    kind: str | None = None,
    exclude_private: bool = False,
    now: datetime.datetime | None = None,
    *,
    cipher: FamilyCipher | None = None,
    read_only: bool = False,
    account_tz: str | None = None,
    include_supply: bool = True,
    supplement_id: uuid.UUID | None = None,
) -> list[SupplementOut]:
    """``exclude_private`` filters Tier-2 (exclude_from_processing) rows at the SQL
    layer BEFORE decryption — for egress/agent readers (the public API) that must never decrypt a
    "Keep private" regimen item
    (birth control/HRT/PrEP), unlike the normal
    in-app view which shows the owner their own private items.

    Each row's ``doses_today``/``taken_today``/``due_today``, course end and adherence window
    are judged on its schedule's own day at ``now`` (``schedule_today``; default the real
    clock) — the day its reminders and its one-tap doses are dated by; a schedule without a
    timezone keeps the server's ``today``.

    ``read_only`` (a GET that writes nothing after this list) takes the SHARED family crypto
    lock, so concurrent reads of one family don't serialize; other callers keep the writer
    lock they may need afterwards, since a shared lock is never upgraded. An injected
    read-only lease already holds the shared lock, so it implies ``read_only``.

    ``supply`` is filled for tracked items (``supply.supply_by_supplement``, batched).
    ``account_tz`` is the caller's account timezone: a zoneless schedule's counts are dated in
    it, as its ``today`` is. ``include_supply=False`` (the public API, hubs and voice, which
    never show supply) leaves it null without reading the ledger."""
    from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_read_lock

    if cipher is not None and cipher._lease is not None and not cipher._lease.for_write:
        read_only = True
    if read_only:
        await acquire_family_crypto_read_lock(session, family_id)
    else:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    stmt = (
        select(Supplement)
        .where(Supplement.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if member_id is not None:
        stmt = stmt.where(Supplement.member_id == member_id)
    if supplement_id is not None:
        stmt = stmt.where(Supplement.id == supplement_id)
    if kind is not None:
        stmt = stmt.where(Supplement.kind == kind)
    if not include_inactive:
        stmt = stmt.where(Supplement.active.is_(True))
    if exclude_private:
        from app.services.private_egress import (
            SourceRef,
            eligible_processing_sources,
            source_predicate,
        )

        stmt = stmt.where(source_predicate("supplements", family_id=family_id))
        metadata = (
            await session.execute(stmt.with_only_columns(Supplement.id, Supplement.member_id))
        ).all()
        allowed = await eligible_processing_sources(
            session,
            family_id=family_id,
            sources=tuple(SourceRef("supplements", sid, owner_id) for sid, owner_id in metadata),
            member_ids=frozenset(owner_id for _, owner_id in metadata),
        )
        allowed_ids = [ref.source_id for ref in allowed]
        stmt = stmt.where(Supplement.id.in_(allowed_ids))
    supps = list((await session.execute(stmt)).scalars())
    if not supps:
        return []
    ids = [s.id for s in supps]

    schedule_of, reminder_of, reminder_times_of, reminders = await regimen_schedules(
        session, supps, today
    )
    clock_of = {r.id: r.scheduled_time for r in reminders}
    reminders_of: dict[uuid.UUID, list[Row[Any]]] = {}
    for r in reminders:
        reminders_of.setdefault(r.supplement_id, []).append(r)
    # Span history, one query for the whole list (never per row — that would be an N+1).
    spans_of = await spans_by_supplement(session, ids)
    at = now or datetime.datetime.now(datetime.UTC)
    day_of = {sid: schedule_today(schedule, at, today) for sid, schedule in schedule_of.items()}

    # Tier-0 aggregates: doses logged per day, from the earliest row's 30-day window on
    # (counting multiple doses per day, since twice/thrice-daily expects more than one).
    window = datetime.timedelta(days=_ADHERENCE_WINDOW - 1)
    daily_counts: dict[uuid.UUID, dict[datetime.date, int]] = {}
    skipped_today_of: dict[uuid.UUID, int] = {}
    answered_of: dict[uuid.UUID, list[str]] = {}
    for sid, taken_on, event_id, intake_status, n in (
        await session.execute(
            select(
                SupplementIntake.supplement_id,
                SupplementIntake.taken_on,
                SupplementIntake.reminder_event_id,
                SupplementIntake.status,
                func.count(),
            )
            .where(
                SupplementIntake.supplement_id.in_(ids),
                SupplementIntake.taken_on >= min(day_of.values()) - window,
                SupplementIntake.taken_on <= max(day_of.values()),
            )
            .group_by(
                SupplementIntake.supplement_id,
                SupplementIntake.taken_on,
                SupplementIntake.reminder_event_id,
                SupplementIntake.status,
            )
        )
    ).all():
        if intake_status == "taken":
            counts = daily_counts.setdefault(sid, {})
            counts[taken_on] = counts.get(taken_on, 0) + n
        elif taken_on == day_of[sid]:
            skipped_today_of[sid] = skipped_today_of.get(sid, 0) + n
        if event_id in clock_of and taken_on == day_of[sid]:
            answered_of.setdefault(sid, []).extend([clock_of[event_id]] * n)
    doses_today_of = {s.id: daily_counts.get(s.id, {}).get(day_of[s.id], 0) for s in supps}
    complete_of = {s.id: course_complete(s, day_of[s.id]) for s in supps}

    out: list[SupplementOut] = []
    async with family_cipher_scope(
        session, family_id, principal, reason="read supplements", cipher=cipher, for_write=False
    ) as cipher:
        payloads: dict[uuid.UUID, dict[str, Any]] = {}
        for s in supps:
            try:
                payloads[s.id] = decrypt_payload(cipher, s)
            except PRIVATE_UNREADABLE:
                continue
        supps = [s for s in supps if s.id in payloads]
        supply_of = (
            await supply_by_supplement(
                session,
                cipher,
                [(s, payloads[s.id]) for s in supps],
                schedules=schedule_of,
                days=day_of,
                count_days_zone={
                    sid: count_day_zone(schedule, account_tz)
                    for sid, schedule in schedule_of.items()
                },
                # A skipped dose isn't needed from the supply today either.
                doses_today={
                    sid: n + skipped_today_of.get(sid, 0) for sid, n in doses_today_of.items()
                },
                course_complete=complete_of,
            )
            if include_supply
            else {}
        )
        for s in supps:
            p = payloads[s.id]
            schedule, day = schedule_of[s.id], day_of[s.id]
            counts = daily_counts.get(s.id, {})
            # Schedule-aware adherence (shared with the caregiver cron — one definition), over
            # the same schedule this Out shows, in the window ending on the row's own day.
            spans = spans_of.get(s.id, [])
            adherence = compute_adherence(s, counts, day, spans=spans, schedule=schedule)
            # Why there is no figure yet: the same schedule, day and 30-day window — pure, no
            # per-row query.
            availability = _availability(s, spans, schedule, day, adherence)
            # Doses per dose day; null for as-needed (no daily target to meet).
            target = None if schedule.pattern == "as_needed" else len(schedule.slots)
            doses_today = doses_today_of[s.id]
            # Course progress: days_remaining counts down (0 = ends today), null for ongoing
            # meds.
            days_remaining = (
                (s.ended_on - day).days
                if s.is_course and s.ended_on and s.ended_on >= day
                else None
            )
            reminder_times = reminder_times_of.get(s.id, [])
            if not s.active and schedule.remind:
                # A paused item has no reminder events: report the times its schedule re-arms
                # on reactivation, so an old client echoing them isn't read as "reminders off".
                reminder_times = [x.time for x in schedule.slots if x.time]
            out.append(
                SupplementOut(
                    id=s.id,
                    member_id=s.member_id,
                    kind=s.kind,
                    active=s.active,
                    # From the schedule, so a legacy row's drifted string reads consistently.
                    frequency=derived_frequency(schedule),
                    schedule=schedule,
                    is_course=s.is_course,
                    course_complete=complete_of[s.id],
                    days_remaining=days_remaining,
                    started_on=s.started_on,
                    ended_on=s.ended_on,
                    spans=[
                        SupplementSpanOut(started_on=sp.started_on, ended_on=sp.ended_on)
                        for sp in spans
                    ],
                    **regimen_fields(s, p),
                    taken_today=doses_today >= (target or 1),
                    doses_today=doses_today,
                    skipped_today=skipped_today_of.get(s.id, 0),
                    target_per_day=target,
                    due_today=is_dose_day(schedule, day),
                    adherence_30d=adherence,
                    adherence_availability=(
                        AdherenceAvailabilityOut.model_validate(availability)
                        if availability is not None
                        else None
                    ),
                    reminder_times=reminder_times,
                    reminder_times_by_day=reminder_times_by_day(
                        reminders_of.get(s.id, []), reminder_times, day
                    ),
                    reminder_event_id=reminder_of.get(s.id),
                    supply=supply_of.get(s.id),
                    schedule_from=s.schedule_from,
                    answered_times=sorted(answered_of.get(s.id, [])),
                )
            )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.supplement_read,
        family_id=family_id,
    )
    return out


async def log_intake(
    session: AsyncSession,
    *,
    supp: Supplement,
    taken_on: datetime.date,
    source: str,
    principal: Principal,
    taken_at: datetime.datetime | None = None,
    dose: str | None = None,
    status: str = "taken",
    reminder_event_id: uuid.UUID | None = None,
    reminder_time: str | None = None,
    add_only: bool = False,
) -> SupplementIntake:
    """Record one logged dose, taken or skipped. **Decoupled from reminders**: logging never
    resolves, completes, or advances a calendar reminder — it only writes the intake. A
    reminder's per-day "doneness" is computed from intakes instead (see
    ``covered_dose_reminders`` + ``schedule.advance_due_reminders``), which is
    what stops a single dose from ticking off a differently-dated occurrence.

    ``reminder_event_id``: the reminder whose ``taken_on`` occurrence this dose resolves.
    ``reminder_time`` names it by its clock time instead; a dose whose reminder is gone, or
    already has its dose that day, is logged without one.

    One dose answers one reminder: a skip that a taken dose makes wrong (``_replaced_skip``)
    becomes that dose, and a skip of a dose that is already answered adds nothing and returns
    that answer. Either would otherwise count twice and hide the day's next reminder.

    ``add_only``: for a caller that may not change what is stored. Where either rule applies it is
    refused (``DoseAnswered``) and nothing is logged, unless there is no reminder left to hide."""
    from app.security.locks import acquire_family_crypto_lock

    await acquire_family_crypto_lock(session, supp.family_id, blocking=True)
    # Voice can create the regimen and log its first intake in one transaction.
    await session.flush([supp])
    await session.refresh(supp)
    reminder: CalendarEvent | None = None
    if reminder_event_id is not None:
        reminder = await session.get(CalendarEvent, reminder_event_id)
    elif reminder_time is not None:
        reminder = next(
            (
                e
                for e in await _reminders_on(session, supp, taken_on)
                if e.scheduled_time == reminder_time
            ),
            None,
        )
    # Under the family lock, so two doses can't both take one reminder.
    day_doses = list(
        await session.scalars(
            select(SupplementIntake)
            .where(
                SupplementIntake.family_id == supp.family_id,
                SupplementIntake.supplement_id == supp.id,
                SupplementIntake.taken_on == taken_on,
            )
            .order_by(SupplementIntake.created_at, SupplementIntake.id)
        )
    )
    if day_doses and status == "skipped":
        answer = await _answer_to(session, supp, reminder, taken_on, day_doses)
        if answer is not None:
            if add_only:
                raise DoseAnswered
            return answer
    skip: SupplementIntake | None = None
    if status == "taken" and any(d.status == "skipped" for d in day_doses):
        skip = await _replaced_skip(session, supp, reminder, taken_on, day_doses, taken_at)
        if skip is not None:
            if not add_only:
                if reminder is None and skip.reminder_event_id is not None:
                    reminder = await session.get(CalendarEvent, skip.reminder_event_id)
                day_doses.remove(skip)
            elif reminder is not None or await _unanswered_times(session, supp, taken_on):
                raise DoseAnswered
            else:
                skip = None
    if reminder_event_id is None and reminder is not None:
        taken_up = any(_answers(d, reminder, taken_on) for d in day_doses)
        reminder_event_id = None if taken_up else reminder.id
    # The same row, so a phone that sent both offline finds the skip it sent in its next read.
    intake = skip or SupplementIntake(
        family_id=supp.family_id,
        supplement_id=supp.id,
        member_id=supp.member_id,
        taken_on=taken_on,
    )
    intake.taken_at = taken_at
    intake.status = status
    intake.source = source
    intake.reminder_event_id = reminder_event_id
    intake.reminder_on = taken_on if reminder_event_id is not None else None
    intake.reminder_time = (
        reminder.scheduled_time if reminder is not None and reminder_event_id else None
    )
    if skip is not None:
        intake.created_at = func.now()  # a supply count since the skip has not seen this dose
    session.add(intake)
    await session.flush()
    if skip is not None:
        await session.refresh(intake)
    # A differing dose is revealing like the regimen's dose — store it encrypted.
    if dose and dose.strip():
        async with open_family_cipher(
            session, supp.family_id, principal, reason="log supplement dose"
        ) as cipher:
            intake.dose_ciphertext = cipher.encrypt(
                dose.strip().encode(),
                context=intake.aad_context("dose_ciphertext"),
                private=bool(supp.exclude_from_processing),
            )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.supplement_log,
        family_id=supp.family_id,
        resource=str(supp.id),
    )
    return intake


async def _reminders_on(
    session: AsyncSession, supp: Supplement, day: datetime.date
) -> list[CalendarEvent]:
    """The item's live timed reminders for ``day``, one per clock time, earliest first."""
    events = (
        await session.scalars(
            select(CalendarEvent)
            .where(
                CalendarEvent.family_id == supp.family_id,
                CalendarEvent.supplement_id == supp.id,
                CalendarEvent.status == EventStatus.scheduled,
            )
            .order_by(CalendarEvent.id)
        )
    ).all()
    # A cycle has one event per on-day, all at the same clock time. One already rolled on to its
    # next date still answers for the day it left.
    by_time: dict[str, CalendarEvent] = {}
    for event in sorted(events, key=lambda e: e.scheduled_for != day):
        clock = event.scheduled_time
        if clock is None or not _is_clock_time(clock) or clock in by_time:
            continue
        if event.scheduled_for == day or recurs_from(event, day):
            by_time[clock] = event
    return [by_time[clock] for clock in sorted(by_time)]


# A dose logged this long before a reminder is due is that reminder's.
# TWIN: Android notify/DoseAlarms.kt `DOSE_TAKEN_EARLY_MS`, iOS Notify/DoseNotices.swift.
DOSE_TAKEN_EARLY = datetime.timedelta(hours=1)


class DoseAnswered(HTTPException):
    def __init__(self) -> None:
        super().__init__(
            409, "That dose was already logged as taken or skipped. Change it in DossierMD."
        )


def _answers(dose: SupplementIntake, reminder: CalendarEvent, day: datetime.date) -> bool:
    return dose.reminder_event_id == reminder.id and dose.reminder_on == day


async def _answer_to(
    session: AsyncSession,
    supp: Supplement,
    reminder: CalendarEvent | None,
    day: datetime.date,
    doses: Sequence[SupplementIntake],
) -> SupplementIntake | None:
    """The dose that already answers what a skip is for, such as one from a second device whose
    list is out of date: ``reminder``, or without one the whole ``day``. None: still unanswered."""
    if reminder is not None:
        own = next((d for d in doses if _answers(d, reminder, day)), None)
        if own is not None:
            return own
        if (reminder.id, day) not in await covered_dose_reminders(session, [(reminder, day)]):
            return None
    elif (supp.id, day) not in await satisfied_supplement_days(session, {(supp.id, day)}):
        return None
    return next((d for d in reversed(doses) if d.status == "taken"), doses[-1])


async def _unanswered_times(
    session: AsyncSession, supp: Supplement, day: datetime.date
) -> list[str]:
    reminders = await _reminders_on(session, supp, day)
    covered = await covered_dose_reminders(session, [(e, day) for e in reminders])
    return [e.scheduled_time or "" for e in reminders if (e.id, day) not in covered]


async def _replaced_skip(
    session: AsyncSession,
    supp: Supplement,
    reminder: CalendarEvent | None,
    day: datetime.date,
    doses: Sequence[SupplementIntake],
    taken_at: datetime.datetime | None,
) -> SupplementIntake | None:
    """The skip on ``day`` that a dose taken now makes wrong.

    From a reminder: that reminder's own skip, or one that names no reminder and covers it. Logged
    elsewhere, a dose is the skipped one taken after all, unless another dose was due by then or
    within ``DOSE_TAKEN_EARLY``."""
    skips = sorted((d for d in doses if d.status == "skipped"), key=lambda d: d.reminder_time or "")
    if reminder is not None:
        own = next((d for d in doses if _answers(d, reminder, day)), None)
        if own is not None:
            return own if own.status == "skipped" else None
        if (reminder.id, day) not in await covered_dose_reminders(session, [(reminder, day)]):
            return None
        return next((d for d in skips if d.reminder_event_id is None), None)
    schedule = effective_schedule(supp)
    by_then = ""  # without the schedule's zone the time says nothing: better a reminder too many
    if schedule is not None and schedule.tz:
        at = (taken_at or datetime.datetime.now(datetime.UTC)) + DOSE_TAKEN_EARLY
        local = at.astimezone(ZoneInfo(schedule.tz))
        if local.date() >= day:
            by_then = local.strftime("%H:%M") if local.date() == day else "24:00"
    skip = next((d for d in reversed(skips) if (d.reminder_time or "") <= by_then), skips[0])
    unanswered = await _unanswered_times(session, supp, day)
    ((target, _),) = (await _doses_by_day(session, {(supp.id, day)})).values()
    if target - len(doses) > len(unanswered):
        return None  # a dose without a time is still open
    if unanswered and unanswered[0] <= max(by_then, skip.reminder_time or ""):
        return None
    return skip


async def _doses_by_day(
    session: AsyncSession,
    pairs: set[tuple[uuid.UUID, datetime.date]],
    *,
    taken_only: bool = False,
) -> dict[tuple[uuid.UUID, datetime.date], tuple[int, list[uuid.UUID | None]]]:
    """Each ``(supplement_id, date)`` pair's dose target and, per dose logged for that date, the
    reminder it answered (None when it was logged elsewhere). The target is the schedule's dose
    count that day (every slot); as-needed, or a day the schedule expects nothing, asks for one."""
    if not pairs:
        return {}
    sup_ids = {sid for sid, _ in pairs}
    days = {d for _, d in pairs}
    schedules = {
        row.id: effective_schedule(row)
        for row in (
            await session.execute(
                select(
                    Supplement.id,
                    Supplement.schedule,
                    Supplement.frequency,
                    Supplement.started_on,
                    Supplement.created_at,
                ).where(Supplement.id.in_(sup_ids))
            )
        ).all()
    }
    statuses = ("taken",) if taken_only else INTAKE_STATUSES
    logged: dict[tuple[uuid.UUID, datetime.date], list[uuid.UUID | None]] = {}
    for sid, day, event_id in (
        await session.execute(
            select(
                SupplementIntake.supplement_id,
                SupplementIntake.taken_on,
                SupplementIntake.reminder_event_id,
            ).where(
                SupplementIntake.supplement_id.in_(sup_ids),
                SupplementIntake.taken_on.in_(days),
                SupplementIntake.status.in_(statuses),
            )
        )
    ).all():
        logged.setdefault((sid, day), []).append(event_id)
    out: dict[tuple[uuid.UUID, datetime.date], tuple[int, list[uuid.UUID | None]]] = {}
    for sid, day in pairs:
        schedule = schedules.get(sid)
        target = max(1, (expected_doses(schedule, day) if schedule else None) or 1)
        out[(sid, day)] = (target, logged.get((sid, day), []))
    return out


async def satisfied_supplement_days(
    session: AsyncSession,
    pairs: set[tuple[uuid.UUID, datetime.date]],
    *,
    taken_only: bool = False,
) -> set[tuple[uuid.UUID, datetime.date]]:
    """Of the given ``(supplement_id, date)`` pairs, the subset where every dose of that date
    is answered, taken or skipped (decoupled model: doneness comes from intakes, not from
    completing an event). ``taken_only`` leaves the skipped ones out."""
    return {
        pair
        for pair, (target, logged) in (
            await _doses_by_day(session, pairs, taken_only=taken_only)
        ).items()
        if len(logged) >= target
    }


async def covered_dose_reminders(
    session: AsyncSession, reminders: Iterable[tuple[CalendarEvent, datetime.date]]
) -> set[tuple[uuid.UUID, datetime.date]]:
    """Of the given dose reminders, each with the day it is for, the ``(event_id, day)`` pairs that
    a logged dose already covers, taken or skipped. A day whose target is met covers them all.
    Before that, a dose logged from a reminder covers that reminder, and every other dose, which
    names no slot, uses up the day's earliest one, after any slots that have no reminder.

    TWIN: ``doseCover`` (Android notify/DoseAlarms.kt, iOS Notify/DoseNotices.swift)."""
    asked = [(ev, ev.supplement_id, day) for ev, day in reminders if ev.supplement_id is not None]
    doses = await _doses_by_day(session, {(sid, day) for _, sid, day in asked})
    # Only a day that is part done needs the item's other reminders.
    part_done = {sid for (sid, _), (n, logged) in doses.items() if 0 < len(logged) < n}
    answered_ids = {i for _, logged in doses.values() for i in logged if i is not None}
    others: dict[uuid.UUID | None, list[CalendarEvent]] = {}
    if part_done:
        for other in (
            await session.scalars(
                select(CalendarEvent).where(
                    CalendarEvent.supplement_id.in_(part_done),
                    or_(
                        CalendarEvent.status == EventStatus.scheduled,
                        # A course's last reminder is completed by the dose it logged.
                        CalendarEvent.id.in_(answered_ids),
                    ),
                )
            )
        ).all():
            if _is_clock_time(other.scheduled_time):
                others.setdefault(other.supplement_id, []).append(other)
    covered: set[tuple[uuid.UUID, datetime.date]] = set()
    for event, sid, day in asked:
        target, logged = doses[(sid, day)]
        if len(logged) >= target or event.id in logged:
            covered.add((event.id, day))
            continue
        # A cycle has one event per on-day: only this day's count.
        time_of = {
            e.id: e.scheduled_time or ""
            for e in others.get(sid, [])
            if e.id == event.id or e.id in logged or e.scheduled_for == day or recurs_from(e, day)
        }
        answered = [time_of[i] for i in logged if i is not None and i in time_of]
        if event.scheduled_time in answered:
            covered.add((event.id, day))
            continue
        left = sorted(set(time_of.values()) - set(answered))
        untimed = max(0, target - len(set(time_of.values())))
        if event.scheduled_time in left[: max(0, len(logged) - len(answered) - untimed)]:
            covered.add((event.id, day))
    return covered


async def search_catalog(
    session: AsyncSession,
    family_id: uuid.UUID,
    query: str,
    limit: int = 30,
    kind: str | None = None,
) -> list[tuple[SupplementCatalogItem, bool]]:
    """Family + global catalogue search. Below three characters only bounded suggestions
    (family + curated ``seed``) are searched, never the DSLD import."""
    q, body = literal_catalogue_query(query)
    kind_filter = SupplementCatalogItem.kind == kind if kind is not None else None
    text_filter = (
        func.lower(SupplementCatalogItem.name).like(f"%{body}%", escape=LIKE_ESCAPE) if q else None
    )
    if catalogue_is_short(query):
        candidates = suggestion_candidate_ids(
            SupplementCatalogItem, family_id, kind_filter, text_filter
        )
        stmt = select(SupplementCatalogItem).where(SupplementCatalogItem.id.in_(candidates))
    else:
        stmt = select(SupplementCatalogItem).where(
            or_(
                SupplementCatalogItem.family_id.is_(None),
                SupplementCatalogItem.family_id == family_id,
            )
        )
        for clause in (kind_filter, text_filter):
            if clause is not None:
                stmt = stmt.where(clause)
    stmt = stmt.order_by(
        SupplementCatalogItem.family_id.is_(None), SupplementCatalogItem.name
    ).limit(limit)
    async with catalogue_statement_budget(session):
        rows = list((await session.execute(stmt)).scalars())
    return [(item, item.family_id is not None) for item in rows]


def regimen_fields(s: Supplement, p: dict[str, Any]) -> dict[str, Any]:
    """Canonical decrypted identity/dose fields shared by live and explanation reads."""
    return dict(
        name=p.get("name", "Supplement"),
        brand=p.get("brand"),
        dose=p.get("dose"),
        dose_unit=p.get("dose_unit"),
        form=p.get("form"),
        timing=p.get("timing"),
        # Back-compat: old rows stored a `with_food` bool.
        intake_timing=p.get("intake_timing") or ("with_food" if p.get("with_food") else None),
        route=p.get("route"),
        prescriber=p.get("prescriber"),
        source_url=p.get("source_url"),
        notes=p.get("notes"),
        storage=p.get("storage"),
        # Explicit per-dose nutrients win; else derive from the name + dose so a
        # "Vitamin C 500 mg" counts toward the micronutrient view without manual entry.
        nutrients=p.get("nutrients")
        or derive_supplement_nutrients(p.get("name"), p.get("dose"), p.get("dose_unit")),
        # Structured identity. Class is always populated: stored override, else
        # nutritional name derivation only for supplements; medications default to Other.
        supplement_class=_effective_class(s.kind, p.get("supplement_class"), p.get("name")),
        code_system=s.code_system,
        unii_code=p.get("unii_code"),
        unii_display=p.get("unii_display"),
        exclude_from_processing=s.exclude_from_processing,
    )


async def _retire_sealed_supplement(session: AsyncSession, row: Supplement) -> None:
    from app.services.outward import retire_sealed_for_sources
    from app.services.private_egress import SourceRef as EgressSource

    await retire_sealed_for_sources(
        session,
        family_id=row.family_id,
        refs=[EgressSource("supplements", row.id, row.member_id)],
    )


async def delete_supplement(session: AsyncSession, row: Supplement) -> None:
    """Canonical delete: remove derived explanations in the same transaction."""
    from app.schemas.record_explanations import SourceRef
    from app.services.record_explanations.lifecycle import invalidate_source

    await invalidate_source(session, row.family_id, SourceRef(kind="supplement", id=row.id))
    await _retire_sealed_supplement(session, row)
    # A notification's source_record_id has no FK, so its supply alerts would outlive it.
    await clear_supply_alerts(session, row.family_id, row.id)
    await session.delete(row)
