"""The offline viewer app + its per-archive data shards (the browsable half of an archive).

A portable archive ships a real app, not a hand-rolled HTML page: ``viewer/`` holds the
committed bundle (``app/export/viewer_assets/``, built from ``viewer/`` — see the repo's
``build:viewer`` script) and ``viewer/data/`` holds THIS archive's data, emitted as classic
scripts the page loads with ``<script defer>``. Nothing is fetched — browsers block
``fetch`` of sibling files under ``file://``, which is why the data arrives as scripts
rather than JSON — and nothing is inlined into ``index.html``.

**The shard protocol** (byte-exact contract with the viewer; ``BOOT_PROTOCOL`` versions it
and ``viewer-manifest.json`` carries the number the bundle was built against, so the two
sides can never silently disagree). Every emitted file is ONE statement::

    window.__DMD_DELIVER__=window.__DMD_DELIVER__||[];window.__DMD_DELIVER__.push(["<key>",<part>,<payload>]);

``<payload>`` is compact, ASCII-only JSON (which alone neutralises U+2028/U+2029) with
``</`` and ``<!--`` escaped, so no decrypted value can close the script tag or open an
HTML comment. ``viewer/data/boot.js`` (key ``"boot"``) carries the manifest, the viewer
context, and the dataset index; ``viewer/data/<key>-NNN.js`` carry ``{"rows": [...]}``.
Boot is written LAST so a truncated archive fails closed rather than half-rendering.

**Shard rows are API-shaped.** The viewer reuses the patient SPA's components, which are
typed against the ``*Out`` schemas, so each dataset declares the schema its rows must
satisfy plus the adapter that gets them there (``VIEWER_DATASETS``). The adaptation is a
per-row COPY — ``data/*.json`` stays exactly what it was, the canonical, re-importable
record. ``tests/test_viewer_emit.py`` validates every shard row against its schema.
"""

from __future__ import annotations

import datetime
import json
import math
import uuid
from collections.abc import Callable, Generator, Iterable, Iterator
from dataclasses import dataclass
from importlib.resources import files
from typing import Any

from pydantic import BaseModel

from app.export.record_explanations import PortableExplanationEnvelopeV1
from app.models.measurement import MetricType
from app.schemas import (
    AssessmentOut,
    CareProviderOut,
    CollectionOut,
    CycleLogOut,
    CyclePreferenceOut,
    DailyCheckinOut,
    DocumentOut,
    DoseLogOut,
    EpisodeOut,
    EventOut,
    FamilyMemberOut,
    FoodEntryOut,
    GeneticVariantOut,
    ImmunizationOut,
    InsuranceClaimOut,
    InsurancePolicyOut,
    IntakeSubmissionOut,
    JournalEntryOut,
    LabPanelOut,
    MealPresetOut,
    MeasurementAnnotationOut,
    MeasurementOut,
    MedicalExpenseOut,
    MetricRangeOut,
    NewbornLogOut,
    NutritionGoalOut,
    PregnancyLogOut,
    PregnancyOut,
    RecordOut,
    RelationshipOut,
    RoutineOut,
    SleepEntryOut,
    SocialHistoryOut,
    StandTestOut,
    SupplementIntakeOut,
    SupplementOut,
    TreatmentCycleOut,
    WeightGoalOut,
    WorkoutGoalOut,
    WorkoutPlanOut,
    WorkoutSessionOut,
)
from app.schemas.hubs import HubOut
from app.services.day_total_sources import counted_in_day_total
from app.services.hubs.archive import HUB_DATA_KEY
from app.services.measurement_policy import is_cumulative_metric
from app.services.measurement_units import MEASUREMENT_REGISTRY_VERSION, canonical_unit
from app.services.output_encoding import ZipEntries, markup_text

# The shape of the boot payload + the shard files it indexes. Bump ONLY for a breaking
# change; the viewer bundle stamps the number it understands into viewer-manifest.json
# and this module refuses to emit against a bundle that disagrees.
BOOT_PROTOCOL = 1

# Split a dataset once its serialized rows pass this many bytes, so the browser parses
# (and the viewer can skip) one bounded file at a time instead of one enormous script.
_SHARD_BYTE_BUDGET = 4 << 20

_VIEWER_DIR = "viewer/"
_DATA_DIR = "viewer/data/"

