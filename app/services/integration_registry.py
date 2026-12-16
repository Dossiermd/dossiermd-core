"""The canonical registry of external health integrations + their on/off gating.

An integration (Withings, Dexcom, LibreView CGM, Health Connect, …) is enabled or
disabled — for everyone, a subset of users, or by country — through a **feature flag**
keyed ``integration_<key>``. This reuses the whole targeting engine
(``app/services/feature_flags.py``) unchanged: no new model, no migration. This module
is the ONE list of what integrations exist; the admin console renders it, the connect
endpoints gate on it (``integration_enabled_for``), and the patient clients hide a
disabled integration's card.

Two axes an operator sees per integration:
- **enabled** (the flag): whether it's *offered* to a given user cohort. Operator-tunable.
- **configured**: whether the operator's server-side prerequisites are present (OAuth
  client id/secret in env). Enabling the flag alone is not
  enough for a cloud-OAuth provider that still needs credentials — the admin UI surfaces
  this so the two aren't confused.
"""

from __future__ import annotations

import datetime
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.feature_flag import FeatureFlag
from app.models.user import User
from app.services import oauth_health
from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy

# Feature-flag key prefix. `integration_withings`, `integration_libreview`, … — a namespace
# so the integration switches are easy to tell apart from product-feature flags.
FLAG_PREFIX = "integration_"


@dataclass(frozen=True)
class IntegrationDef:
    key: str  # stable slug (matches the oauth_health provider key where applicable)
    label: str  # display name
    category: str  # "wearable" | "cgm" | "platform" | "import"
    description: str
    platforms: tuple[str, ...]  # ("web", "android", "ios")
    # The oauth_health server-pull provider key, when this integration is a cloud OAuth sync.
    provider: str | None = None
    # False = registered so an operator can pre-configure targeting, but no connector ships yet
    # (its card never renders on a client, so the flag is inert until the connector lands).
    available: bool = True
    # True = a connector that shipped and was then switched off in code (Strava, 2026-10-09):
    # its flag is forced off, nobody can connect it and no existing connection syncs, whatever
    # an operator's flag row says. Kept apart from `available`, which planned entries also lack
    # and whose flags a client may still read (iOS reads integration_apple_health). An operator
    # with their own vendor credentials can lift it (DM_ENABLE_SWITCHED_OFF_CONNECTORS),
    # so callers read `is_switched_off`/`is_available`, never these two fields.
    switched_off: bool = False
    # How often the background sweep (every 15 min) syncs a row of this provider. Longer for a
    # provider whose API budget would otherwise run out (Polar: 6 requests a sync against
    # AccessLink's +100 requests per user per day).
    sync_interval_minutes: int = 15
    # Covered kinds the cloud can only fetch once a sync confirmed the vendor-side registration
    # (Integration.registration_confirmed_at): their coverage starts there and is absent until then.
    registration_anchored: tuple[str, ...] = ()
    # Whether a missing flag row offers this integration. Kept separate from `available` because
    # a connector can ship while remaining rollout-gated (Polar).
    offer_default: bool = True
    # Validation status, independent of availability, targeting and server credentials.
    beta: bool = False
    # The provider labels the phones stamp in `source_app` for this provider's own app(s)
    # (Android/iOS `healthConnectOriginLabel`). Cloud/device precedence.
    device_origins: tuple[str, ...] = ()
    # Data kind -> (backfill days, first date the fetcher emitted it, or None for older kinds).
    # A kind is a MetricType value, "other:<custom_metric>", "sleep" or "workouts". Phone rows
    # of a covered kind are dropped, so NEVER list a kind the fetcher doesn't emit. Pinned by
    # tests/test_device_precedence.py test_cloud_covers_match_what_each_fetcher_emits.
    cloud_covers: dict[str, tuple[int, datetime.date | None]] = field(
        default_factory=dict, hash=False
    )
    # Fetch-endpoint name (as recorded in FetchResult.failures / unavailable) -> the covered
    # kinds it supplies. A kind whose endpoint the last pull found unavailable is not covered.
    endpoint_kinds: dict[str, tuple[str, ...]] = field(default_factory=dict, hash=False)
    # Scope-optional endpoints: uncovered until the first complete pull and during partial pulls.
    scope_optional: tuple[str, ...] = ()


