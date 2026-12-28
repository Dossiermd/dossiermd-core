"""Pure bounded health importers; production callers use parser_algorithms only."""

from __future__ import annotations

import datetime
import math
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from itertools import chain
from typing import Literal, Protocol
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException

from app.services.import_issues import ImportIssueCode, ParsedImportIssue, append_import_issue
from app.services.parser_limits import (
    STOP_WARNING,
    TAIL_WARNING,
    BoundedXmlTarget,
    HealthBudget,
    HealthStop,
    iter_csv_rows,
    iter_json_records,
    parse_xml_chunks,
)
from app.services.zip_decode import (
    HealthDecodeBudget,
    admit_health_zip,
    iter_admitted_member_chunks,
)
from parser_runner.algorithms import HealthResult
from parser_runner.clinical_types import MAX_PARSE_ROWS as MAX_PARSE_ROWS
from parser_runner.clinical_types import FormatGuess, ImportedSample, MetricType
from parser_runner.contract import ParserCode, ParserFailure

_ALIASES: dict[str, MetricType] = {
    "steps": MetricType.steps,
    "step count": MetricType.steps,
    "weight": MetricType.weight,
    "body weight": MetricType.weight,
    "height": MetricType.height,
    "bmi": MetricType.bmi,
    "body mass index": MetricType.bmi,
    "blood pressure": MetricType.blood_pressure,
    "bp": MetricType.blood_pressure,
    "heart rate": MetricType.heart_rate,
    "heartrate": MetricType.heart_rate,
    "hr": MetricType.heart_rate,
    "pulse": MetricType.heart_rate,
    "bpm": MetricType.heart_rate,
    # Was mapped onto plain `heart_rate`, which mixed resting readings into the general
    # HR series and flattened both. Now its own first-class metric.
    "resting heart rate": MetricType.resting_heart_rate,
    "resting hr": MetricType.resting_heart_rate,
    "rhr": MetricType.resting_heart_rate,
    # HRV is method-specific: a bare "hrv" column is RMSSD by convention (what Health
    # Connect and most rings report); SDNN must be named explicitly or it would be
    # silently averaged in with RMSSD values roughly twice its size.
    "hrv": MetricType.hrv,
    "heart rate variability": MetricType.hrv,
    "rmssd": MetricType.hrv,
    "hrv rmssd": MetricType.hrv,
    "sdnn": MetricType.hrv_sdnn,
    "hrv sdnn": MetricType.hrv_sdnn,
    "vo2max": MetricType.vo2max,
    "vo2 max": MetricType.vo2max,
    "cardio fitness": MetricType.vo2max,
    "calories burned": MetricType.calories_burned,
    "calories": MetricType.calories_burned,
    "total calories": MetricType.calories_burned,
    "active calories": MetricType.active_calories,
    "active energy": MetricType.active_calories,
    "blood glucose": MetricType.blood_glucose,
    "glucose": MetricType.blood_glucose,
    "blood sugar": MetricType.blood_glucose,
    "temperature": MetricType.temperature,
    "body temperature": MetricType.temperature,
    "temp": MetricType.temperature,
    "oxygen saturation": MetricType.oxygen_saturation,
    "spo2": MetricType.oxygen_saturation,
    "oxygen": MetricType.oxygen_saturation,
    "respiratory rate": MetricType.respiratory_rate,
    "respiration": MetricType.respiratory_rate,
    "waist": MetricType.waist,
    "waist circumference": MetricType.waist,
    "head circumference": MetricType.head_circumference,
    "peak flow": MetricType.peak_flow,
    "inr": MetricType.inr,
}

_CUSTOM_ALIASES: dict[str, str] = {
    "water": "hydration",
    "water intake": "hydration",
    "dietary water": "hydration",
}


def day_stamp(day: datetime.date) -> datetime.datetime:
    """When a figure for a whole day is stored: 10:00 UTC, which falls on that same calendar day
    everywhere from UTC-10 (Hawaii) to UTC+13:59 (New Zealand, Tonga). No instant suits every
    zone, and one that followed the account's zone would import a day twice after a move."""
    return datetime.datetime.combine(day, datetime.time(10), tzinfo=datetime.UTC)


@dataclass
class DayFigure(ImportedSample):
    """A connector's figure for a whole day, with ``measured_at`` = its ``day_stamp``."""


def _norm(s: str) -> str:
    return " ".join(s.strip().lower().replace("_", " ").split())


def resolve_metric(name: str) -> MetricType | None:
    return _ALIASES.get(_norm(name))


def _parse_dt(s: str) -> datetime.datetime:
    s = s.strip()
    if not s:
        raise ValueError("missing date/time")
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        dt = None
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            raise ValueError(f"unrecognised date/time '{s}'") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.UTC)
    return dt


def _pick(cols: dict[str, str], *names: str) -> str | None:
    for n in names:
        if n in cols:
            return cols[n]
    return None


def _csv_columns(headers: list[str]) -> dict[str, str]:
    """Ignore server-derived columns before resolving metrics or detecting a format."""
    return {
        low: h
        for h in headers
        if (low := (h or "").strip().lower()) and not low.startswith("canonical_")
    }


