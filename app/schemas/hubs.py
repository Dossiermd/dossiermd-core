"""Typed contracts for DIY condition hubs.

WIRE SHAPE (binding for all clients):
- A tile is ONE flat object: ``kind`` + that kind's fields. Field names never collide across
  kinds (single series = ``ref``; overlay = ``series``; compare = ``refs``; correlation =
  ``x``/``y``), so Android (Gson) and iOS (Codable) model tiles as one flat type while this
  module validates the discriminated union strictly (``extra="forbid"`` rejects a field that
  belongs to another kind).
- A window is an object: ``{preset}`` XOR ``{start, end}``.
- A tile result carries one optional field per data shape (``stat``, ``series``, …) rather than
  a polymorphic ``data`` — again for Gson/Codable.
"""

from __future__ import annotations

import datetime
import uuid
from collections import Counter
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas import (
    AssessmentOut,
    DocumentOut,
    DoseLogOut,
    EpisodeOut,
    EventOut,
    FoodNutrientInterpretationOut,
    LabResultOut,
    OrthostaticSummaryOut,
    SleepEntryOut,
    SupplementIntakeOut,
    SupplementOut,
    TriggerAnalysisOut,
)
from app.schemas.measurement_summary import SeriesSummaryOut

# --- Limits -------------------------------------------------------
MAX_TILES = 24
MAX_SERIES_PER_TILE = 4
MAX_HUBS_PER_MEMBER = 50
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_NOTE_CHARS = 2000
MAX_APPOINTMENT_DAYS = 90
MIN_CORRELATION_DAYS = 14

WindowPreset = Literal["7d", "14d", "30d", "90d", "1y", "all"]
# Mirrors web/src/lib/timeRange.ts TIME_RANGE_PRESETS (None = all-time).
WINDOW_PRESET_DAYS: dict[str, int | None] = {
    "7d": 7,
    "14d": 14,
    "30d": 30,
    "90d": 90,
    "1y": 365,
    "all": None,
}

TileWidth = Literal["quarter", "half", "full"]
TileHeight = Literal["short", "tall"]
NativeGrain = Literal["reading", "day"]
SeriesDomain = Literal[
    "measurement",
    "lab",
    "supplement",
    "dose",
    "sleep",
    "mood",
    "nutrition",
    "exercise",
    "episode",
    "checkin",
    "assessment",
]
TileKind = Literal[
    "stat",
    "chart",
    "adherence",
    "lab_trend",
    "sleep",
    "mood",
    "appointments",
    "note",
    "overlay",
    "correlation",
    "compare",
    "glucose",
    "insulin",
    "carbs",
    "triggers",
    "stand_test",
    "episodes",
    "assessment",
    "documents",
    "screening",
    "medications",
]
TileStatus = Literal["ok", "empty", "insufficient", "unavailable", "forbidden", "client"]
TileReason = Literal[
    "window_too_long",
    "too_much_data",
    "not_enough_days",
    "not_enough_readings",
    "journal_private",
    "private_item",
    "reference_missing",
    "rollups_incomplete",
    "internal_error",
    "no_reference_band",
    "missing_pair",
]
StatKind = Literal["latest", "mean", "min", "max", "count", "in_range_pct"]

# Allowed ``field`` per domain (None = the domain has a single implicit field).
DOMAIN_FIELDS: dict[str, tuple[str | None, ...]] = {
    "measurement": ("value", "value2"),
    "lab": (None,),
    "supplement": ("intakes",),
    "dose": ("amount", "count"),
    "sleep": ("duration", "quality", "efficiency"),
    "mood": ("mood",),
    "nutrition": (None,),
    "exercise": ("active_minutes", "sessions"),
    "episode": ("count",),
    "checkin": (None,),
    "assessment": ("score",),
}


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HubWindow(_Contract):
    """``{preset}`` XOR ``{start, end}`` (inclusive local dates)."""

    preset: WindowPreset | None = None
    start: datetime.date | None = None
    end: datetime.date | None = None

    @model_validator(mode="after")
    def _one_form(self) -> Self:
        has_range = self.start is not None or self.end is not None
        if (self.preset is None) == (not has_range):
            raise ValueError("window must be a preset or a start/end range, not both")
        if has_range:
            if self.start is None or self.end is None:
                raise ValueError("a custom window needs both start and end")
            if self.start > self.end:
                raise ValueError("window start must not be after its end")
        return self