# What each cloud connector fetches (phases 1-6), per fetch endpoint, and how far its first
# pull reaches back (90 = oauth_health._MAX_LOOKBACK_DAYS). Endpoint names are the ones the
# fetchers record in FetchResult.failures / unavailable.
_PULL_DAYS = 90
# A new kind cannot claim history before its fetcher shipped. Future kinds need a floor
# here or a cursor reset; no per-connection migration.
_TYPED_KIND_SINCE = {
    "oura": {"sleep": datetime.date(2026, 10, 9), "workouts": datetime.date(2026, 10, 9)},
    "strava": {"workouts": datetime.date(2026, 10, 9)},
    "polar": {"sleep": datetime.date(2026, 10, 9), "workouts": datetime.date(2026, 10, 9)},
}


def _covers(
    endpoints: dict[str, tuple[str, ...]],
    overrides: dict[str, int] | None = None,
    *,
    since: dict[str, datetime.date] | None = None,
) -> dict[str, tuple[int, datetime.date | None]]:
    """Every covered kind's first-pull reach and optional introduction floor."""
    return {
        kind: ((overrides or {}).get(kind, _PULL_DAYS), (since or {}).get(kind))
        for kinds in endpoints.values()
        for kind in kinds
    }


# Withings also emits heart_rate: spot pulse at a weigh-in or BP reading, never a watch's
# heart-rate series, so it covers nothing (tests/test_device_precedence.py NOT_COVERED).
_WITHINGS_ENDPOINTS: dict[str, tuple[str, ...]] = {
    "measure": (
        "weight",
        "height",
        "oxygen_saturation",
        "temperature",
        "vo2max",
        "blood_pressure",
        "other:body_fat",
        "other:fat_free_mass",
        "other:fat_mass",
        "other:muscle_mass",
        "other:body_water",
        "other:bone_mass",
        "other:pulse_wave_velocity",
    ),
}
_DEXCOM_ENDPOINTS: dict[str, tuple[str, ...]] = {"egvs": ("blood_glucose",)}
_OURA_ENDPOINTS: dict[str, tuple[str, ...]] = {
    "heartrate": ("heart_rate",),
    "daily_activity": ("steps",),
    "daily_spo2": ("oxygen_saturation",),
    "daily_readiness": ("other:temperature_deviation",),
    "sleep": ("hrv", "resting_heart_rate", "respiratory_rate", "sleep"),
    "vO2_max": ("vo2max",),
    "workout": ("workouts",),
}
# The legacy Fitbit Web API (turned off 2026-10-30): exactly what the current fetcher emits.
# The Google Health migration replaces these with its own endpoints and coverage.
_FITBIT_ENDPOINTS: dict[str, tuple[str, ...]] = {
    "body/log/weight": ("weight", "bmi"),
    "activities/steps": ("steps",),
    "activities/heart": ("resting_heart_rate",),
    "hrv": ("hrv",),
    "spo2": ("oxygen_saturation",),
    "br": ("respiratory_rate",),
    "activities/calories": ("calories_burned",),
    "cardioscore": ("vo2max",),
}
_STRAVA_ENDPOINTS: dict[str, tuple[str, ...]] = {"activities": ("workouts",)}
# The spo2 endpoint also emits the HRV of the SpO2 spot test: not the app's HRV series, so
# hrv is not covered (NOT_COVERED). Sleep discovery serves 28 days; exercises are the uploads
# of the last 30 days after AccessLink registration, so workouts are registration-anchored.
_POLAR_ENDPOINTS: dict[str, tuple[str, ...]] = {
    "continuous-heart-rate": ("heart_rate",),
    "spo2": ("oxygen_saturation",),
    "body-temperature": ("temperature", "other:skin_temperature"),
    "sleep-skin-temperature": ("other:skin_temperature", "other:temperature_deviation"),
    "polar_sleep": ("sleep",),
    "polar_exercises": ("workouts",),
}


