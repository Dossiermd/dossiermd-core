# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""Constants and the metric -> Home Assistant sensor mapping.

Deliberately **pure Python — no `homeassistant` imports** — so the mapping can be
imported and drift-checked by a plain pytest run in this repo (see
`tests/test_home_assistant_integration.py`), which has no Home Assistant install.
`sensor.py` converts the string device/state classes here into HA enums.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from urllib.parse import urlparse

DOMAIN = "dossiermd"

API_PREFIX = "/api/v1"

CONF_BASE_URL = "base_url"
CONF_API_KEY = "api_key"

# Every entity belongs to a person, and the roster comes from `GET /members`, so this
# scope is the one hard requirement — a key without it sets up to an empty integration.
REQUIRED_SCOPE = "profile:read"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_CALENDAR_DAYS = "calendar_days"
CONF_ACTIVE_DAYS = "active_days"

# The public API's per-token budget is 60 requests/minute (DM_API_RATE_PER_MINUTE).
# A refresh costs ~5 requests, so 10 minutes is comfortable for several members while
# still feeling live; 1 minute is the floor we allow.
DEFAULT_SCAN_INTERVAL = 10
MIN_SCAN_INTERVAL = 1
DEFAULT_CALENDAR_DAYS = 60
DEFAULT_ACTIVE_DAYS = 365

# Service names.
SERVICE_LOG_MEASUREMENT = "log_measurement"
SERVICE_LOG_DOSE = "log_dose"
SERVICE_CREATE_EVENT = "create_event"

ATTR_MEMBER = "member"
ATTR_METRIC = "metric"
ATTR_CUSTOM_METRIC = "custom_metric"
ATTR_VALUE = "value"
ATTR_VALUE2 = "value2"
ATTR_UNIT = "unit"
ATTR_MEASURED_AT = "measured_at"
ATTR_NOTES = "notes"
ATTR_SOURCE = "source"
ATTR_SUPPLEMENT = "supplement"
ATTR_DOSE = "dose"
ATTR_TITLE = "title"
ATTR_DATE = "date"
ATTR_TIME = "time"
ATTR_EVENT_TYPE = "event_type"
ATTR_LOCATION = "location"
ATTR_REMINDER_DAYS_BEFORE = "reminder_days_before"

# Readings pushed from Home Assistant are stamped as coming from a device, matching
# what they are: a connected scale / BP cuff / thermometer relayed by an automation.
SOURCE_DEVICE = "device"

# Lab result flags that mean "a clinician would look twice".
ABNORMAL_LAB_FLAGS = frozenset({"low", "high", "critical", "abnormal"})


@dataclass(frozen=True)
class MetricSpec:
    """How one DossierMD metric surfaces as a Home Assistant sensor.

    `device_class` is only applied when the reading's (normalised) unit is one HA
    accepts for that class — otherwise HA rejects the state. An unknown unit
    degrades to a plain numeric sensor rather than an unavailable entity.
    """

    label: str
    device_class: str | None = None
    allowed_units: frozenset[str] = field(default_factory=frozenset)
    icon: str | None = None
    precision: int = 1
    # For two-valued readings (blood pressure): the label of the sensor built from
    # `value2`. None means the metric has a single value.
    secondary_label: str | None = None


_MASS_UNITS = frozenset({"kg", "g", "mg", "µg", "lb", "oz", "st"})
_LENGTH_UNITS = frozenset({"km", "m", "cm", "mm", "mi", "yd", "in", "ft"})
_TEMPERATURE_UNITS = frozenset({"°C", "°F", "K"})
_GLUCOSE_UNITS = frozenset({"mg/dL", "mmol/L"})
_DURATION_UNITS = frozenset({"d", "h", "min", "s", "ms"})