# Namespace for the synthetic row ids below — fixed forever so the same archive content
# always yields the same ids.
_SYNTHETIC_ID_NS = uuid.UUID("5f5c0e2c-1a2b-4d3e-9f10-7c8b9a0d1e2f")

_MISSING_ASSET = (
    "the offline viewer bundle is incomplete ({what}) — run `npm run build:viewer` and "
    "commit app/export/viewer_assets (see viewer/CLAUDE.md)"
)


# --- the committed bundle ----------------------------------------------------------


@dataclass(frozen=True)
class ViewerAssets:
    """The committed viewer build: the page, its bundle, and what it says it can show."""

    index_html: str
    app_js: bytes
    app_css: bytes
    third_party_licences: bytes
    manifest: dict[str, Any]


def _asset_root() -> Any:
    """The ``viewer_assets`` package directory (a Traversable — works from a wheel)."""
    return files("app.export").joinpath("viewer_assets")


def load_viewer_assets() -> ViewerAssets:
    """Read the committed viewer bundle, or raise an actionable :class:`RuntimeError`.

    A missing bundle is a build mistake, never a runtime condition: the assets are
    committed precisely so pip/CLI/pytest never need Node.
    """
    root = _asset_root()

    def _read(name: str) -> bytes:
        try:
            return bytes(root.joinpath(name).read_bytes())
        except (FileNotFoundError, NotADirectoryError, OSError) as exc:
            raise RuntimeError(_MISSING_ASSET.format(what=f"{name} is missing")) from exc

    index_html = _read("index.html").decode("utf-8")
    app_js = _read("app.js")
    app_css = _read("app.css")
    third_party_licences = _read("THIRD-PARTY-LICENSES.txt")
    raw = _read("viewer-manifest.json")
    try:
        manifest = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(
            _MISSING_ASSET.format(what="viewer-manifest.json is not valid JSON")
        ) from exc
    if not isinstance(manifest, dict):
        raise RuntimeError(_MISSING_ASSET.format(what="viewer-manifest.json is not an object"))
    return ViewerAssets(
        index_html=index_html,
        app_js=app_js,
        app_css=app_css,
        third_party_licences=third_party_licences,
        manifest=manifest,
    )


def render_index_html(assets: ViewerAssets, family_name: str) -> str:
    """The archive's root ``index.html``: the committed page, titled for this family."""
    return assets.index_html.replace("__TITLE__", markup_text(family_name))


# --- the dataset registry ----------------------------------------------------------


@dataclass(frozen=True)
class DatasetSpec:
    """How one archive dataset becomes API-shaped rows the viewer's components accept.

    ``schema`` is the ``*Out`` model a shard row must validate against (``None`` where the
    API has no matching resource). ``adapt`` renames/derives per row — on a COPY, never on
    the ``data/*.json`` row. ``lenient_fields`` are schema fields the archive genuinely
    cannot carry (server-derived, or about the caller rather than the data); they must be
    nullable, and the shape test fills them with ``None``.
    """

    key: str
    schema: type[BaseModel] | None
    adapt: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    lenient_fields: frozenset[str] = frozenset()


# Datasets whose archive rows carry no ``id``: nothing references those rows, so the export
# drops an identifier that is meaningless outside the database it came from (import mints a
# fresh one). The API shape the viewer reuses requires one — for list keys and detail links
# — so the SHARD copy stamps a deterministic synthetic id. It is never written to
# ``data/*.json`` and never re-imported.
_SYNTHETIC_ID_DATASETS = frozenset(
    {
        "annotations",
        "assessments",
        "care_providers",
        "daily_checkins",
        "doses",
        "episodes",
        "food_entries",
        "genetic_variants",
        "immunizations",
        "intake_submissions",
        "meal_presets",
        "medical_expenses",
        "metric_ranges",
        "newborn_logs",
        "pregnancy_logs",
        "relationships",
        "sleep_entries",
        "stand_tests",
        "treatment_cycles",
    }
)

# Datasets whose schema requires a non-null ``created_at`` the archive doesn't carry (a row's
# creation time is bookkeeping, not the user's data — the clinical date is exported instead).
# The shard stamps the archive's own creation time: honest ("this copy dates from here") and
# stable, where a per-row guess would invent history.
_ARCHIVE_CREATED_AT_DATASETS = frozenset(
    {
        "care_providers",
        "collections",
        "documents",
        "events",
        "genetic_variants",
        "insurance_claims",
        "insurance_policies",
        "intake_submissions",
        "lab_panels",
        "medical_expenses",
        "treatment_cycles",
    }
)