# The functional union across the three integration mechanisms (OAuth server-pull,
# LibreView CGM, on-device platform sync + file import). Adding a new integration is one
# entry here + (for a real connector) the underlying service.
INTEGRATIONS: list[IntegrationDef] = [
    IntegrationDef(
        "withings",
        "Withings",
        "wearable",
        "Scales, blood-pressure monitors, watches — weight, body composition and vitals via OAuth.",
        ("web", "android"),
        provider="withings",
        device_origins=("Withings",),
        cloud_covers=_covers(_WITHINGS_ENDPOINTS),
        endpoint_kinds=_WITHINGS_ENDPOINTS,
        beta=True,
    ),
    IntegrationDef(
        "oura",
        "Oura Ring",
        "wearable",
        # Main nights/stages and workouts use the canonical activity seams alongside vitals.
        "Main-night sleep with stages and workouts, HRV, resting heart rate, breathing rate, "
        "SpO₂ and activity — cloud sync via OAuth.",
        ("web", "android"),
        provider="oura",
        device_origins=("Oura",),
        cloud_covers=_covers(_OURA_ENDPOINTS, since=_TYPED_KIND_SINCE["oura"]),
        endpoint_kinds=_OURA_ENDPOINTS,
        scope_optional=("daily_spo2", "vO2_max", "workout"),
        beta=True,
    ),
    IntegrationDef(
        "fitbit",
        "Fitbit",
        "wearable",
        "Activity, heart rate, HRV, SpO₂, breathing rate and weight — cloud sync via Fitbit's "
        "legacy Web API, which is turned off on 30 October 2026; connections then show as "
        "discontinued.",
        ("web", "android"),
        provider="fitbit",
        device_origins=("Fitbit",),
        cloud_covers=_covers(_FITBIT_ENDPOINTS),
        endpoint_kinds=_FITBIT_ENDPOINTS,
        scope_optional=("hrv", "spo2", "br", "cardioscore"),
        beta=True,
    ),
    IntegrationDef(
        "dexcom",
        "Dexcom",
        "cgm",
        "Continuous glucose monitor — cloud sync via OAuth.",
        ("web", "android"),
        provider="dexcom",
        device_origins=("Dexcom",),
        cloud_covers=_covers(_DEXCOM_ENDPOINTS),
        endpoint_kinds=_DEXCOM_ENDPOINTS,
        beta=True,
    ),
    IntegrationDef(
        "libreview",
        "FreeStyle Libre (LibreView)",
        "cgm",
        # Phone-only ON PURPOSE. The pull runs on the user's own device, from their own IP, with
        # the LibreView password sealed in the platform keystore — never on the server. The web
        # app offers no connect form (only the credential-free CSV history import), so "web" is
        # not listed here.
        "Abbott FreeStyle Libre CGM pulled from LibreLinkUp, on the phone app "
        "(the password never leaves the device).",
        ("android", "ios"),
    ),
    IntegrationDef(
        "health_connect",
        "Health Connect",
        "platform",
        "On-device Android health platform — steps, heart rate, sleep and more.",
        ("android",),
    ),
    IntegrationDef(
        "samsung_health",
        "Samsung Health",
        "platform",
        "Samsung Health via Health Connect (on-device) — steps, heart rate, sleep and more. "
        "Readings are attributed to Samsung Health.",
        ("android",),
    ),
    IntegrationDef(
        "apple_health",
        "Apple Health",
        "platform",
        "On-device iOS health platform sync (native iOS app to follow).",
        ("ios",),
        available=False,
        offer_default=False,
    ),
    IntegrationDef(
        "file_import",
        "File import",
        "import",
        "Upload a health export and import its readings — 7 formats: Apple Health, "
        "Google Fit, Fitbit, Garmin Connect, Dexcom (Clarity), LibreView, or a generic CSV. "
        "One-off and file-based; the ongoing automated connectors are the other entries here.",
        ("web", "android", "ios"),
    ),
    IntegrationDef(
        "strava",
        "Strava",
        "wearable",
        "Runs, rides and workouts — cloud sync via OAuth, incl. GPS routes.",
        ("web", "android", "ios"),
        provider="strava",
        device_origins=("Strava",),
        cloud_covers=_covers(_STRAVA_ENDPOINTS, since=_TYPED_KIND_SINCE["strava"]),
        endpoint_kinds=_STRAVA_ENDPOINTS,
        beta=True,
        # Switched off (owner, 2026-10-09): Strava's limits are app-wide (1,000 reads/day) and
        # more than ten athletes needs Strava's app review. The connector code is kept, and a
        # self-hoster with their own Strava app lifts this (DM_ENABLE_SWITCHED_OFF_CONNECTORS).
        available=False,
        switched_off=True,
    ),
    IntegrationDef(
        "polar",
        "Polar",
        "wearable",
        # Describe only what we actually import, per the Oura card lesson.
        "Heart rate, HRV, SpO₂, temperature, sleep and exercises — cloud sync via OAuth.",
        ("web", "android", "ios"),
        provider="polar",
        device_origins=("Polar",),
        cloud_covers=_covers(
            _POLAR_ENDPOINTS, {"sleep": 28, "workouts": 30}, since=_TYPED_KIND_SINCE["polar"]
        ),
        endpoint_kinds=_POLAR_ENDPOINTS,
        registration_anchored=("workouts",),
        # ~6 requests a sync x 12 a day = 72, inside AccessLink's +100 per user per day, so the
        # app-wide limit holds at any user count (it ran out at ~10 users on the 15-min sweep).
        sync_interval_minutes=120,
        offer_default=False,
        beta=True,
    ),
    IntegrationDef(
        "whoop",
        "WHOOP",
        "wearable",
        "Recovery, strain and sleep — cloud sync via OAuth (connector planned).",
        ("web", "android"),
        provider="whoop",
        available=False,
        offer_default=False,
    ),
    IntegrationDef(
        "garmin",
        "Garmin Connect",
        "wearable",
        "Activity, sleep and heart rate — cloud sync via OAuth (connector planned; "
        "Garmin exports import today via File import).",
        ("web", "android"),
        provider="garmin",
        available=False,
        offer_default=False,
    ),
]