class SeriesRef(_Contract):
    domain: SeriesDomain
    key: str = Field(min_length=1, max_length=80)
    field: str | None = Field(default=None, max_length=40)

    @model_validator(mode="after")
    def _field_matches_domain(self) -> Self:
        allowed = DOMAIN_FIELDS[self.domain]
        if self.field is None:
            # Implicit default: the domain's first field.
            self.field = allowed[0]
        elif self.field not in allowed:
            raise ValueError(f"field {self.field!r} is not valid for domain {self.domain!r}")
        return self


class OverlaySeries(_Contract):
    ref: SeriesRef
    axis: Literal["left", "right"] = "left"


class _TileBase(_Contract):
    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    width: TileWidth = "half"
    height: TileHeight = "short"
    title: str | None = Field(default=None, max_length=120)
    window: HubWindow | None = None


# --- glance -------------------------------------------------------------------
class StatTileConfig(_TileBase):
    kind: Literal["stat"]
    ref: SeriesRef
    stat: StatKind = "latest"
    compare: Literal["none", "previous_period"] = "none"


class ChartTileConfig(_TileBase):
    kind: Literal["chart"]
    ref: SeriesRef
    regimen: bool = False
    annotations: bool = True


class AdherenceTileConfig(_TileBase):
    kind: Literal["adherence"]
    # Empty = every active item (of ``item_kind`` when set).
    supplement_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_TILES)
    item_kind: Literal["supplement", "medication"] | None = None


class LabTrendTileConfig(_TileBase):
    kind: Literal["lab_trend"]
    analyte: str = Field(min_length=1, max_length=80)


class SleepTileConfig(_TileBase):
    kind: Literal["sleep"]


class MoodTileConfig(_TileBase):
    kind: Literal["mood"]


class AppointmentsTileConfig(_TileBase):
    kind: Literal["appointments"]
    days_ahead: int = Field(default=30, ge=1, le=MAX_APPOINTMENT_DAYS)


class NoteTileConfig(_TileBase):
    kind: Literal["note"]
    text: str = Field(default="", max_length=MAX_NOTE_CHARS)


# --- analysis -----------------------------------------------------------------
class OverlayTileConfig(_TileBase):
    kind: Literal["overlay"]
    series: list[OverlaySeries] = Field(min_length=1, max_length=MAX_SERIES_PER_TILE)
    markers: list[Literal["episodes", "regimen_changes", "annotations"]] = Field(
        default_factory=list, max_length=3
    )


class CorrelationTileConfig(_TileBase):
    kind: Literal["correlation"]
    x: SeriesRef
    y: SeriesRef
    lag_days: Literal[0, 1] = 0

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if self.x == self.y:
            raise ValueError("a correlation needs two different series")
        return self


class CompareTileConfig(_TileBase):
    kind: Literal["compare"]
    refs: list[SeriesRef] = Field(min_length=1, max_length=MAX_SERIES_PER_TILE)
    stat: Literal["mean", "min", "max", "count", "in_range_pct"] = "mean"
    mode: Literal["previous_period", "custom", "regimen_change"] = "previous_period"
    a: HubWindow | None = None  # custom: the earlier window
    b: HubWindow | None = None  # custom: the later window
    supplement_id: uuid.UUID | None = None  # regimen_change anchor
    edge: Literal["start", "stop"] | None = None
    days: int | None = Field(default=None, ge=7, le=365)

    @model_validator(mode="after")
    def _mode_fields(self) -> Self:
        if self.mode == "custom" and (self.a is None or self.b is None):
            raise ValueError("custom compare needs windows a and b")
        if self.mode == "regimen_change" and (
            self.supplement_id is None or self.edge is None or self.days is None
        ):
            raise ValueError("regimen_change compare needs supplement_id, edge and days")
        return self


# --- rich panels --------------------------------------------------------------
class GlucoseTileConfig(_TileBase):
    kind: Literal["glucose"]


class InsulinTileConfig(_TileBase):
    kind: Literal["insulin"]


class CarbsTileConfig(_TileBase):
    kind: Literal["carbs"]


class TriggersTileConfig(_TileBase):
    kind: Literal["triggers"]
    pack: str = Field(min_length=1, max_length=40)


class StandTestTileConfig(_TileBase):
    kind: Literal["stand_test"]