def _synthetic_id(*parts: str) -> str:
    return str(uuid.uuid5(_SYNTHETIC_ID_NS, "|".join(parts)))


def _adapt_records(row: dict[str, Any]) -> dict[str, Any]:
    """The archive's own spellings predate the API's; rename rather than teach the viewer
    a second vocabulary (``data/records.json`` keeps the archive spelling)."""
    out = {k: v for k, v in row.items() if k not in ("excluded_from_processing", "display")}
    out["exclude_from_processing"] = row.get("excluded_from_processing", False)
    out["code_display"] = row.get("display")
    return out


def _adapt_measurements(row: dict[str, Any]) -> dict[str, Any]:
    # Provenance is an instance-local device registry that never travels (the source KIND
    # does, and is exported); the fields exist so the viewer's reading rows render.
    return {**row, "source_id": None, "source_label": None}


def _adapt_metric_ranges(row: dict[str, Any]) -> dict[str, Any]:
    # Starring a metric is a per-user nav preference, not part of the record: the archive
    # carries it (so a re-import restores the star) but the viewer's rows never do.
    return {k: v for k, v in row.items() if k != "favorite"}


def _adapt_documents(row: dict[str, Any]) -> dict[str, Any]:
    # The archive carries the FILE, not the parse pipeline's state — and nothing offline
    # can parse. "skipped" is the honest reading ("Not parsed"), never a queued promise.
    # Scan state rides as exported: a pending or removed file travelled without its bytes,
    # and the viewer says why. An archive older than scan state carried every file.
    return {
        **row,
        "parse_status": "skipped",
        "scan_status": row.get("scan_status"),
        # The archive's own answer: the original rode this copy only if it has a path.
        "file_available": row.get("file_path") is not None,
    }


def _adapt_lab_panels(row: dict[str, Any]) -> dict[str, Any]:
    results = [
        {
            **result,
            "id": result.get("id") or _synthetic_id("lab_results", str(row.get("id")), str(i)),
        }
        for i, result in enumerate(row.get("results") or [])
    ]
    return {**row, "results": results}


def _adapt_workouts(row: dict[str, Any]) -> dict[str, Any]:
    """Nested exercises/sets need ids (they are list keys in the UI), and the decrypted GPS
    track never rides a shard — it is the single biggest payload in the archive and no
    viewer surface reads it from boot; ``data/workouts.json`` keeps it complete."""
    exercises = []
    for i, exercise in enumerate(row.get("exercises") or []):
        exercise_id = _synthetic_id("workout_exercises", str(row.get("id")), str(i))
        exercises.append(
            {
                **exercise,
                "id": exercise_id,
                "sets": [
                    {**s, "id": _synthetic_id("workout_sets", exercise_id, str(j))}
                    for j, s in enumerate(exercise.get("sets") or [])
                ],
            }
        )
    return {**row, "exercises": exercises, "route": None}


def _adapt_hubs(row: dict[str, Any]) -> dict[str, Any]:
    # An archive hub row is a HubOut minus the fields the API derives.
    return {
        **row,
        "inherited_private": row.get("inherited_private") is not False,
        "is_virtual": False,
        "tile_count": len(row.get("tiles") or []),
        "version": 1,
    }