# Keys are `app.models.measurement.MetricType` values. `other` is deliberately absent:
# custom metrics are named by the user and rendered generically (see GENERIC_SPEC).
METRIC_SPECS: dict[str, MetricSpec] = {
    "weight": MetricSpec("Weight", "weight", _MASS_UNITS, "mdi:scale-bathroom", precision=1),
    "height": MetricSpec("Height", "distance", _LENGTH_UNITS, "mdi:human-male-height", precision=1),
    "bmi": MetricSpec("BMI", icon="mdi:human", precision=1),
    # HA's `pressure` device class means atmospheric pressure — semantically wrong for a
    # cuff reading and it would invite unit conversion, so BP stays a plain mmHg sensor.
    "blood_pressure": MetricSpec(
        "Blood pressure systolic",
        icon="mdi:heart-pulse",
        precision=0,
        secondary_label="Blood pressure diastolic",
    ),
    "heart_rate": MetricSpec("Heart rate", icon="mdi:heart-pulse", precision=0),
    "blood_glucose": MetricSpec(
        "Blood glucose",
        "blood_glucose_concentration",
        _GLUCOSE_UNITS,
        "mdi:water-outline",
        precision=1,
    ),
    "temperature": MetricSpec(
        "Temperature", "temperature", _TEMPERATURE_UNITS, "mdi:thermometer", precision=1
    ),
    "oxygen_saturation": MetricSpec("Oxygen saturation", icon="mdi:lungs", precision=0),
    "respiratory_rate": MetricSpec("Respiratory rate", icon="mdi:lungs", precision=0),
    "waist": MetricSpec("Waist", "distance", _LENGTH_UNITS, "mdi:tape-measure", precision=1),
    "hip": MetricSpec("Hip", "distance", _LENGTH_UNITS, "mdi:tape-measure", precision=1),
    "head_circumference": MetricSpec(
        "Head circumference", "distance", _LENGTH_UNITS, "mdi:tape-measure", precision=1
    ),
    "peak_flow": MetricSpec("Peak flow", icon="mdi:air-filter", precision=0),
    "inr": MetricSpec("INR", icon="mdi:water-opacity", precision=1),
    "steps": MetricSpec("Steps", icon="mdi:walk", precision=0),
    # Wearable-derived. HRV is split by measurement method (RMSSD vs SDNN) exactly as the
    # backend enum splits it — they are different statistics and must not share a sensor.
    # No HA device class fits any of these (ms of HRV is not a `duration` a user wants
    # converted to hours, and there is no VO2/energy-rate class), so they stay plain
    # numeric sensors carrying their own unit.
    "hrv": MetricSpec("HRV (RMSSD)", icon="mdi:heart-pulse", precision=0),
    "hrv_sdnn": MetricSpec("HRV (SDNN)", icon="mdi:heart-pulse", precision=0),
    "resting_heart_rate": MetricSpec("Resting heart rate", icon="mdi:heart", precision=0),
    "vo2max": MetricSpec("VO2 max", icon="mdi:lungs", precision=1),
    "calories_burned": MetricSpec("Calories burned", icon="mdi:fire", precision=0),
    "active_calories": MetricSpec("Active calories", icon="mdi:fire", precision=0),
    "cigarettes": MetricSpec("Cigarettes", icon="mdi:smoking", precision=0),
    "alcohol_units": MetricSpec("Alcohol units", icon="mdi:glass-wine", precision=1),
    # Stored in minutes (web/src/lib/schedule.ts agrees), which is one of HA's duration
    # units — so the device class applies and HA renders/converts it as a real duration.
    "screen_time": MetricSpec(
        "Screen time", "duration", _DURATION_UNITS, "mdi:cellphone-lock", precision=0
    ),
}

# Custom (`metric_type == "other"`) series and any metric added to the backend before
# this map catches up: a plain numeric sensor carrying whatever unit the reading has.
GENERIC_SPEC = MetricSpec("Reading", icon="mdi:chart-line", precision=2)