class EpisodesTileConfig(_TileBase):
    kind: Literal["episodes"]
    kinds: list[str] = Field(default_factory=list, max_length=20)


class AssessmentTileConfig(_TileBase):
    kind: Literal["assessment"]
    questionnaire_key: str = Field(min_length=1, max_length=40)


class DocumentsTileConfig(_TileBase):
    kind: Literal["documents"]


class ScreeningTileConfig(_TileBase):
    kind: Literal["screening"]
    keys: list[str] = Field(default_factory=list, max_length=20)


class MedicationsTileConfig(_TileBase):
    kind: Literal["medications"]
    supplement_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_TILES)


Tile = Annotated[
    StatTileConfig
    | ChartTileConfig
    | AdherenceTileConfig
    | LabTrendTileConfig
    | SleepTileConfig
    | MoodTileConfig
    | AppointmentsTileConfig
    | NoteTileConfig
    | OverlayTileConfig
    | CorrelationTileConfig
    | CompareTileConfig
    | GlucoseTileConfig
    | InsulinTileConfig
    | CarbsTileConfig
    | TriggersTileConfig
    | StandTestTileConfig
    | EpisodesTileConfig
    | AssessmentTileConfig
    | DocumentsTileConfig
    | ScreeningTileConfig
    | MedicationsTileConfig,
    Field(discriminator="kind"),
]

# Kinds whose in-app data comes from the client's existing self-fetching component; the
# resolver answers status="client" for them in-app, and fills data only in egress/archive mode.
RICH_KINDS: frozenset[str] = frozenset(
    {
        "glucose",
        "insulin",
        "carbs",
        "triggers",
        "stand_test",
        "episodes",
        "assessment",
        "documents",
        "screening",
        "medications",
    }
)


def _check_unique_ids(tiles: list[Tile]) -> None:
    dupes = [i for i, n in Counter(t.id for t in tiles).items() if n > 1]
    if dupes:
        raise ValueError(f"duplicate tile ids: {sorted(dupes)}")


class HubPayload(_Contract):
    """The decrypted ``Hub.payload_ciphertext`` (Tier-1)."""

    title: str = Field(min_length=1, max_length=120)
    template_key: str | None = Field(default=None, max_length=40)
    default_window: HubWindow = Field(default_factory=lambda: HubWindow(preset="90d"))
    tiles: list[Tile] = Field(default_factory=list, max_length=MAX_TILES)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        _check_unique_ids(self.tiles)
        return self


# --- CRUD ---------------------------------------------------------------------
class HubCreate(_Contract):
    mode: Literal["blank", "template", "fork"]
    title: str | None = Field(default=None, min_length=1, max_length=120)
    template_key: str | None = Field(default=None, max_length=40)
    record_id: uuid.UUID | None = None
    from_hub_id: str | None = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def _mode_fields(self) -> Self:
        if self.mode == "template" and not self.template_key:
            raise ValueError("template mode needs template_key")
        if self.mode == "fork" and not self.from_hub_id:
            raise ValueError("fork mode needs from_hub_id")
        if self.mode == "blank" and not self.title:
            raise ValueError("a blank hub needs a title")
        return self


class HubUpdate(_Contract):
    version: int = Field(ge=0)
    title: str = Field(min_length=1, max_length=120)
    default_window: HubWindow
    tiles: list[Tile] = Field(max_length=MAX_TILES)
    record_id: uuid.UUID | None = None
    position: int | None = Field(default=None, ge=0, le=10_000)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        _check_unique_ids(self.tiles)
        return self


class HubSummaryOut(_Contract):
    inherited_private: bool
    id: str  # UUID string, or virtual "r:<record_uuid>:<n>"
    member_id: uuid.UUID
    record_id: uuid.UUID | None = None
    is_virtual: bool
    customized: bool
    hidden: bool
    title: str
    tile_count: int
    position: int
    # Authorised read only (never in a URL). Lets "More dashboards" tell which templates a
    # person already has without matching titles.
    template_key: str | None = None

    template_restorable: bool = False


class HubOut(HubSummaryOut):
    version: int
    default_window: HubWindow
    tiles: list[Tile]
    created_at: datetime.datetime | None = None
    updated_at: datetime.datetime | None = None


class HubTemplateOut(_Contract):
    key: str
    label: str
    title: str  # the seed title a hub created from this template starts with
    tiles: list[Tile]  # the record-independent default layout