VIEWER_DATASETS: dict[str, DatasetSpec] = {
    "record_explanations": DatasetSpec("record_explanations", PortableExplanationEnvelopeV1),
    # `slug` (added by the exporter) is an extra the viewer needs to reach the person's
    # documents/ + photos/ folders; `user_id` is about the login, which no archive carries.
    "members": DatasetSpec("members", FamilyMemberOut, lenient_fields=frozenset({"user_id"})),
    "relationships": DatasetSpec("relationships", RelationshipOut),
    "records": DatasetSpec("records", RecordOut, adapt=_adapt_records),
    "measurements": DatasetSpec("measurements", MeasurementOut, adapt=_adapt_measurements),
    "metric_ranges": DatasetSpec("metric_ranges", MetricRangeOut, adapt=_adapt_metric_ranges),
    "cycle_preferences": DatasetSpec("cycle_preferences", CyclePreferenceOut),
    "doses": DatasetSpec("doses", DoseLogOut),
    "episodes": DatasetSpec("episodes", EpisodeOut),
    "care_providers": DatasetSpec("care_providers", CareProviderOut),
    "insurance_policies": DatasetSpec("insurance_policies", InsurancePolicyOut),
    "insurance_claims": DatasetSpec("insurance_claims", InsuranceClaimOut),
    "medical_expenses": DatasetSpec("medical_expenses", MedicalExpenseOut),
    "newborn_logs": DatasetSpec("newborn_logs", NewbornLogOut),
    "genetic_variants": DatasetSpec("genetic_variants", GeneticVariantOut),
    "treatment_cycles": DatasetSpec("treatment_cycles", TreatmentCycleOut),
    "annotations": DatasetSpec("annotations", MeasurementAnnotationOut),
    "assessments": DatasetSpec("assessments", AssessmentOut),
    "daily_checkins": DatasetSpec("daily_checkins", DailyCheckinOut),
    "stand_tests": DatasetSpec("stand_tests", StandTestOut),
    "events": DatasetSpec("events", EventOut),
    "documents": DatasetSpec("documents", DocumentOut, adapt=_adapt_documents),
    "collections": DatasetSpec("collections", CollectionOut),
    "lab_panels": DatasetSpec("lab_panels", LabPanelOut, adapt=_adapt_lab_panels),
    # Everything SupplementOut derives server-side (taken_today, due_today, adherence_30d,
    # the reminder times) is optional with a default, so an archive row validates as-is.
    # The required `schedule` is the archive's own field: the exporter writes every row's
    # effective schedule, and the viewer describes the regimen and measures adherence from
    # it (falling back to the frequency's legacy schedule for archives that predate it).
    "supplements": DatasetSpec("supplements", SupplementOut),
    "supplement_intakes": DatasetSpec("supplement_intakes", SupplementIntakeOut),
    "cycle_logs": DatasetSpec("cycle_logs", CycleLogOut, lenient_fields=frozenset({"updated_at"})),
    "workouts": DatasetSpec("workouts", WorkoutSessionOut, adapt=_adapt_workouts),
    "workout_routines": DatasetSpec("workout_routines", RoutineOut),
    "workout_plans": DatasetSpec("workout_plans", WorkoutPlanOut),
    "sleep_entries": DatasetSpec("sleep_entries", SleepEntryOut),
    "food_entries": DatasetSpec("food_entries", FoodEntryOut),
    "nutrition_goals": DatasetSpec("nutrition_goals", NutritionGoalOut),
    "meal_presets": DatasetSpec("meal_presets", MealPresetOut),
    "pregnancies": DatasetSpec("pregnancies", PregnancyOut),
    "pregnancy_logs": DatasetSpec("pregnancy_logs", PregnancyLogOut),
    "immunizations": DatasetSpec("immunizations", ImmunizationOut),
    "journal_entries": DatasetSpec(
        "journal_entries", JournalEntryOut, lenient_fields=frozenset({"updated_at"})
    ),
    "social_histories": DatasetSpec("social_histories", SocialHistoryOut),
    "intake_submissions": DatasetSpec("intake_submissions", IntakeSubmissionOut),
    "weight_goals": DatasetSpec("weight_goals", WeightGoalOut),
    "workout_goals": DatasetSpec("workout_goals", WorkoutGoalOut),
    "hubs": DatasetSpec("hubs", HubOut, adapt=_adapt_hubs),
}

# Derived on the way out, not exported: one row per (series, UTC day) so a multi-year chart
# reads days instead of every reading (the same grain the live app's rollups serve). NOT a
# _DATA_KEYS dataset — it is a cache of `measurements`, and `data/` carries only canon.
MEASUREMENTS_DAILY_KEY = "measurements_daily"


# --- daily buckets -----------------------------------------------------------------

# One reading inside a bucket: when it happened (UTC), its value, and the row it came from.
_Sample = tuple[datetime.datetime, float | None, dict[str, Any]]