_BY_KEY: dict[str, IntegrationDef] = {d.key: d for d in INTEGRATIONS}


def flag_key(key: str) -> str:
    """The feature-flag key for an integration slug."""
    return f"{FLAG_PREFIX}{key}"


def get_integration(key: str) -> IntegrationDef | None:
    return _BY_KEY.get(key)


def _switch_lifted(defn: IntegrationDef) -> bool:
    """An operator turned a switched-off connector back on: its key is listed in
    ``DM_ENABLE_SWITCHED_OFF_CONNECTORS`` AND its provider's client id and secret are set."""
    return (
        defn.key in get_settings().enable_switched_off_connectors
        and defn.provider is not None
        and oauth_health.is_enabled(defn.provider)
    )


def is_switched_off(key: str) -> bool:
    """Whether this connector is switched off in code (and not lifted by the operator):
    never offered, connected or synced. Read this, never ``IntegrationDef.switched_off``."""
    defn = get_integration(key)
    return defn is not None and defn.switched_off and not _switch_lifted(defn)


def is_available(defn: IntegrationDef) -> bool:
    """Whether a connector ships on this server: ``available``, or a switched-off connector the
    operator turned back on. Read this, never ``IntegrationDef.available``."""
    return defn.available or (defn.switched_off and _switch_lifted(defn))


def sync_interval(key: str) -> datetime.timedelta:
    """How long the background sweep waits between syncs of one row of this provider."""
    defn = get_integration(key)
    return datetime.timedelta(minutes=defn.sync_interval_minutes if defn is not None else 15)


def integration_configured(defn: IntegrationDef) -> bool:
    """Whether the shipped connector's operator prerequisites are present.
    (Enabling the flag is availability/targeting; this is the config the connector needs.)"""
    if defn.provider and defn.provider in oauth_health.PROVIDERS:
        return oauth_health.is_enabled(defn.provider)
    # LibreView pulls on the phone, independently of the legacy server-pull switch.
    # Platform sync + file import need no operator credentials — configured iff shipped.
    return is_available(defn)


async def ensure_integration_flags(session: AsyncSession) -> None:
    """Idempotently create a ``integration_<key>`` flag row for every integration that
    doesn't have one, so the admin console always shows the full set. Each row uses the
    registry's offer default, which can keep a shipped connector rollout-gated. Caller owns
    the commit."""
    existing = {k for (k,) in (await session.execute(select(FeatureFlag.key))).all()}
    for defn in INTEGRATIONS:
        fk = flag_key(defn.key)
        if fk not in existing:
            session.add(
                FeatureFlag(
                    key=fk,
                    description=f"Integration: {defn.label}",
                    default_enabled=defn.offer_default,
                    rules={},
                )
            )


async def integration_enabled_for(
    session: AsyncSession, key: str, user: User, *, family_id: uuid.UUID
) -> bool:
    return (
        await evaluate_target_policy(
            session,
            PolicyActor(user.id),
            family_id,
            flag_key(key),
            PolicyAction("read", "integration"),
        )
    ).allowed


__all__ = [
    "FLAG_PREFIX",
    "IntegrationDef",
    "INTEGRATIONS",
    "flag_key",
    "get_integration",
    "integration_configured",
    "ensure_integration_flags",
    "integration_enabled_for",
    "is_available",
    "is_switched_off",
    "sync_interval",
]