class HubVersionConflict(_Contract):
    """The 409 body of ``PUT /hubs/{hub_id}``: ``{"detail": HubVersionConflict}``.
    Clients may use ``current`` or simply re-read the hub."""

    code: Literal["hub_version_conflict"] = "hub_version_conflict"
    current: HubOut


class HubVersionConflictResponse(_Contract):
    """FastAPI's error envelope for the version-conflict body."""

    detail: HubVersionConflict


class HubSeriesOut(_Contract):
    ref: SeriesRef
    label: str
    unit: str | None = None
    native_grain: NativeGrain
    cumulative: bool
    count: int
    first_at: datetime.datetime | None = None
    last_at: datetime.datetime | None = None


# --- resolver -----------------------------------------------------------------
class HubDataRequest(_Contract):
    hub_id: str | None = Field(default=None, max_length=80)
    tiles: list[Tile] | None = Field(default=None, max_length=MAX_TILES)
    window: HubWindow | None = None  # None = the hub's default_window (or 90d for drafts)
    tz: str | None = Field(default=None, max_length=64)  # IANA; None = account timezone
    # Egress mode: resolve exactly what a share link would carry (journal + private items
    # dropped). Used by web print. Asking for LESS data needs no extra role.
    egress: bool = False

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.hub_id is None) == (self.tiles is None):
            raise ValueError("send exactly one of hub_id or tiles")
        if self.tiles is not None:
            _check_unique_ids(self.tiles)
        return self


class ResolvedWindow(_Contract):
    start: datetime.datetime
    end: datetime.datetime
    preset: WindowPreset | None = None


class Band(_Contract):
    low: float | None = None
    high: float | None = None
    low2: float | None = None
    high2: float | None = None
    target: float | None = None


class SeriesPoint(_Contract):
    t: datetime.datetime
    v: float | None = None  # raw value, bucket mean, or day value
    v2: float | None = None  # paired second value (BP diastolic)
    lo: float | None = None  # bucket min (bucketed grains only)
    hi: float | None = None  # bucket max
    n: int | None = None  # readings in the bucket/day


class SeriesPayload(_Contract):
    ref: SeriesRef
    label: str
    unit: str | None = None
    axis: Literal["left", "right"] = "left"
    grain: Literal["raw", "hour", "day"]
    cumulative: bool = False
    points: list[SeriesPoint]
    total_count: int | None = None  # true readings in window (not the payload size)
    excluded: int = 0  # e.g. lab points in an unconvertible unit
    fallback_reason: str | None = None  # rollup.ts fallbackReason vocabulary
    # Nutrition series only — the requested key's daily FOOD totals before decimation
    # and their reference metadata; null for every other domain.
    nutrient_interpretation: FoodNutrientInterpretationOut | None = None


class ChartMarker(_Contract):
    kind: Literal["episode", "regimen_start", "regimen_stop", "annotation"]
    at: datetime.datetime
    label: str | None = None


class OmittedSeries(_Contract):
    """A series left out of an overlay/compare tile — e.g. a journal the
    caller can't read. In egress mode omitted series are NOT listed (a clinician must not
    learn that a private item exists)."""

    label: str
    reason: TileReason


class SeriesData(_Contract):
    series: list[SeriesPayload]
    markers: list[ChartMarker] = Field(default_factory=list)
    band: Band | None = None
    omitted: list[OmittedSeries] = Field(default_factory=list)


class StatData(_Contract):
    stat: StatKind
    label: str | None = None  # the series' display label
    value: float | None = None
    value2: float | None = None
    unit: str | None = None
    n: int = 0
    previous: float | None = None
    previous_value2: float | None = None
    previous_n: int | None = None
    delta: float | None = None  # withheld (None) below SPARSE_READINGS on either side
    in_range: Literal["low", "normal", "high"] | None = None
    band: Band | None = None
    latest_at: datetime.datetime | None = None
    # Nutrition stats only — daily FOOD totals (never the window mean) and metadata.
    nutrient_interpretation: FoodNutrientInterpretationOut | None = None


class CorrelationPoint(_Contract):
    day: datetime.date
    x: float
    y: float