def _utc_moment(measured_at: str) -> datetime.datetime | None:
    """An ISO timestamp as a UTC instant, parsed in Python (never SQL: the day a reading
    belongs to must not depend on the database session's timezone).

    Offset-less stamps are UTC by convention here — that is what the exporter writes — and
    normalising them makes the whole series comparable, so ordering follows the instant
    rather than the spelling.
    """
    try:
        moment = datetime.datetime.fromisoformat(measured_at)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=datetime.UTC)
    return moment.astimezone(datetime.UTC)


class _BucketSource:
    """An export row's value and provenance, as the shared day-total rule reads them."""

    def __init__(self, value: float, row: dict[str, Any]) -> None:
        self.value = value
        self.source = row.get("source")
        self.source_app = row.get("source_app")


def _series_order(row: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(row.get("member_id")),
        str(row.get("metric_type")),
        row.get("custom_metric") or "",
        str(row.get("measured_at")),
    )


def daily_buckets(measurement_rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Exact UTC-day buckets from complete export rows, never the database cache.

    Schema-4 known metrics use their checked canonical axis. Custom units remain
    separate, including the blank scale; excluded-only days retain their identity.
    Rows without canonical additions retain the schema-3 unit-partitioned shape.

    Rows come in ``_series_order``, so only one day of one series is held at a time.
    """
    groups: dict[tuple[str, str, str, str, str], list[_Sample]] = {}
    out: list[tuple[tuple[str, str, str, str, str], dict[str, Any]]] = []
    for row in measurement_rows:
        measured_at = row.get("measured_at")
        if not isinstance(measured_at, str) or (moment := _utc_moment(measured_at)) is None:
            continue
        value, unit = row.get("value"), row.get("unit")
        if "canonical_status" in row:
            current = row.get("canonical_version") == MEASUREMENT_REGISTRY_VERSION
            if row.get("metric_type") == "other":
                value = value if current and row.get("canonical_status") == "custom" else None
            else:
                value = (
                    row.get("canonical_value")
                    if current and row.get("canonical_status") == "ready"
                    else None
                )
                unit = canonical_unit(MetricType(row["metric_type"]))
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            value = None
        if value is None and "canonical_status" not in row:
            continue
        key = (
            str(row.get("member_id")),
            str(row.get("metric_type")),
            row.get("custom_metric") or "",
            str(unit or ""),
            moment.date().isoformat(),
        )
        if groups and _without_unit(next(iter(groups))) != _without_unit(key):
            out.extend((k, _bucket(k, samples)) for k, samples in groups.items())
            groups.clear()
        groups.setdefault(key, []).append((moment, value, row))
    out.extend((k, _bucket(k, samples)) for k, samples in groups.items())
    return [bucket for _, bucket in sorted(out, key=lambda pair: pair[0])]


def _without_unit(key: tuple[str, str, str, str, str]) -> tuple[str, str, str, str]:
    return key[0], key[1], key[2], key[4]


def _bucket(key: tuple[str, str, str, str, str], samples: list[_Sample]) -> dict[str, Any]:
    member_id, metric_type, _custom, unit, day = key
    ordered = sorted(samples, key=lambda s: s[0])
    values = [value for _, value, _ in ordered if value is not None]
    counted = values
    if is_cumulative_metric(MetricType(metric_type), ordered[0][2].get("custom_metric")):
        usable = [_BucketSource(v, row) for _, v, row in ordered if v is not None]
        counted = [s.value for s in counted_in_day_total(usable, lambda _: None)]
    bucket = {
        "member_id": member_id,
        "metric_type": metric_type,
        "custom_metric": ordered[0][2].get("custom_metric"),
        "unit": unit or None,
        "day": day,
        "count": len(values),
        "total": sum(counted) if counted else None,
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "first": values[0] if values else None,
        "last": values[-1] if values else None,
    }
    if any("canonical_status" in row for _, _, row in ordered):
        bucket.update(
            n_total=len(ordered),
            excluded_unconvertible=len(ordered) - len(values),
            status="custom"
            if metric_type == "other" and values
            else "ready"
            if values
            else "unconvertible",
            unavailable_reason=None if values else "no_convertible_values",
        )
    return bucket


# --- emission ----------------------------------------------------------------------


def _statement(key: str, part: int, payload: str) -> str:
    """One shard file: a single classic-script statement pushing ``payload`` onto the
    delivery queue ``index.html`` primes before any script runs.

    ``</`` and ``<!--`` are escaped because the browser's HTML tokenizer sees the bytes
    before the JS parser does: a decrypted note containing ``</script>`` would otherwise
    end the script. Both escapes survive JS string parsing unchanged.
    """
    safe = payload.replace("</", "<\\/").replace("<!--", "<\\!--")
    return (
        "window.__DMD_DELIVER__=window.__DMD_DELIVER__||[];"
        f"window.__DMD_DELIVER__.push([{json.dumps(key)},{part},{safe}]);"
    )


def _shard_rows(
    key: str,
    rows: Iterable[dict[str, Any]],
    *,
    span_field: str | None = None,
) -> Generator[tuple[str, str], None, dict[str, Any]]:
    """Yield ``rows`` as ``viewer/data/<key>-NNN.js`` members and return the boot index entry.

    Rows are serialized one at a time and released as each shard is written, so a decade of
    readings never exists as one giant string. ``span_field`` records each shard's min/max
    value of that field, which is what lets the viewer load only the files a chart window
    covers.
    """
    file_names: list[str] = []
    spans: list[dict[str, Any]] = []
    parts: list[str] = []
    size = 0
    total = 0
    low: str | None = None
    high: str | None = None

    def flush() -> tuple[str, str] | None:
        nonlocal parts, size, low, high
        if not parts:
            return None
        part = len(file_names)
        name = f"{key}-{part:03d}.js"
        payload = '{"rows":[' + ",".join(parts) + "]}"
        member = (f"{_DATA_DIR}{name}", _statement(key, part, payload))
        file_names.append(name)
        if span_field is not None and low is not None and high is not None:
            spans.append({"file": name, "start": low, "end": high})
        parts = []
        size = 0
        low = high = None
        return member

    for row in rows:
        text = json.dumps(row, separators=(",", ":"))
        # At least one row per shard: a single row over budget still gets its own file.
        if parts and size + len(text) + 1 > _SHARD_BYTE_BUDGET:
            full = flush()
            if full is not None:
                yield full
        parts.append(text)
        size += len(text) + 1
        total += 1
        if span_field is not None:
            at = row.get(span_field)
            if isinstance(at, str):
                # Lexicographic string comparison here, not a datetime parse — sound only
                # because the column is tz-aware, so every ISO value carries the same
                # uniform "+00:00" offset suffix, which makes lexicographic order equal
                # chronological order. If measured_at ever carries mixed offsets, normalise
                # through `_utc_moment` first, the way `daily_buckets` does.
                low = at if low is None or at < low else low
                high = at if high is None or at > high else high
    last = flush()
    if last is not None:
        yield last

    entry: dict[str, Any] = {"key": key, "rows": total, "files": file_names}
    if span_field is not None:
        entry["spans"] = spans
    return entry


def _api_rows(
    key: str, rows: Iterable[dict[str, Any]], *, created_at: str, document_counts: dict[str, int]
) -> Iterator[dict[str, Any]]:
    """API-shaped copies of one dataset's rows, one at a time (the archive rows themselves
    are untouched), so a whole second copy of the corpus never exists at once."""
    spec = VIEWER_DATASETS[key]
    for i, row in enumerate(rows):
        adapted = dict(row)
        if key in _SYNTHETIC_ID_DATASETS:
            adapted["id"] = _synthetic_id(key, str(i))
        if key in _ARCHIVE_CREATED_AT_DATASETS:
            adapted["created_at"] = created_at
        if key == "collections":
            # The API derives this with a grouped query; offline, the documents dataset is
            # right here — and a study showing "0 files" would read as data loss.
            adapted["document_count"] = document_counts.get(str(row.get("id")), 0)
            # Older archives omit it: a successful empty, never a guessed link.
            adapted["linked_record_ids"] = row.get("linked_record_ids") or []
        yield spec.adapt(adapted) if spec.adapt else adapted


def _favorite_hub_titles(
    viewer_context: dict[str, Any] | None,
    records: list[dict[str, Any]],
    hub_rows: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Titles for the user's starred hubs, resolved against THIS archive: a legacy record
    id → the record title; a hub id (UUID or ``r:<record>:<n>``) → the hub title."""
    if not viewer_context:
        return {}
    favorites = viewer_context.get("favorite_hubs") or []
    titles = {str(r.get("id")): str(r.get("title") or "") for r in records}
    for row in hub_rows or []:
        hub = row.get("hub") or {}
        titles.setdefault(str(hub.get("id")), str(hub.get("title") or ""))
    return {str(f): titles[str(f)] for f in favorites if str(f) in titles}