_HK_QUANTITY: dict[str, tuple[MetricType, str | None]] = {
    "HKQuantityTypeIdentifierBodyMass": (MetricType.weight, None),
    "HKQuantityTypeIdentifierHeight": (MetricType.height, None),
    "HKQuantityTypeIdentifierBodyMassIndex": (MetricType.bmi, None),
    "HKQuantityTypeIdentifierHeartRate": (MetricType.heart_rate, None),
    "HKQuantityTypeIdentifierRestingHeartRate": (MetricType.resting_heart_rate, None),
    "HKQuantityTypeIdentifierStepCount": (MetricType.steps, None),
    "HKQuantityTypeIdentifierBloodGlucose": (MetricType.blood_glucose, None),
    "HKQuantityTypeIdentifierOxygenSaturation": (MetricType.oxygen_saturation, None),
    "HKQuantityTypeIdentifierBodyTemperature": (MetricType.temperature, None),
    "HKQuantityTypeIdentifierRespiratoryRate": (MetricType.respiratory_rate, None),
    "HKQuantityTypeIdentifierWaistCircumference": (MetricType.waist, None),
    "HKQuantityTypeIdentifierBodyFatPercentage": (MetricType.other, "body_fat"),
    "HKQuantityTypeIdentifierVO2Max": (MetricType.vo2max, None),
    "HKQuantityTypeIdentifierDistanceWalkingRunning": (MetricType.other, "distance"),
    "HKQuantityTypeIdentifierActiveEnergyBurned": (MetricType.active_calories, None),
    "HKQuantityTypeIdentifierFlightsClimbed": (MetricType.other, "floors"),
    "HKQuantityTypeIdentifierDietaryWater": (MetricType.other, "hydration"),
    # Apple exposes HRV as SDNN — a DIFFERENT method from the RMSSD that Health Connect
    # (and the apps writing to it) report; the two differ ~2×, so keep them in separate series
    # rather than conflating them under one `hrv` because measurement methods differ.
    "HKQuantityTypeIdentifierHeartRateVariabilitySDNN": (MetricType.hrv_sdnn, None),
}

_HK_BP = {
    "HKQuantityTypeIdentifierBloodPressureSystolic": "sys",
    "HKQuantityTypeIdentifierBloodPressureDiastolic": "dia",
}


MAX_UNZIPPED_BYTES = 100 * 1024 * 1024


def _parse_apple_dt(s: str) -> datetime.datetime:
    s = s.strip()
    try:  # Apple format: "2024-01-02 08:30:00 +0000"
        return datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        return _parse_dt(s)


_GFIT_COLS: list[tuple[str, MetricType, str | None, str | None, float]] = [
    ("step count", MetricType.steps, None, "steps", 1.0),
    ("average heart rate", MetricType.heart_rate, None, "bpm", 1.0),
    ("average weight", MetricType.weight, None, "kg", 1.0),
    ("calories", MetricType.other, "calories", "kcal", 1.0),
    ("distance", MetricType.other, "distance", "km", 0.001),  # metres -> km
]

_LIBRE_TS_FORMATS = (
    "%m-%d-%Y %I:%M %p",
    "%m-%d-%Y %H:%M",
    "%d-%m-%Y %I:%M %p",
    "%d-%m-%Y %H:%M",
    "%Y/%m/%d %H:%M",
    "%m/%d/%Y %H:%M",
    "%d/%m/%Y %H:%M",
    "%Y-%m-%d %H:%M",
    "%d.%m.%Y %H:%M",
)


def _parse_libre_dt(s: str) -> datetime.datetime:
    s = s.strip()
    for fmt in _LIBRE_TS_FORMATS:
        try:
            dt = datetime.datetime.strptime(s, fmt)
            return dt.replace(tzinfo=datetime.UTC) if dt.tzinfo is None else dt
        except ValueError:
            continue
    return _parse_dt(s)


_FITBIT_DT_FORMATS = (
    "%m/%d/%y %H:%M:%S",
    "%m/%d/%y",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y",
    "%Y-%m-%dT%H:%M:%S",
)


def _parse_fitbit_dt(s: str) -> datetime.datetime:
    s = s.strip()
    for fmt in _FITBIT_DT_FORMATS:
        try:
            dt = datetime.datetime.strptime(s, fmt)
            return dt.replace(tzinfo=datetime.UTC) if dt.tzinfo is None else dt
        except ValueError:
            continue
    return _parse_dt(s)


_GARMIN_COLS: list[tuple[str, MetricType, str | None]] = [
    ("weight", MetricType.weight, None),
    ("bmi", MetricType.bmi, None),
    ("body fat", MetricType.other, "body_fat"),
    ("resting heart rate", MetricType.resting_heart_rate, None),
    ("steps", MetricType.steps, None),
]

_GARMIN_DT_FORMATS = ("%b %d, %Y %H:%M:%S", "%b %d, %Y", "%b %d, %Y %I:%M %p")