class CorrelationData(_Contract):
    x_label: str
    y_label: str
    x_unit: str | None = None
    y_unit: str | None = None
    points: list[CorrelationPoint]
    n: int
    r: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    likely_chance: bool = True
    strength: Literal["none", "weak", "moderate", "strong"] = "none"
    direction: Literal["positive", "negative", "none"] = "none"
    slope: float | None = None
    intercept: float | None = None
    day_basis: Literal["local", "utc"]
    lag_days: Literal[0, 1] = 0


class CompareRow(_Contract):
    ref: SeriesRef
    label: str
    unit: str | None = None
    a: float | None = None
    a_n: int = 0
    b: float | None = None
    b_n: int = 0
    delta: float | None = None
    withheld: bool = False  # delta hidden because a side has < SPARSE_READINGS


class CompareData(_Contract):
    stat: Literal["mean", "min", "max", "count", "in_range_pct"]
    window_a: ResolvedWindow
    window_b: ResolvedWindow
    rows: list[CompareRow]
    omitted: list[OmittedSeries] = Field(default_factory=list)


class MoodPoint(_Contract):
    """A journal day WITHOUT its text (journal text never rides a hub payload)."""

    entry_date: datetime.date
    mood: int | None = None
    tags: list[str] = Field(default_factory=list)


class CarbDay(_Contract):
    day: datetime.date
    carbs_g: float


class TileDetail(_Contract):
    have: int | None = None
    need: int | None = None
    excluded: int | None = None


class TileResult(_Contract):
    """One tile's resolved data. Exactly the fields its kind uses are set:

    stat→stat · chart/overlay→series · correlation→correlation · compare→compare ·
    sleep→sleep_entries · mood→mood_points · adherence/medications→supplements+intakes ·
    lab_trend→series (dated, unit-normalised points) + lab_results (resolved flags) ·
    appointments/screening→events · note→(none) ·
    glucose→glucose_summary · insulin→doses · carbs→carb_days · triggers→trigger_analysis ·
    stand_test→orthostatic · episodes→episodes · assessment→assessments · documents→documents.
    Rich kinds answer status="client" (no data) in-app; data only in egress/archive mode.
    """

    tile_id: str
    kind: TileKind
    status: TileStatus
    reason: TileReason | None = None
    detail: TileDetail | None = None
    window: ResolvedWindow
    stat: StatData | None = None
    series: SeriesData | None = None
    correlation: CorrelationData | None = None
    compare: CompareData | None = None
    sleep_entries: list[SleepEntryOut] | None = None
    mood_points: list[MoodPoint] | None = None
    supplements: list[SupplementOut] | None = None
    intakes: list[SupplementIntakeOut] | None = None
    lab_results: list[LabResultOut] | None = None
    events: list[EventOut] | None = None
    glucose_summary: SeriesSummaryOut | None = None
    measurement_summary: SeriesSummaryOut | None = None
    doses: list[DoseLogOut] | None = None
    carb_days: list[CarbDay] | None = None
    trigger_analysis: TriggerAnalysisOut | None = None
    orthostatic: OrthostaticSummaryOut | None = None
    episodes: list[EpisodeOut] | None = None
    assessments: list[AssessmentOut] | None = None
    documents: list[DocumentOut] | None = None


class HubDataOut(_Contract):
    window: ResolvedWindow
    tz: str
    generated_at: datetime.datetime
    tiles: list[TileResult]


# --- sharing ------------------------------------------------------------------
class DroppedItem(_Contract):
    """Share-PREVIEW only (shown to the hub's owner, never to the clinician)."""

    tile_id: str
    tile_title: str | None = None  # the tile's display title, for the owner's preview list
    series_label: str | None = None  # set when only one series of a tile is dropped
    reason: Literal["journal", "private_item"]


class HubSharePreviewOut(_Contract):
    blocked: bool  # True when the hub is linked to a private condition (share → 409)
    included: list[str]  # tile ids that will be shared
    tiles: list[Tile]  # planned configs in order, including narrowed series/ids
    dropped: list[DroppedItem]


class HubShareOut(_Contract):
    """The ``hub`` block on a shared report (egress mode).

    Deliberately carries NO list of what was dropped: telling a clinician
    "a private item was left out" discloses that the private item exists — the exact thing
    ``exclude_from_processing`` exists to hide. Only the owner's share-preview lists drops.
    """

    title: str
    tiles: list[Tile]  # already filtered to what is shared
    data: HubDataOut | None = None  # None when the hub no longer exists
    unavailable: bool = False