def emit_viewer_payload(
    z: ZipEntries,
    manifest: dict[str, Any],
    data: dict[str, Any],
    viewer_context: dict[str, Any] | None,
    previews: dict[str, Any],
    assets: ViewerAssets,
) -> None:
    """Write :func:`iter_viewer_payload` into a synchronous ``ZipEntries``."""
    for path, payload in iter_viewer_payload(manifest, data, viewer_context, previews, assets):
        z.write_path(path, payload)


def iter_viewer_payload(
    manifest: dict[str, Any],
    data: dict[str, Any],
    viewer_context: dict[str, Any] | None,
    previews: dict[str, Any],
    assets: ViewerAssets,
) -> Iterator[tuple[str, str | bytes]]:
    """Yield the viewer bundle and this archive's data shards as ``(path, payload)``, one
    member at a time, so an async ZIP sink writes each before the next is serialized.

    ``assets`` is the already-loaded committed bundle (the caller loads it up front —
    see ``build_portable_archive`` — so a missing/stale bundle is caught before any
    decryption happens; this function never re-reads it).

    Boot goes LAST: it is the file that tells the viewer what exists, so an archive
    truncated mid-write has no boot payload and reports itself broken instead of silently
    rendering a partial chart.
    """
    if assets.manifest.get("boot_protocol") != BOOT_PROTOCOL:
        raise RuntimeError(
            f"viewer bundle speaks boot protocol {assets.manifest.get('boot_protocol')!r}, "
            f"this exporter speaks {BOOT_PROTOCOL} — run `npm run build:viewer` and commit "
            f"app/export/viewer_assets (see viewer/CLAUDE.md)"
        )

    yield f"{_VIEWER_DIR}app.js", assets.app_js
    yield f"{_VIEWER_DIR}app.css", assets.app_css
    yield f"{_VIEWER_DIR}THIRD-PARTY-LICENSES.txt", assets.third_party_licences
    yield f"{_VIEWER_DIR}viewer-manifest.json", json.dumps(assets.manifest, indent=2)

    created_at = str(manifest.get("created_at") or "")
    document_counts: dict[str, int] = {}
    for doc in data.get("documents") or []:
        collection_id = doc.get("collection_id")
        if collection_id:
            document_counts[str(collection_id)] = document_counts.get(str(collection_id), 0) + 1

    datasets: list[dict[str, Any]] = []
    for key in VIEWER_DATASETS:
        if key not in data:
            continue
        rows = _api_rows(
            key, data[key] or [], created_at=created_at, document_counts=document_counts
        )
        if key == "measurements":
            # The one dataset worth ordering before splitting: series-then-time means each
            # shard covers one contiguous span the viewer can accept or skip whole. The export
            # hands its readings over in this order.
            readings = data[key]
            if isinstance(readings, list):
                readings = sorted(readings, key=_series_order)
            rows = _api_rows(key, readings, created_at=created_at, document_counts=document_counts)
            datasets.append((yield from _shard_rows(key, rows, span_field="measured_at")))
            datasets.append(
                (
                    yield from _shard_rows(
                        MEASUREMENTS_DAILY_KEY, daily_buckets(readings), span_field="day"
                    )
                )
            )
        else:
            datasets.append((yield from _shard_rows(key, rows)))

    # Derived: the hubs resolved at export time.
    datasets.append((yield from _shard_rows(HUB_DATA_KEY, data.get(HUB_DATA_KEY) or [])))

    boot = {
        "boot_protocol": BOOT_PROTOCOL,
        "manifest": manifest,
        "viewer_context": viewer_context,
        "favorite_hub_titles": _favorite_hub_titles(
            viewer_context, data.get("records") or [], data.get(HUB_DATA_KEY) or []
        ),
        "datasets": datasets,
        "previews": previews,
    }
    # Optional versioned metadata mirrors contract.ts.
    for key in (
        "measurement_units",
        "measurement_policy_version",
        "resolved_measurement_ranges",
        "urgent_resources",
        "nutrient_reference",
    ):
        if key in manifest:
            boot[key] = manifest[key]
    yield f"{_DATA_DIR}boot.js", _statement("boot", 0, json.dumps(boot, separators=(",", ":")))
