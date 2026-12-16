"""Canonical clinical wire types without application initialization or secrets."""

import datetime
import enum
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

MAX_PARSE_ROWS = 20_000


class RoutePoint(BaseModel):
    """One GPS fix on a cardio route — Tier-1 (encrypted). `t` is epoch seconds; `ele`
    metres; `hr`/`cad` optional per-point streams. NEVER surfaced in a Tier-0 response."""

    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    ele: float | None = Field(default=None, ge=-500, le=12000)
    t: float | None = None
    hr: int | None = Field(default=None, ge=0, le=300)
    cad: int | None = Field(default=None, ge=0, le=400)


class MetricType(str, enum.Enum):
    weight = "weight"
    height = "height"
    bmi = "bmi"
    blood_pressure = "blood_pressure"  # value=systolic, value2=diastolic
    heart_rate = "heart_rate"
    blood_glucose = "blood_glucose"
    temperature = "temperature"
    oxygen_saturation = "oxygen_saturation"
    respiratory_rate = "respiratory_rate"
    waist = "waist"
    hip = "hip"
    head_circumference = "head_circumference"
    peak_flow = "peak_flow"
    # Dimensionless coagulation ratio (warfarin monitoring; home meters like
    # CoaguChek report it). Therapeutic band is personal — see metricNormalRange
    # defaults + per-person MetricRange overrides on the clients.
    inr = "inr"
    steps = "steps"
    # --- Wearable-derived vitals & activity ---------------------------------
    # Promoted from custom (`other:<name>`) series so they get reference bands, semantic
    # trend direction and bespoke analytics instead of generic custom-metric treatment.
    # HRV is split by MEASUREMENT METHOD on purpose: Apple reports SDNN, Health Connect and
    # most rings report RMSSD, and the two are numerically different — conflating them
    # invents trends that aren't there because the methods differ. `hrv` is RMSSD.
    # Legacy rows written before this promotion are still `other:hrv` etc.; the clients'
    # series-key normalisation folds them into these, and an earlier migration relabels them.
    hrv = "hrv"  # RMSSD, ms
    hrv_sdnn = "hrv_sdnn"  # SDNN, ms (Apple HealthKit)
    resting_heart_rate = "resting_heart_rate"  # bpm
    vo2max = "vo2max"  # mL/kg/min
    calories_burned = "calories_burned"  # kcal/day, total (incl. BMR)
    active_calories = "active_calories"  # kcal/day, activity only
    # Lifestyle quantities (social-history tracking; a taper/cut-down is a time series).
    cigarettes = "cigarettes"  # per day
    alcohol_units = "alcohol_units"  # standard drinks/units
    # Minutes of device screen time per day (digital wellbeing — physical + mental health).
    # Synced on-device from Android UsageStats; manual entry elsewhere (Apple blocks export).
    screen_time = "screen_time"
    other = "other"


@dataclass
class ImportedSample:
    metric_type: MetricType
    value: float
    value2: float | None
    unit: str | None
    measured_at: datetime.datetime
    custom_metric: str | None
    notes: str | None


@dataclass(frozen=True)
class FormatGuess:
    format: str  # an IMPORTERS key
    detection: Literal["certain", "ask", "unknown"]