def _garmin_num_unit(cell: str) -> tuple[float, str | None] | None:
    """Split a Garmin cell like '81.0 kg' / '18.2 %' / '9,034' into (value, unit).
    Returns None for blanks and the '--' placeholder Garmin uses for missing data."""
    cell = cell.strip().replace(",", "")  # drop thousands separators (en locale)
    if not cell or set(cell) <= {"-"}:
        return None
    m = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*(.*)$", cell)
    if not m:
        return None
    return float(m.group(1)), (m.group(2).strip() or None)


def _garmin_dt(s: str) -> datetime.datetime:
    s = s.strip()
    for fmt in _GARMIN_DT_FORMATS:
        try:
            dt = datetime.datetime.strptime(s, fmt)
            return dt.replace(tzinfo=datetime.UTC)
        except ValueError:
            continue
    return _parse_dt(s)


_ROW_ERROR_RE = re.compile(r"^[Rr]ow \d+: ")


def count_failed_rows(errors: list[str]) -> int:
    """How many ROWS the parser could not read — the honest `skipped`.

    THE ONE predicate: a message counts as a failed row IF AND ONLY IF it matches
    ``^row \\d+: ``. Nothing else in this module emits that prefix, so it cannot
    over-count. For a CSV, N is the source line. Apple Health and Fitbit have no rows: N is
    the record's position among the file's ``<Record>`` elements, or in its JSON array (each
    file in a Fitbit archive starts again at 1).

    Everything below is a WHOLE-FILE or SUMMARY message and counts ZERO rows:
      "the file is empty or has no header row"
      "CSV needs at least a metric column, a value column, and a date/time column"
      "not a LibreView export (no 'Device Timestamp' column found)"
      "not a Dexcom Clarity export (no Timestamp / Glucose Value columns found)"
      "Garmin CSV needs a 'Time'/'Date' column" / "Google Fit CSV needs a 'Date' column"
      "no recognised ... records found" / "no glucose readings found in the ... export"
      "could not read ... export: {exc}" / "malformed Apple Health XML: {exc}"
      "stopped after {MAX_PARSE_ROWS} readings (very large export)"
      "only the first {MAX_IMPORT_ROWS} readings were imported"
      "skipped {n} reading(s) already imported"
      "refused {n} implausible reading(s)"

    This is the whole reason `skipped` was wrong: it was ``len(errors)``, and
    `errors` gains a duplicates line AND a rejected line, so it read 1-2 regardless of
    file size. It lives HERE, beside the parsers, so it cannot drift from the strings it
    matches.
    """
    return sum(1 for e in errors if _ROW_ERROR_RE.match(e))


FORMAT_LABELS: dict[str, str] = {
    "csv": "Generic CSV",
    "apple_health": "Apple Health",
    "google_fit": "Google Fit",
    "libreview": "FreeStyle Libre (LibreView)",
    "dexcom": "Dexcom (Clarity)",
    "fitbit": "Fitbit",
    "garmin": "Garmin Connect",
}


def _file_errors(issues: list[ParsedImportIssue] | None) -> list[str]:
    errors: list[str] = []
    append_import_issue(errors, issues, row=None, column=None, code="unreadable_file")
    return errors


def _row_issue(
    budget: HealthBudget,
    errors: list[str],
    issues: list[ParsedImportIssue] | None,
    *,
    row: int,
    column: str,
    code: ImportIssueCode,
    value: str | None = None,
) -> None:
    # Admit the existing error slot before constructing any diagnostic projection.
    budget.error(errors, "")
    errors.pop()
    append_import_issue(errors, issues, row=row, column=column, code=code, value=value)