# Free-text units get normalised to HA's canonical spelling before the allowed-unit
# check, so "c"/"celsius"/"C" all land on "°C" instead of silently losing the device
# class (and with it HA's unit conversion and history graphs).
_UNIT_ALIASES: dict[str, str] = {
    "c": "°C",
    "celsius": "°C",
    "degc": "°C",
    "f": "°F",
    "fahrenheit": "°F",
    "degf": "°F",
    "k": "K",
    "kgs": "kg",
    "kilograms": "kg",
    "kilogram": "kg",
    "lbs": "lb",
    "pounds": "lb",
    "pound": "lb",
    "stone": "st",
    "stones": "st",
    "grams": "g",
    "gram": "g",
    "centimeters": "cm",
    "centimetres": "cm",
    "meters": "m",
    "metres": "m",
    "inches": "in",
    "inch": "in",
    "feet": "ft",
    "foot": "ft",
    "mmol/l": "mmol/L",
    "mmoll": "mmol/L",
    "mg/dl": "mg/dL",
    "mgdl": "mg/dL",
    "bpm": "bpm",
    "percent": "%",
    "minutes": "min",
    "mins": "min",
    # Deliberately NO bare "m" -> "min": "m" is metres for height/waist/hip, and aliasing
    # it to minutes would silently break every length series.
    "hours": "h",
    "hrs": "h",
    "hr": "h",
    "seconds": "s",
    "secs": "s",
}


def normalize_base_url(raw: str) -> str:
    """Accept what a user is likely to paste and produce the API root.

    `https://dossiermd.example.com`, a trailing slash, or a URL they already appended
    `/api/v1` to all resolve to the same base — a copy-paste from the docs must not
    silently produce `/api/v1/api/v1`. Raises `ValueError` on anything that is not an
    http(s) address.
    """
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("empty URL")
    # Decide about the scheme BEFORE stripping slashes: rstrip("/") turns a bare
    # "https://" into "https:", which then looks scheme-less and would be "fixed" into
    # the nonsense host "https://https:".
    if "://" not in cleaned:
        cleaned = f"https://{cleaned}"
    cleaned = cleaned.rstrip("/")
    for suffix in (API_PREFIX, "/v1"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)]
            break
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("not an http(s) URL")
    # Every request is this base plus a path, and carries the API key: a query or fragment
    # would swallow the path (`?x=` + `/api/v1/me`), and credentials in the address are
    # never what the person meant to send.
    if parsed.query or parsed.fragment or parsed.params or "?" in cleaned or "#" in cleaned:
        raise ValueError("the address must not have a query or fragment")
    if "@" in parsed.netloc:
        raise ValueError("the address must not carry a user name or password")
    return cleaned.rstrip("/")


def normalize_unit(unit: str | None) -> str | None:
    """Map a free-text DossierMD unit onto Home Assistant's canonical spelling.

    DossierMD stores units as free text (a custom metric can carry anything), while HA
    matches units against a fixed set per device class. Unknown units pass through
    unchanged — they become the sensor's unit verbatim with no device class.
    """
    if unit is None:
        return None
    cleaned = unit.strip()
    if not cleaned:
        return None
    return _UNIT_ALIASES.get(cleaned.lower().replace("°", "deg").replace(" ", ""), cleaned)


def spec_for(metric_type: str) -> MetricSpec:
    """The sensor spec for a metric, falling back to a generic numeric sensor so a
    metric added to the backend still surfaces (unlabelled but working) here."""
    return METRIC_SPECS.get(metric_type, GENERIC_SPEC)


def series_key(measurement: dict) -> str:
    """Stable identity of one series within a family: the tuple the backend's
    `/measurements/latest` returns exactly one reading for."""
    metric = measurement.get("metric_type") or "other"
    custom = measurement.get("custom_metric")
    return f"{measurement['member_id']}:{metric}:{custom or ''}"


def series_label(measurement: dict) -> str:
    """The human name for a series — a custom metric uses the user's own name."""
    custom = (measurement.get("custom_metric") or "").strip()
    if custom:
        return custom[:1].upper() + custom[1:]
    return spec_for(measurement.get("metric_type") or "").label


def measurement_idempotency_key(payload: dict) -> str:
    """The `Idempotency-Key` for one reading: a SHA-256 hex digest of the reading itself.

    An automation that fires twice (a flapping sensor, a restart mid-call) must not
    double-log, so the key is derived from everything the server stores for the reading:
    a genuine re-send collapses, while a reading that differs in any field (a corrected
    diastolic, another unit, a note) still lands. The server keeps a durable receipt only
    for keys matching `[A-Za-z0-9_-]{8,64}`, so the reading is hashed, not sent as text.
    """
    reading = {k: v for k, v in payload.items() if k not in ("source", "source_app")}
    canonical = json.dumps(reading, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