def _parse_csv_core(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    """Parse a generic readings CSV. Recognised headers (case-insensitive): a
    metric column (``metric``/``type``), ``value`` (BP may be ``120/80`` or use a
    separate ``value2``/``diastolic``), optional ``unit``, a date column
    (``date``/``timestamp``/``measured_at``), and optional ``notes``/``name``.
    Returns (samples, per-row error messages)."""
    reader = _DictRows(iter_csv_rows(chunks), budget)
    if not reader.fieldnames:
        return ([], _file_errors(issues))
    cols = _csv_columns(reader.fieldnames)
    metric_c = _pick(cols, "metric", "type", "metric type")
    value_c = _pick(cols, "value", "amount", "reading")
    value2_c = _pick(cols, "value2", "diastolic", "secondary")
    unit_c = _pick(cols, "unit", "units")
    # A DossierMD CSV re-imports its entered observation. The complete family is
    # selected, blank secondary/unit cells stay blank, and a partial family never falls back
    # to the primary (canonical) columns.
    entered_keys = ("entered_value", "entered_value2", "entered_unit")
    entered_family = any(key in cols for key in entered_keys)
    entered_end = 0
    if entered_family:
        if not all(key in cols for key in entered_keys):
            return ([], _file_errors(issues))
        value_c, value2_c, unit_c = (cols[key] for key in entered_keys)
        last = {name: i for i, name in enumerate(reader.fieldnames)}  # duplicate header: last wins
        entered_end = max(last[cols[key]] for key in entered_keys) + 1
    date_c = _pick(
        cols, "measured_at", "measured at", "timestamp", "datetime", "date", "time", "date/time"
    )
    notes_c = _pick(cols, "notes", "note")
    custom_c = _pick(cols, "custom metric", "name", "label")
    if not (metric_c and value_c and date_c):
        return ([], _file_errors(issues))
    samples = budget.output
    errors = budget.messages
    for i, row in reader:
        if entered_family and reader.width < entered_end:
            # A short row is missing entered cells: counted, never read from the primary columns.
            _row_issue(budget, errors, issues, row=i, column="Value", code="missing_value")
            continue
        name = (row.get(metric_c) or "").strip()
        raw = (row.get(value_c) or "").strip()
        custom_name = (row.get(custom_c) or "").strip() if custom_c else ""
        if not name and (not raw) and (not custom_name):
            continue
        mt = resolve_metric(name) if name else None
        custom = None
        if mt is None:
            if not (name or custom_name):
                _row_issue(budget, errors, issues, row=i, column="Metric", code="missing_value")
                continue
            mt = MetricType.other
            custom = custom_name or name
            custom = _CUSTOM_ALIASES.get(_norm(custom), custom)
        if not raw:
            _row_issue(budget, errors, issues, row=i, column="Value", code="missing_value")
            continue
        value2: float | None = None
        numeric_cell = raw
        try:
            if mt == MetricType.blood_pressure and "/" in raw:
                parts = [p.strip() for p in raw.split("/")]
                if len(parts) != 2:
                    raise ValueError
                value, value2 = float(parts[0]), float(parts[1])
            else:
                value = float(raw)
                if not math.isfinite(value):
                    raise ValueError
                if value2_c and (row.get(value2_c) or "").strip():
                    numeric_cell = row[value2_c].strip()
                    value2 = float(numeric_cell)
            if not math.isfinite(value) or (value2 is not None and not math.isfinite(value2)):
                raise ValueError
        except ValueError:
            bp = mt == MetricType.blood_pressure
            _row_issue(
                budget,
                errors,
                issues,
                row=i,
                column="Blood pressure" if bp else "Value",
                code="invalid_bp" if bp else "not_number",
                value=numeric_cell,
            )
            continue
        try:
            measured_at = _parse_dt(row.get(date_c) or "")
        except ValueError:
            _row_issue(budget, errors, issues, row=i, column="Date/time", code="invalid_date")
            continue
        _emit(
            samples,
            budget,
            metric_type=mt,
            value=value,
            value2=value2,
            unit=(row.get(unit_c) or "").strip() or None if unit_c else None,
            measured_at=measured_at,
            custom_metric=custom,
            notes=(row.get(notes_c) or "").strip() or None if notes_c else None,
        )
    return (samples, errors)


def _parse_google_fit_core(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    """Parse Google Fit's 'Daily activity metrics.csv' (or the Takeout zip)."""
    reader = _DictRows(iter_csv_rows(chunks), budget)
    if not reader.fieldnames:
        return ([], _file_errors(issues))
    headers = _csv_columns(reader.fieldnames)
    date_col = next((orig for low, orig in headers.items() if low == "date"), None)
    if date_col is None:
        return ([], _file_errors(issues))
    mapped = [
        (orig, mt, custom, unit, scale)
        for sub, mt, custom, unit, scale in _GFIT_COLS
        for low, orig in headers.items()
        if sub in low
    ]
    samples = budget.output
    errors = budget.messages
    for i, row in reader:
        date_s = (row.get(date_col) or "").strip()
        if not date_s:
            continue
        try:
            ts = _parse_dt(date_s)
        except ValueError:
            _row_issue(budget, errors, issues, row=i, column="Date/time", code="invalid_date")
            continue
        for col, mt, custom, unit, scale in mapped:
            raw_v = (row.get(col) or "").strip()
            if not raw_v:
                continue
            try:
                _emit(samples, budget, mt, float(raw_v) * scale, None, unit, ts, custom, None)
            except ValueError:
                continue
    if not samples and (not errors):
        errors.extend(_file_errors(issues))
    return (samples, errors)


def _parse_garmin_core(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    """Parse a Garmin Connect 'Export to CSV' metric export."""
    reader = _DictRows(iter_csv_rows(chunks), budget)
    if not reader.fieldnames:
        return ([], _file_errors(issues))
    headers = _csv_columns(reader.fieldnames)
    date_col = next(
        (orig for low, orig in headers.items() if low in ("time", "date", "datetime")), None
    )
    if date_col is None:
        return ([], _file_errors(issues))
    mapped = [
        (orig, mt, custom)
        for sub, mt, custom in _GARMIN_COLS
        for low, orig in headers.items()
        if low == sub or low.startswith(sub + " ") or low.startswith(sub + "(")
    ]
    if not mapped:
        return ([], _file_errors(issues))
    samples = budget.output
    errors = budget.messages
    for i, row in reader:
        date_s = (row.get(date_col) or "").strip()
        if not date_s:
            continue
        try:
            ts = _garmin_dt(date_s)
        except ValueError:
            _row_issue(budget, errors, issues, row=i, column="Date/time", code="invalid_date")
            continue
        for col, mt, custom in mapped:
            parsed = _garmin_num_unit(row.get(col) or "")
            if parsed is None:
                continue
            value, unit = parsed
            _emit(samples, budget, mt, value, None, unit, ts, custom, None)
    if not samples and (not errors):
        errors.extend(_file_errors(issues))
    return (samples, errors)


def _parse_libreview_core(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    """Parse an Abbott LibreView glucose-history CSV into blood-glucose readings."""
    rows = iter(iter_csv_rows(chunks))
    for source_line, header in rows:  # noqa: B007 -- retain the header's source offset
        if any("device timestamp" in h for h in _csv_columns(header)):
            break
    else:
        return ([], _file_errors(issues))
    reader = _DictRows(chain(((source_line, header),), rows), budget)
    cols = _csv_columns(reader.fieldnames or [])

    def find(prefix: str) -> str | None:
        return next((orig for low, orig in cols.items() if low.startswith(prefix)), None)

    ts_col = find("device timestamp") or find("timestamp")
    priority = [
        c for c in (find("historic glucose"), find("scan glucose"), find("strip glucose")) if c
    ]
    if not (ts_col and priority):
        return ([], _file_errors(issues))
    samples = budget.output
    errors = budget.messages
    for i, row in reader:
        when = (row.get(ts_col) or "").strip()
        col = next((c for c in priority if (row.get(c) or "").strip()), None)
        if not when or col is None:
            continue
        try:
            value = float(row[col].strip())
        except ValueError:
            _row_issue(
                budget,
                errors,
                issues,
                row=i,
                column="Value",
                code="not_number",
                value=row[col].strip(),
            )
            continue
        try:
            ts = _parse_libre_dt(when)
        except ValueError:
            _row_issue(budget, errors, issues, row=i, column="Date/time", code="invalid_date")
            continue
        unit = "mmol/L" if "mmol" in col.lower() else "mg/dL"
        _emit(samples, budget, MetricType.blood_glucose, value, None, unit, ts, None, None)
    if not samples and (not errors):
        errors.extend(_file_errors(issues))
    return (samples, errors)


def _parse_dexcom_core(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    """Parse a Dexcom Clarity glucose-export CSV into blood-glucose readings."""
    reader = _DictRows(iter_csv_rows(chunks), budget)
    cols = _csv_columns(reader.fieldnames or [])
    ts_col = next((orig for low, orig in cols.items() if low.startswith("timestamp")), None)
    gl_col = next((orig for low, orig in cols.items() if low.startswith("glucose value")), None)
    if not (ts_col and gl_col):
        return ([], _file_errors(issues))
    unit = "mmol/L" if "mmol" in gl_col.lower() else "mg/dL"
    samples = budget.output
    errors = budget.messages
    for i, row in reader:
        raw = (row.get(gl_col) or "").strip()
        when = (row.get(ts_col) or "").strip()
        if not raw or not when:
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        try:
            ts = _parse_dt(when)
        except ValueError:
            _row_issue(budget, errors, issues, row=i, column="Date/time", code="invalid_date")
            continue
        _emit(samples, budget, MetricType.blood_glucose, value, None, unit, ts, None, None)
    if not samples and (not errors):
        errors.extend(_file_errors(issues))
    return (samples, errors)


class _DictRows:
    def __init__(self, rows: Iterable[tuple[int, list[str]]], budget: HealthBudget) -> None:
        self.rows = iter(rows)
        budget.csv_rows = self.rows
        self.fieldnames = next(self.rows, (1, []))[1]
        self.width = 0  # cells the last yielded row actually had, before padding

    def __iter__(self) -> Iterator[tuple[int, dict[str, str]]]:
        for source_line, row in self.rows:
            if row:
                self.width = len(row)
                # Match DictReader's duplicate-header (last wins) and missing-cell rules.
                yield (
                    source_line,
                    dict(
                        zip(
                            self.fieldnames,
                            row + [""] * max(0, len(self.fieldnames) - len(row)),
                            strict=False,
                        )
                    ),
                )


def _emit(
    samples: list[ImportedSample],
    budget: HealthBudget,
    metric_type: MetricType,
    value: float,
    value2: float | None,
    unit: str | None,
    measured_at: datetime.datetime,
    custom_metric: str | None = None,
    notes: str | None = None,
) -> None:
    if not math.isfinite(value) or (value2 is not None and not math.isfinite(value2)):
        raise ValueError("non-finite reading")
    budget.reserve()
    samples.append(
        ImportedSample(metric_type, value, value2, unit, measured_at, custom_metric, notes)
    )


def _bounded(
    core: Callable[..., tuple[list[ImportedSample], list[str]]],
    chunks: Iterable[bytes],
    *,
    budget: HealthBudget,
    **options: object,
) -> tuple[list[ImportedSample], list[str]]:
    try:
        budget.csv_rows = None
        samples, errors = core(chunks, budget=budget, **options)
        if budget.csv_rows is not None:
            for _ in budget.csv_rows:
                pass
    except HealthStop:
        samples, errors = budget.output, budget.messages
    except (ParseError, DefusedXmlException, UnicodeError, LookupError):
        raise ParserFailure(ParserCode.invalid_request) from None
    if budget.parse_limit_reached:
        errors = [
            STOP_WARNING,
            TAIL_WARNING,
            *[e for e in errors if e not in (STOP_WARNING, TAIL_WARNING)],
        ]
    return samples, errors


def parse_csv_chunks(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bounded(_parse_csv_core, chunks, budget=budget, issues=issues)


def parse_google_fit_chunks(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bounded(_parse_google_fit_core, chunks, budget=budget, issues=issues)


def parse_garmin_chunks(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bounded(_parse_garmin_core, chunks, budget=budget, issues=issues)


def parse_libreview_chunks(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bounded(_parse_libreview_core, chunks, budget=budget, issues=issues)


def parse_dexcom_chunks(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bounded(_parse_dexcom_core, chunks, budget=budget, issues=issues)


class _AppleTarget(BoundedXmlTarget):
    def __init__(self, budget: HealthBudget, issues: list[ParsedImportIssue] | None) -> None:
        super().__init__()
        self.budget = budget
        self.issues = issues
        self.records = 0
        self.bp: dict[datetime.datetime, dict[str, float]] = {}

    def doctype(self, name: str, sysid: str | None, pubid: str | None) -> None:
        # Apple exports include inert ELEMENT/ATTLIST declarations. Only this
        # root without external identifiers is allowed, under the shared token cap.
        if name != "HealthData" or sysid is not None or pubid is not None:
            super().doctype(name, sysid, pubid)

    def on_start(self, tag: str, attrs: dict[str, str]) -> None:
        if tag != "record":
            return
        self.records += 1
        rtype = attrs.get("type", "")
        if rtype not in _HK_BP and rtype not in _HK_QUANTITY:
            return
        raw = attrs.get("value", "").strip()
        try:
            value = float(raw)
            if not math.isfinite(value):
                raise ValueError
        except ValueError:
            self._unreadable("Value", "not_number" if raw else "missing_value", raw)
            return
        try:
            ts = _parse_apple_dt(
                attrs.get("startDate") or attrs.get("creationDate") or attrs.get("endDate") or ""
            )
        except ValueError:
            self._unreadable("Date/time", "invalid_date")
            return
        if rtype in _HK_BP:
            if ts not in self.bp:
                self.budget.reserve()
                self.bp[ts] = {}
                self.budget.pending_bp = max(self.budget.pending_bp, len(self.bp))
            self.bp[ts][_HK_BP[rtype]] = value
            return
        mt, custom = _HK_QUANTITY[rtype]
        unit = attrs.get("unit", "").strip() or None
        if (mt == MetricType.oxygen_saturation or custom == "body_fat") and value <= 1:
            value, unit = value * 100, "%"
        _emit(self.budget.output, self.budget, mt, value, None, unit, ts, custom, None)

    def _unreadable(self, column: str, code: ImportIssueCode, value: str | None = None) -> None:
        # Apple writes every record inside a Correlation at the top level too: count it once.
        if len(self.stack) > 1 and self.stack[-2].tag == "correlation":
            return
        _row_issue(
            self.budget,
            self.budget.messages,
            self.issues,
            row=self.records,
            column=column,
            code=code,
            value=value,
        )


def _parse_apple_health_core(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    target = _AppleTarget(budget, issues)
    try:
        parse_xml_chunks(chunks, target)
    finally:
        # BP components reserve exactly one sample slot; final emission spends no second slot.
        for ts, pair in target.bp.items():
            if "sys" in pair and "dia" in pair:
                budget.output.append(
                    ImportedSample(
                        MetricType.blood_pressure, pair["sys"], pair["dia"], "mmHg", ts, None, None
                    )
                )
    return budget.output, budget.messages or ([] if budget.output else _file_errors(issues))


def parse_apple_health_chunks(
    chunks: Iterable[bytes], *, budget: HealthBudget, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bounded(_parse_apple_health_core, chunks, budget=budget, issues=issues)


FitbitMemberKind = Literal["bare", "weight", "steps", "resting_heart_rate", "ignored"]


def _fitbit_kind(name: str) -> FitbitMemberKind:
    base = name.lower().rsplit("/", 1)[-1]
    if not name:
        return "bare"
    if not base.endswith(".json"):
        return "ignored"
    if base.startswith("weight"):
        return "weight"
    if base.startswith("steps"):
        return "steps"
    return "resting_heart_rate" if "resting_heart_rate" in base else "ignored"


def _parse_fitbit_core(
    chunks: Iterable[bytes],
    *,
    budget: HealthBudget,
    member: FitbitMemberKind,
    issues: list[ParsedImportIssue] | None = None,
) -> tuple[list[ImportedSample], list[str]]:
    first = True
    for i, r in enumerate(iter_json_records(chunks), start=1):
        if first:
            if member == "bare":
                member = "weight" if "weight" in r else "ignored"
            first = False
        if member == "weight":
            value = r.get("weight")
            when = f"{r.get('date', '')} {r.get('time', '')}"
        elif member in ("steps", "resting_heart_rate"):
            value = r.get("value")
            if member == "resting_heart_rate" and isinstance(value, dict):
                value = value.get("value")
            when = str(r.get("dateTime", ""))
        else:
            continue
        if value is None:
            continue
        try:
            ts = _parse_fitbit_dt(when)
        except ValueError:
            _row_issue(
                budget, budget.messages, issues, row=i, column="Date/time", code="invalid_date"
            )
            continue
        try:
            number = float(value)
            if member == "weight":
                _emit(budget.output, budget, MetricType.weight, number, None, None, ts)
                if r.get("bmi") is not None:
                    value = r["bmi"]
                    _emit(budget.output, budget, MetricType.bmi, float(value), None, None, ts)
                continue
            if not math.isfinite(number):
                raise ParserFailure(ParserCode.invalid_request)
            if member == "steps":
                if ts.date() not in budget.steps:
                    budget.reserve()
                    budget.steps[ts.date()] = 0.0
                total = budget.steps[ts.date()] + number
                if not math.isfinite(total):
                    raise ParserFailure(ParserCode.invalid_request)
                budget.steps[ts.date()] = total
            else:
                _emit(budget.output, budget, MetricType.resting_heart_rate, number, None, "bpm", ts)
        except (ValueError, TypeError):
            _row_issue(
                budget,
                budget.messages,
                issues,
                row=i,
                column="Value",
                code="not_number",
                value=str(value),
            )
    return budget.output, budget.messages


def _flush_steps(budget: HealthBudget) -> None:
    for day, total in budget.steps.items():
        budget.output.append(
            ImportedSample(
                MetricType.steps,
                total,
                None,
                "steps",
                day_stamp(day),
                None,
                None,
            )
        )
    budget.steps.clear()


def parse_fitbit_chunks(
    chunks: Iterable[bytes],
    *,
    budget: HealthBudget,
    member: FitbitMemberKind,
    issues: list[ParsedImportIssue] | None = None,
) -> tuple[list[ImportedSample], list[str]]:
    samples, errors = _bounded(
        _parse_fitbit_core, chunks, budget=budget, member=member, issues=issues
    )
    _flush_steps(budget)
    return samples, errors or ([] if samples else _file_errors(issues))


_UNKNOWN = FormatGuess("csv", "unknown")
_SNIFF_BYTES = 65536
_SNIFF_LINES = 20


def _detect_prefix(prefix: bytes) -> FormatGuess:
    head = prefix.lstrip(b"\xef\xbb\xbf \t\r\n")
    if (
        b"<HealthData" in prefix[:8192]
        or b"<\x00H\x00e\x00a\x00l\x00t\x00h\x00D\x00a\x00t\x00a" in prefix[:8192]
        or b"\x00<\x00H\x00e\x00a\x00l\x00t\x00h\x00D\x00a\x00t\x00a" in prefix[:8192]
    ):
        return FormatGuess("apple_health", "certain")
    if head.startswith(b"<") or prefix.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _UNKNOWN
    if head.startswith(b"["):
        # The same lexical reader admits the first object; no whole-array JSON load.
        try:
            first = next(iter(iter_json_records((prefix,))), {})
        except ParserFailure as exc:
            if exc.code == ParserCode.input_limit_exceeded:
                raise
            first = {}
        if "weight" in first:
            return FormatGuess("fitbit", "certain")
        if "dateTime" in first and "value" in first:
            return FormatGuess("fitbit", "ask")
        return _UNKNOWN
    lines = []
    for _, row in iter_csv_rows((prefix,)):
        lines.append(_csv_columns(row))
        if len(lines) >= _SNIFF_LINES:
            break
    if any("device timestamp" in h for cols in lines for h in cols):
        return FormatGuess("libreview", "ask")
    cells = set(next((cols for cols in lines if cols), {}))
    if any(c.startswith("timestamp") for c in cells) and any(
        c.startswith("glucose value") for c in cells
    ):
        return FormatGuess("dexcom", "ask")
    if "date" in cells and any(sub in c for c in cells for sub, *_ in _GFIT_COLS):
        return FormatGuess("google_fit", "ask")
    if cells & {"time", "date", "datetime"} and any(
        c == sub or c.startswith(sub + " ") or c.startswith(sub + "(")
        for c in cells
        for sub, *_ in _GARMIN_COLS
    ):
        return FormatGuess("garmin", "ask")
    return _UNKNOWN


def _zip_guess(names: tuple[str, ...]) -> FormatGuess:
    if any(n.lower().endswith("export.xml") and "cda" not in n.lower() for n in names):
        return FormatGuess("apple_health", "certain")
    if any(n.lower().endswith("daily activity metrics.csv") for n in names):
        return FormatGuess("google_fit", "certain")
    if any(_fitbit_kind(n) != "ignored" for n in names):
        return FormatGuess("fitbit", "certain")
    return _UNKNOWN


def parse_health(
    data: bytes,
    *,
    format: str | None = None,
    max_unpacked_bytes: int = 100 * 1024**2,
    max_files: int = 200,
    issues: list[ParsedImportIssue] | None = None,
) -> HealthResult:
    """One child operation owns detection, inventory, streaming and sample accounting."""
    from app.services.zip_decode import health_member_names

    if format is not None and format not in IMPORTERS:
        raise ParserFailure(ParserCode.invalid_request)
    if issues is None:
        issues = []
    budget = HealthBudget()
    decode = HealthDecodeBudget(max_files, max_unpacked_bytes, max_unpacked_bytes)
    admitted = admit_health_zip(data, budget=decode) if data[:2] == b"PK" else None
    names = health_member_names(admitted) if admitted else ()
    guess = _zip_guess(names) if admitted else _detect_prefix(data[:_SNIFF_BYTES])
    chosen = format or guess.format
    if admitted:
        if chosen == "apple_health":
            selected = [n for n in names if n.endswith("export.xml") and "cda" not in n.lower()][:1]
        elif chosen == "google_fit":
            selected = [n for n in names if n.lower().endswith("daily activity metrics.csv")][:1]
        elif chosen == "fitbit":
            selected = [n for n in names if _fitbit_kind(n) != "ignored"]
        elif chosen == "garmin":
            selected = [n for n in names if n.lower().endswith(".csv")][:1]
        else:
            raise ParserFailure(ParserCode.invalid_request)
        if not selected:
            raise ParserFailure(ParserCode.invalid_archive)
    else:
        selected = [""]
    errors: list[str] = []
    try:
        for name in selected:
            chunks = (
                iter_admitted_member_chunks(admitted, name, budget=decode)
                if admitted
                else iter((data,))
            )
            try:
                if chosen == "fitbit":
                    samples, errors = _bounded(
                        _parse_fitbit_core,
                        chunks,
                        budget=budget,
                        member=_fitbit_kind(name),
                        issues=issues,
                    )
                else:
                    samples, errors = _CHUNK_IMPORTERS[chosen](chunks, budget=budget, issues=issues)
                if not budget.parse_limit_reached:
                    for _ in chunks:
                        pass
            finally:
                chunks.close() if hasattr(chunks, "close") else None
            if budget.parse_limit_reached:
                break
        if chosen == "fitbit":
            _flush_steps(budget)
            if not budget.output and not errors:
                errors = _file_errors(issues)
    except (ValueError, TypeError, OverflowError):
        raise ParserFailure(ParserCode.invalid_request) from None
    return HealthResult(
        tuple(budget.output), tuple(errors), guess, budget.parse_limit_reached, tuple(issues)
    )


def detect_format(data: bytes, filename: str | None) -> FormatGuess:
    if data[:2] == b"PK":
        from app.services.zip_decode import health_member_names

        admitted = admit_health_zip(
            data, budget=HealthDecodeBudget(200, MAX_UNZIPPED_BYTES, MAX_UNZIPPED_BYTES)
        )
        return _zip_guess(health_member_names(admitted))
    return _detect_prefix(data[:_SNIFF_BYTES])


def _bytes_parser(
    data: bytes, format: str, *, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    result = parse_health(data, format=format, max_unpacked_bytes=MAX_UNZIPPED_BYTES, issues=issues)
    return list(result.samples), list(result.errors)


def parse_csv(
    data: bytes, *, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bytes_parser(data, "csv", issues=issues)


def parse_apple_health(
    data: bytes, *, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bytes_parser(data, "apple_health", issues=issues)


def parse_google_fit(
    data: bytes, *, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bytes_parser(data, "google_fit", issues=issues)


def parse_libreview(
    data: bytes, *, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bytes_parser(data, "libreview", issues=issues)


def parse_dexcom(
    data: bytes, *, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bytes_parser(data, "dexcom", issues=issues)


def parse_fitbit(
    data: bytes, *, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bytes_parser(data, "fitbit", issues=issues)


def parse_garmin(
    data: bytes, *, issues: list[ParsedImportIssue] | None = None
) -> tuple[list[ImportedSample], list[str]]:
    return _bytes_parser(data, "garmin", issues=issues)


_CHUNK_IMPORTERS: dict[str, Callable[..., tuple[list[ImportedSample], list[str]]]] = {
    "csv": parse_csv_chunks,
    "apple_health": parse_apple_health_chunks,
    "google_fit": parse_google_fit_chunks,
    "libreview": parse_libreview_chunks,
    "dexcom": parse_dexcom_chunks,
    "fitbit": parse_fitbit_chunks,
    "garmin": parse_garmin_chunks,
}


class HealthImporter(Protocol):
    def __call__(
        self, data: bytes, *, issues: list[ParsedImportIssue] | None = None
    ) -> tuple[list[ImportedSample], list[str]]: ...


IMPORTERS: dict[str, HealthImporter] = {
    "csv": parse_csv,
    "apple_health": parse_apple_health,
    "google_fit": parse_google_fit,
    "libreview": parse_libreview,
    "dexcom": parse_dexcom,
    "fitbit": parse_fitbit,
    "garmin": parse_garmin,
}
