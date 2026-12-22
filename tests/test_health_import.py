"""Unit tests for the file-import parsers (pure bytes -> samples; no DB/Redis)."""

from __future__ import annotations

import datetime
import io
import zipfile

import pytest

from app.models.measurement import MetricType
from app.services import health_import, parser_limits
from app.services.health_import import (
    FORMAT_LABELS,
    IMPORTERS,
    MAX_PARSE_ROWS,
    count_failed_rows,
    detect_format,
    parse_apple_health,
    parse_csv,
    parse_dexcom,
    parse_fitbit,
    parse_garmin,
    parse_google_fit,
    parse_libreview,
    resolve_metric,
)
from app.services.import_issues import ParsedImportIssue
from app.services.measurement_import import plan_import

APPLE_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_GB">
 <Record type="HKQuantityTypeIdentifierBodyMass" unit="kg" startDate="2024-03-01 08:00:00 +0000" value="81.2"/>
 <Record type="HKQuantityTypeIdentifierStepCount" unit="count" startDate="2024-03-01 23:59:00 +0000" value="9034"/>
 <Record type="HKQuantityTypeIdentifierOxygenSaturation" unit="%" startDate="2024-03-02 07:00:00 +0000" value="0.97"/>
 <Record type="HKQuantityTypeIdentifierRestingHeartRate" unit="count/min" startDate="2024-03-02 07:01:00 +0000" value="58"/>
 <Record type="HKQuantityTypeIdentifierBloodPressureSystolic" unit="mmHg" startDate="2024-03-02 07:02:00 +0000" value="122"/>
 <Record type="HKQuantityTypeIdentifierBloodPressureDiastolic" unit="mmHg" startDate="2024-03-02 07:02:00 +0000" value="79"/>
 <Record type="HKQuantityTypeIdentifierDietaryCaffeine" unit="mg" startDate="2024-03-02 07:03:00 +0000" value="95"/>
</HealthData>
"""

APPLE_DOCTYPE = b"""<!DOCTYPE HealthData [
<!-- Synthetic Apple export declarations; delimiters in comments: ] > " ' -->
<!ELEMENT HealthData (Record*)>
<!ATTLIST HealthData locale CDATA #REQUIRED>
<!ELEMENT Record EMPTY>
<!ATTLIST Record
    type CDATA #REQUIRED
    unit CDATA #IMPLIED
    startDate CDATA #REQUIRED
    value CDATA #REQUIRED>
]>"""
APPLE_XML_WITH_DOCTYPE = APPLE_XML.replace(b"<HealthData", APPLE_DOCTYPE + b"\n<HealthData", 1)


@pytest.mark.security_foundation
@pytest.mark.parametrize("zipped", [False, True])
@pytest.mark.parametrize(
    "doctype", [b"<!DOCTYPE HealthData>", APPLE_DOCTYPE], ids=["empty", "apple"]
)
def test_apple_health_accepts_inert_doctype(doctype, zipped):
    data = APPLE_XML.replace(b"<HealthData", doctype + b"\n<HealthData", 1)
    if zipped:
        data = _zip(("apple_health_export/export.xml", data))
    samples, errors = parse_apple_health(data)
    assert not errors and len(samples) == 5
    assert samples[0].value == 81.2
    assert (samples[-1].value, samples[-1].value2) == (122, 79)


@pytest.mark.security_foundation
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-be"])
@pytest.mark.parametrize("chunk_size", [1, 7, 4096])
def test_apple_health_doctype_preserves_chunk_and_encoding_boundaries(encoding, chunk_size):
    from app.services.parser_limits import HealthBudget

    data = APPLE_XML_WITH_DOCTYPE.replace(b' encoding="UTF-8"', b"").decode().encode(encoding)
    samples, errors = health_import.parse_apple_health_chunks(
        (data[i : i + chunk_size] for i in range(0, len(data), chunk_size)),
        budget=HealthBudget(),
    )
    assert not errors and len(samples) == 5
    assert samples[0].value == 81.2
    assert (samples[-1].value, samples[-1].value2) == (122, 79)


@pytest.mark.security_foundation
@pytest.mark.parametrize("zipped", [False, True])
@pytest.mark.parametrize(
    "doctype",
    [
        b"<!DOCTYPE Other>",
        b'<!DOCTYPE HealthData SYSTEM "file:///synthetic-secret">',
        b'<!DOCTYPE HealthData PUBLIC "synthetic" "https://invalid.example/health.dtd">',
        b'<!DOCTYPE HealthData [<!ENTITY sample "80">]>',
        b'<!DOCTYPE HealthData [<!ENTITY sample SYSTEM "file:///synthetic-secret">]>',
        b'<!DOCTYPE HealthData [<!ENTITY % sample "<!ELEMENT HealthData ANY>">%sample;]>',
        b'<!DOCTYPE HealthData [<!ENTITY % sample SYSTEM "https://invalid.example/health.dtd">%sample;]>',
    ],
)
def test_apple_health_doctype_keeps_entities_and_external_identifiers_forbidden(doctype, zipped):
    from parser_runner.contract import ParserFailure

    data = APPLE_XML.replace(b"<HealthData", doctype + b"\n<HealthData", 1)
    if zipped:
        data = _zip(("apple_health_export/export.xml", data))
    with pytest.raises(ParserFailure, match="invalid_request"):
        parse_apple_health(data)


@pytest.mark.security_foundation
@pytest.mark.parametrize("over", [False, True])
@pytest.mark.parametrize(
    "inert", [b"<!-- ] > ' -->", b"<?sample ]> ' ?>"], ids=["comment", "processing-instruction"]
)
def test_apple_health_doctype_has_one_cumulative_lexical_budget(over, inert):
    from app.services.parser_limits import XML_TEXT_BYTES, HealthBudget
    from parser_runner.contract import ParserFailure

    prefix = b"<!DOCTYPE HealthData [<!ELEMENT HealthData ANY>"
    tail = b"]>"
    # Many short declarations/comments must not reset the enclosing DTD budget.
    room = XML_TEXT_BYTES + 65536 + 1 - len(prefix) - len(tail)
    padding = inert * (room // len(inert))
    doctype = prefix + padding + b" " * (room - len(padding) + over) + tail
    data = APPLE_XML.replace(b"<HealthData", doctype + b"\n<HealthData", 1)
    chunks = (data[i : i + 4096] for i in range(0, len(data), 4096))
    if over:
        with pytest.raises(ParserFailure, match="input_limit_exceeded"):
            health_import.parse_apple_health_chunks(chunks, budget=HealthBudget())
    else:
        samples, errors = health_import.parse_apple_health_chunks(chunks, budget=HealthBudget())
        assert not errors and len(samples) == 5


def _by_metric(samples):
    out: dict = {}
    for s in samples:
        out.setdefault(s.metric_type, []).append(s)
    return out


def test_apple_health_xml_maps_and_pairs_bp():
    samples, errors = parse_apple_health(APPLE_XML)
    assert errors == []
    by = _by_metric(samples)
    # weight, steps, spo2, resting HR, and a paired BP reading
    assert by[MetricType.weight][0].value == 81.2
    assert by[MetricType.steps][0].value == 9034
    # SpO2 fraction expanded to a percentage
    assert by[MetricType.oxygen_saturation][0].value == 97.0
    # Resting HR is a first-class metric now (was other:resting_heart_rate).
    rhr = by[MetricType.resting_heart_rate][0]
    assert rhr.value == 58 and rhr.custom_metric is None
    # systolic/diastolic paired into one blood_pressure sample
    bp = by[MetricType.blood_pressure][0]
    assert (bp.value, bp.value2) == (122.0, 79.0)
    # unmapped types (caffeine) are silently ignored, not errored
    assert all(s.metric_type != MetricType.other or s.custom_metric for s in samples)


def test_apple_health_fixture_keeps_all_five_readings_through_import_planning():
    samples, errors = parse_apple_health(APPLE_XML)
    assert errors == []
    plan = plan_import(samples, existing=set(), max_rows=100)
    assert len(plan.staged) == 5
    assert plan.rejected == []
    assert plan.duplicates == plan.truncated == 0
    by = _by_metric(plan.staged)
    assert by[MetricType.steps][0].unit == "count"
    assert by[MetricType.resting_heart_rate][0].unit == "count/min"
    assert (by[MetricType.blood_pressure][0].value, by[MetricType.blood_pressure][0].value2) == (
        122.0,
        79.0,
    )


def test_apple_body_fat_fraction_normalised_to_percent():
    """Apple stores body fat as a 0..1 ratio; normalise to percent so it doesn't sit 100× below
    every other source (Withings/Garmin/HC store true percent)."""
    xml = (
        b'<?xml version="1.0"?><HealthData>'
        b'<Record type="HKQuantityTypeIdentifierBodyFatPercentage" unit="%" '
        b'startDate="2024-03-01 08:00:00 +0000" value="0.304"/>'
        b"</HealthData>"
    )
    samples, errors = parse_apple_health(xml)
    bf = next(s for s in samples if s.custom_metric == "body_fat")
    assert bf.value == pytest.approx(30.4)  # not 0.304
    assert bf.unit == "%"


def test_apple_hrv_labelled_sdnn_not_conflated_with_rmssd():
    """Apple HRV is SDNN — a different method from Health Connect's RMSSD; they stay separate
    SERIES (hrv_sdnn vs hrv) so a chart never mixes values that differ by roughly 2×. Both are
    first-class metric types now, but the split is the point and must survive the promotion."""
    xml = (
        b'<?xml version="1.0"?><HealthData>'
        b'<Record type="HKQuantityTypeIdentifierHeartRateVariabilitySDNN" unit="ms" '
        b'startDate="2024-03-01 08:00:00 +0000" value="42"/>'
        b"</HealthData>"
    )
    samples, _ = parse_apple_health(xml)
    assert any(s.metric_type == MetricType.hrv_sdnn for s in samples)
    assert not any(s.metric_type == MetricType.hrv for s in samples)
    assert not any(s.custom_metric in {"hrv", "hrv_sdnn"} for s in samples)


def test_shared_custom_metrics_agree_on_units_across_apple_and_garmin():
    """A shared custom series must use the same unit across emitters,
    so a chart never mixes scales."""
    apple, _ = parse_apple_health(
        b'<?xml version="1.0"?><HealthData>'
        b'<Record type="HKQuantityTypeIdentifierBodyFatPercentage" unit="%" '
        b'startDate="2024-03-01 08:00:00 +0000" value="0.25"/></HealthData>'
    )
    garmin, _ = parse_garmin(GARMIN_WEIGHT_CSV)
    apple_bf = next(s for s in apple if s.custom_metric == "body_fat")
    garmin_bf = next(s for s in garmin if s.custom_metric == "body_fat")
    # Both emit body_fat in percent (0..100) — no 100× discontinuity.
    assert apple_bf.unit == garmin_bf.unit == "%"
    assert 0 < apple_bf.value <= 100 and 0 < garmin_bf.value <= 100


def test_resting_heart_rate_is_no_longer_conflated_with_heart_rate():
    """Regression: a CSV column named "resting heart rate" used to resolve to `heart_rate`,
    dropping resting readings into the general HR series where they flattened both. Now that
    resting HR is its own metric type, the alias must resolve to it."""
    assert resolve_metric("resting heart rate") == MetricType.resting_heart_rate
    assert resolve_metric("Resting HR") == MetricType.resting_heart_rate
    assert resolve_metric("rhr") == MetricType.resting_heart_rate
    # The plain HR aliases are untouched.
    assert resolve_metric("heart rate") == MetricType.heart_rate
    assert resolve_metric("pulse") == MetricType.heart_rate


def test_hrv_aliases_keep_rmssd_and_sdnn_apart():
    """A bare "hrv" column is RMSSD by convention; SDNN must be named explicitly, or values
    roughly 2× apart would average into one meaningless series."""
    for name in ("hrv", "HRV", "heart rate variability", "rmssd"):
        assert resolve_metric(name) == MetricType.hrv
    for name in ("sdnn", "HRV SDNN"):
        assert resolve_metric(name) == MetricType.hrv_sdnn


def test_promoted_metric_aliases_resolve():
    assert resolve_metric("vo2max") == MetricType.vo2max
    assert resolve_metric("VO2 Max") == MetricType.vo2max
    assert resolve_metric("active calories") == MetricType.active_calories
    assert resolve_metric("calories burned") == MetricType.calories_burned


def test_apple_health_accepts_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("apple_health_export/export.xml", APPLE_XML)
    samples, errors = parse_apple_health(buf.getvalue())
    assert errors == []
    assert any(s.metric_type == MetricType.weight for s in samples)


@pytest.mark.security_foundation
def test_apple_health_bad_input_reports_error():
    from parser_runner.contract import ParserFailure

    with pytest.raises(ParserFailure, match="invalid_request"):
        parse_apple_health(b"not XML")


GFIT_CSV = (
    b"Date,Calories (kcal),Distance (m),Average heart rate (bpm),"
    b"Max heart rate (bpm),Step count,Average weight (kg)\n"
    b"2024-03-01,2100.5,8300,61,140,9034,81.2\n"
    b"2024-03-02,1980,0,,150,7001,\n"
)


def test_google_fit_daily_csv():
    samples, errors = parse_google_fit(GFIT_CSV)
    assert errors == []
    by = _by_metric(samples)
    # day 1 has all metrics; distance converted m -> km
    dist = next(s for s in samples if s.custom_metric == "distance")
    assert dist.value == 8300 * 0.001
    assert dist.unit == "km"
    assert by[MetricType.steps][0].value == 9034
    assert by[MetricType.heart_rate][0].value == 61  # "average", not "max"
    # day 2 had blank weight + blank HR -> those metrics skipped, others kept
    assert len(by[MetricType.steps]) == 2
    assert len(by[MetricType.weight]) == 1


LIBRE_CSV = (
    b"Glucose Data,Generated on 01-15-2024,Patient X\n"
    b"Device,Serial Number,Device Timestamp,Record Type,Historic Glucose mmol/L,Scan Glucose mmol/L\n"
    b"FreeStyle Libre 2,1A2B,01-14-2024 08:00,0,5.6,\n"
    b"FreeStyle Libre 2,1A2B,01-14-2024 08:15,1,,6.1\n"
    b"FreeStyle Libre 2,1A2B,01-14-2024 08:30,0,bad,\n"  # non-numeric -> error row
)


def test_libreview_csv():
    samples, errors = parse_libreview(LIBRE_CSV)
    # two good readings (historic 5.6, then scan 6.1 when historic is blank)
    vals = sorted(s.value for s in samples)
    assert vals == [5.6, 6.1]
    assert all(s.metric_type == MetricType.blood_glucose for s in samples)
    assert all(s.unit == "mmol/L" for s in samples)
    # the bad row is reported, not crashed
    assert any(e.startswith("Row ") for e in errors)


def test_libreview_rejects_non_libre_csv():
    samples, errors = parse_libreview(b"metric,value,date\nweight,80,2024-01-01\n")
    assert samples == [] and errors


# --- Dexcom (Clarity export) ---------------------------------------------------

DEXCOM_CSV = (
    b"Index,Timestamp (YYYY-MM-DDThh:mm:ss),Event Type,Event Subtype,Patient Info,"
    b"Device Info,Source Device ID,Glucose Value (mg/dL),Insulin Value (u),Carb Value (grams)\n"
    b"1,,FirstName,,Jane,,,,,\n"  # metadata row — no glucose
    b"2,2024-01-14T08:00:00,EGV,,,,,101,,\n"
    b"3,2024-01-14T08:05:00,EGV,,,,,High,,\n"  # out-of-range sentinel — skipped quietly
    b"4,2024-01-14T08:10:00,Insulin,,,,,,5,\n"  # insulin event — no glucose
    b"5,2024-01-14T08:15:00,EGV,,,,,98,,\n"
)


def test_dexcom_clarity_csv():
    samples, errors = parse_dexcom(DEXCOM_CSV)
    assert errors == []
    assert [s.value for s in samples] == [101.0, 98.0]
    assert all(s.metric_type == MetricType.blood_glucose for s in samples)
    assert all(s.unit == "mg/dL" for s in samples)
    assert samples[0].measured_at.year == 2024


def test_dexcom_reads_mmol_unit_from_header():
    csv_bytes = (
        b"Index,Timestamp (YYYY-MM-DDThh:mm:ss),Event Type,Glucose Value (mmol/L)\n"
        b"1,2024-01-14T08:00:00,EGV,5.6\n"
    )
    samples, errors = parse_dexcom(csv_bytes)
    assert errors == []
    assert samples[0].value == 5.6
    assert samples[0].unit == "mmol/L"


def test_dexcom_rejects_non_dexcom_csv():
    samples, errors = parse_dexcom(b"metric,value,date\nweight,80,2024-01-01\n")
    assert samples == [] and errors


# --- Fitbit (Google Takeout) ---------------------------------------------------


def _fitbit_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, blob in files.items():
            z.writestr(name, blob)
    return buf.getvalue()


def test_fitbit_takeout_zip():
    weight = b'[{"weight":179.4,"date":"03/01/24","time":"23:59:59","bmi":25.7}]'
    rhr = b'[{"dateTime":"03/01/24","value":{"date":"03/01/24","value":58.0,"error":6.0}}]'
    steps = (
        b'[{"dateTime":"03/01/24 00:00:00","value":"540"},'
        b'{"dateTime":"03/01/24 00:01:00","value":"460"}]'
    )
    data = _fitbit_zip(
        {
            "Takeout/Fitbit/Global Export Data/weight-2024-03-01.json": weight,
            "Takeout/Fitbit/Global Export Data/resting_heart_rate-2024-03-01.json": rhr,
            "Takeout/Fitbit/Global Export Data/steps-2024-03-01.json": steps,
        }
    )
    samples, errors = parse_fitbit(data)
    assert errors == []
    by = _by_metric(samples)
    assert by[MetricType.weight][0].value == 179.4
    assert by[MetricType.bmi][0].value == 25.7
    rhr_s = by[MetricType.resting_heart_rate][0]
    assert rhr_s.value == 58.0 and rhr_s.unit == "bpm" and rhr_s.custom_metric is None
    # intraday steps summed to one daily total
    steps_s = by[MetricType.steps]
    assert len(steps_s) == 1 and steps_s[0].value == 1000.0


def test_fitbit_bare_weight_json():
    samples, errors = parse_fitbit(b'[{"weight":80.0,"date":"03/02/24","time":"08:00:00"}]')
    assert errors == []
    assert samples[0].metric_type == MetricType.weight
    assert samples[0].value == 80.0


def test_fitbit_unrecognised_returns_error():
    samples, errors = parse_fitbit(b'[{"unrelated":1}]')
    assert samples == [] and errors


# --- Garmin (Connect "Export to CSV") ------------------------------------------

GARMIN_WEIGHT_CSV = (
    b"Time,Weight,Change,BMI,Body Fat\n"
    b'"Mar 1, 2024","81.0 kg","--","25.7","18.2 %"\n'
    b'"Mar 2, 2024","80.5 kg","-0.5 kg","25.5","--"\n'
)


def test_garmin_weight_csv():
    samples, errors = parse_garmin(GARMIN_WEIGHT_CSV)
    assert errors == []
    by = _by_metric(samples)
    weights = sorted(s.value for s in by[MetricType.weight])
    assert weights == [80.5, 81.0]
    assert by[MetricType.weight][0].unit == "kg"
    # BMI both days; body fat only day 1 (day 2 was "--")
    assert len(by[MetricType.bmi]) == 2
    bf = [s for s in samples if s.custom_metric == "body_fat"]
    assert len(bf) == 1 and bf[0].value == 18.2 and bf[0].unit == "%"


def test_garmin_steps_csv_strips_thousands_separator():
    csv_bytes = b'Date,Steps,Goal\n2024-03-01,"9,034",10000\n'
    samples, errors = parse_garmin(csv_bytes)
    assert errors == []
    steps = next(s for s in samples if s.metric_type == MetricType.steps)
    assert steps.value == 9034.0


def test_garmin_rejects_csv_without_known_columns():
    samples, errors = parse_garmin(b"Time,Mood,Energy\n2024-03-01,good,high\n")
    assert samples == [] and errors


def test_importers_registered():
    assert {
        "csv",
        "apple_health",
        "google_fit",
        "libreview",
        "dexcom",
        "fitbit",
        "garmin",
    } <= set(IMPORTERS)
    # the generic CSV path still works
    csv_bytes = b"metric,value,date\nweight,80,2024-01-01\n"
    samples, errors = parse_csv(csv_bytes)
    assert errors == []
    assert samples[0].metric_type == MetricType.weight


def test_csv_water_column_lands_in_hydration_series():
    """A CSV column named "water" must join the canonical other:"hydration" series
    (the one the Nutrition Water card and the health-platform syncs use), not fork
    a parallel other:"water" series the UI never shows."""
    csv_bytes = (
        b"metric,value,unit,date\n"
        b"water,250,ml,2024-01-01\n"
        b"Water_Intake,500,ml,2024-01-02\n"
        b"hydration,330,ml,2024-01-03\n"
    )
    samples, errors = parse_csv(csv_bytes)
    assert errors == []
    assert all(s.metric_type == MetricType.other for s in samples)
    assert [s.custom_metric for s in samples] == ["hydration", "hydration", "hydration"]


# --- The failed-row counter (helper H2) ----------------------------------------
#
# `skipped` on MeasurementImportResult is documented "rows that couldn't be parsed" but
# was assigned len(errors) — and `errors` also carries whole-file notices and the
# duplicates/rejected summary lines, so it reported 1-2 regardless of file size. These
# tests pin the ONE predicate that separates a row failure from a file-level message.

# Every whole-file / summary message this module (or the import endpoint) can emit.
# None of them describes a single unreadable row, so each counts ZERO.
WHOLE_FILE_MESSAGES = [
    "the file is empty or has no header row",
    "CSV needs at least a metric column, a value column, and a date/time column",
    "could not read Apple Health export: bad zip",
    "malformed Apple Health XML: mismatched tag",
    "no recognised Apple Health records found",
    "could not read Google Fit export: no CSV inside",
    "Google Fit CSV needs a 'Date' column",
    "no recognised Google Fit columns found",
    "not a LibreView export (no 'Device Timestamp' column found)",
    "LibreView CSV is missing the timestamp or glucose columns",
    "no glucose readings found in the LibreView export",
    "not a Dexcom Clarity export (no Timestamp / Glucose Value columns found)",
    "no glucose readings found in the Dexcom export",
    "could not read Fitbit export: bad zip",
    "no recognised Fitbit weight/heart-rate/steps records found",
    "could not read Garmin export: bad zip",
    "Garmin CSV needs a 'Time'/'Date' column",
    "no recognised Garmin metric columns found",
    "no recognised Garmin readings found",
    f"stopped after {MAX_PARSE_ROWS} readings (very large export)",
    "only the first 10000 readings were imported",
    "skipped 12 reading(s) already imported",
    "refused 3 implausible reading(s)",
]


def test_count_failed_rows_is_zero_for_every_whole_file_message():
    """A whole-file or summary notice describes the FILE, not a row — it must never
    inflate the unreadable-row count the user is shown."""
    for msg in WHOLE_FILE_MESSAGES:
        assert count_failed_rows([msg]) == 0, msg
    assert count_failed_rows(WHOLE_FILE_MESSAGES) == 0


def test_count_failed_rows_counts_one_per_row_prefixed_message():
    errors = [
        "row 2: unrecognised date/time 'yesterday'",
        "row 7: could not convert string to float: 'notanumber'",
        "row 1041: malformed blood pressure '120//80'",
    ]
    assert count_failed_rows(errors) == 3
    # Order-independent, and a mixed list counts only the row messages.
    assert count_failed_rows(["skipped 4 reading(s) already imported", *errors]) == 3
    assert count_failed_rows([*errors, "refused 2 implausible reading(s)"]) == 3
    assert count_failed_rows([]) == 0


def test_count_failed_rows_matches_what_the_parsers_actually_emit():
    """The predicate is matched against REAL parser output, not a hand-written string —
    it lives in this module precisely so it can't drift from the messages it parses."""
    csv_bytes = (
        b"metric,value,date\n"
        b"weight,80,2024-03-01\n"
        b"weight,notanumber,2024-03-02\n"
        b"weight,81,alsonotadate\n"
        b"blood pressure,120//80,2024-03-04\n"
    )
    samples, errors = parse_csv(csv_bytes)
    assert len(samples) == 1
    assert count_failed_rows(errors) == 3 == len(errors)


def _apple(*records: tuple[str, str, str]) -> bytes:
    rows = "".join(
        f'<Record type="HKQuantityTypeIdentifier{kind}" value="{value}" startDate="{date}"/>'
        for kind, value, date in records
    )
    return f"<HealthData>{rows}</HealthData>".encode()


GOOD_DATE = "2024-01-02 08:30:00 +0000"


def test_apple_health_counts_unreadable_supported_records():
    issues: list[ParsedImportIssue] = []
    samples, errors = parse_apple_health(
        _apple(
            ("BodyMass", "80", GOOD_DATE),
            ("BodyMass", "abc", GOOD_DATE),
            ("DietaryCaffeine", "abc", "bad"),  # unsupported type: never counted
            ("HeartRate", "nan", GOOD_DATE),
            ("BloodPressureSystolic", "120", "yesterday"),
            ("BodyMass", "", GOOD_DATE),
        ),
        issues=issues,
    )
    assert [s.value for s in samples] == [80]
    assert count_failed_rows(errors) == 4 == len(errors)
    # N is the record's position among all the file's <Record> elements.
    assert [(i.row, i.column, i.code, i.value) for i in issues] == [
        (2, "Value", "not_number", "abc"),
        (4, "Value", "not_number", "nan"),
        (5, "Date/time", "invalid_date", None),
        (6, "Value", "missing_value", None),
    ]


def test_apple_health_unsupported_records_are_not_unreadable():
    samples, errors = parse_apple_health(_apple(("DietaryCaffeine", "abc", "bad")))
    assert samples == [] and count_failed_rows(errors) == 0


def test_apple_health_counts_a_record_repeated_in_a_correlation_once():
    """Apple's own DTD says a Correlation's child records also appear at the top level."""
    bad = (
        '<Record type="HKQuantityTypeIdentifierBloodPressureSystolic" value="abc"'
        f' startDate="{GOOD_DATE}"/>'
    )
    data = f"<HealthData>{bad}<Correlation>{bad}</Correlation></HealthData>".encode()
    _, errors = parse_apple_health(data)
    assert count_failed_rows(errors) == 1


def test_fitbit_counts_unreadable_records_in_supported_files():
    issues: list[ParsedImportIssue] = []
    samples, errors = parse_fitbit(
        _fitbit_zip(
            {
                "weight-1.json": b'[{"weight":80,"date":"03/01/24"},'
                b'{"weight":"heavy","date":"03/02/24"},'
                b'{"weight":81,"bmi":[25],"date":"03/03/24"}]',
                "steps-1.json": b'[{"dateTime":"bad","value":"10"},'
                b'{"dateTime":"03/01/24 08:00:00","value":"10"}]',
                "resting_heart_rate-1.json": b'[{"dateTime":"03/01/24 00:00:00",'
                b'"value":{"value":"x"}},{"dateTime":"03/02/24 00:00:00","value":null}]',
                "sleep-1.json": b'[{"dateTime":"bad","value":"bad"}]',  # ignored file
            }
        ),
        issues=issues,
    )
    assert sorted(s.value for s in samples) == [10, 80, 81]
    assert count_failed_rows(errors) == 4 == len(errors)
    # N restarts in each file of the archive.
    assert [(i.row, i.column, i.code, i.value) for i in issues] == [
        (2, "Value", "not_number", "heavy"),
        (3, "Value", "not_number", None),
        (1, "Date/time", "invalid_date", None),
        (1, "Value", "not_number", "x"),
    ]


@pytest.mark.parametrize(
    ("parse", "head", "record", "tail"),
    [
        (
            parse_apple_health,
            b"<HealthData>",
            b'<Record type="HKQuantityTypeIdentifierBodyMass" value="abc"/>',
            b"</HealthData>",
        ),
        (parse_fitbit, b"[", b'{"weight":"abc","date":"03/01/24"},', b'{"weight":null}]'),
    ],
    ids=["apple", "fitbit"],
)
def test_many_unreadable_records_stay_within_the_message_cap(
    monkeypatch, parse, head, record, tail
):
    monkeypatch.setattr(parser_limits, "MAX_PARSE_ROWS", 30)
    issues: list[ParsedImportIssue] = []
    samples, errors = parse(head + record * 100 + tail, issues=issues)
    assert samples == []
    assert count_failed_rows(errors) == 30
    assert errors[:2] == [parser_limits.STOP_WARNING, parser_limits.TAIL_WARNING]
    assert len(issues) == 25


def test_parse_ceiling_is_public_and_has_no_private_alias():
    """MAX_PARSE_ROWS is read by the API layer (it travels to clients as a limit), so it
    is public and there is exactly ONE name for it."""
    assert MAX_PARSE_ROWS == 20_000
    assert not hasattr(health_import, "_MAX_PARSE"), "the private alias must not survive"


def _zip(*members: tuple[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in members:
            z.writestr(name, body)
    return buf.getvalue()


# --- server-side format detection (there is NO client twin of this: see the design's
# The format list has drifted 4-vs-7 twice and a heuristic replicated in three
# languages is that same mechanism). ------------------------------------------------


def test_detect_apple_health_zip_is_certain():
    data = _zip(("apple_health_export/export.xml", APPLE_XML))
    guess = detect_format(data, "export.zip")
    assert (guess.format, guess.detection) == ("apple_health", "certain")


def test_detect_bare_apple_xml_is_certain():
    guess = detect_format(APPLE_XML, "export.xml")
    assert (guess.format, guess.detection) == ("apple_health", "certain")


def test_detect_google_fit_takeout_zip_is_certain():
    data = _zip(("Takeout/Fit/Daily activity metrics.csv", b"Date,Step count\n2024-03-01,9034\n"))
    guess = detect_format(data, "takeout.zip")
    assert (guess.format, guess.detection) == ("google_fit", "certain")


def test_detect_fitbit_takeout_zip_is_certain():
    data = _zip(("Takeout/Fitbit/weight-2024-03.json", b'[{"weight": 81.0, "date": "03/01/24"}]'))
    guess = detect_format(data, "takeout.zip")
    assert (guess.format, guess.detection) == ("fitbit", "certain")


def test_detect_bare_fitbit_json_is_certain():
    data = b'[{"logId": 1, "weight": 81.0, "bmi": 24.1, "date": "03/01/24", "time": "07:00:00"}]'
    guess = detect_format(data, "weight.json")
    assert (guess.format, guess.detection) == ("fitbit", "certain")


def test_detect_bare_fitbit_datetime_value_json_is_ask_not_certain():
    """A bare (non-zip) JSON array shaped like {"dateTime": ..., "value": ...} is the
    shape shared by BOTH Fitbit resting-heart-rate and steps exports — parse_fitbit only
    tells them apart by the zip member name (`resting_heart_rate...` vs `steps...`), and a
    bare file carries no member name. Promising `certain` here would be a lie: IMPORTERS
    ["fitbit"] on these exact bytes finds nothing ("no recognised Fitbit weight/heart-rate/
    steps records found"), since is_rhr/is_steps key off the (empty) zip-member basename.
    Detection must ask rather than promise a parse it can't deliver."""
    data = b'[{"dateTime": "2024-03-01", "value": "9034"}]'
    guess = detect_format(data, "x.json")
    assert (guess.format, guess.detection) == ("fitbit", "ask")


def test_detect_libreview_csv_is_ask():
    """LibreView puts a preamble line ABOVE its header, so the sniffer scans the first
    lines rather than only line 1 — exactly what parse_libreview does."""
    data = (
        b"Glucose Data,Generated on,01-02-2024\nDevice,Serial Number,Device Timestamp,Record Type\n"
    )
    guess = detect_format(data, "glucose.csv")
    assert (guess.format, guess.detection) == ("libreview", "ask")


def test_detect_dexcom_clarity_csv_is_ask():
    data = b"Index,Timestamp (YYYY-MM-DDThh:mm:ss),Event Type,Glucose Value (mg/dL)\n"
    guess = detect_format(data, "clarity.csv")
    assert (guess.format, guess.detection) == ("dexcom", "ask")


def test_detect_google_fit_bare_csv_is_ask():
    data = b"Date,Step count,Average heart rate (bpm)\n2024-03-01,9034,61\n"
    guess = detect_format(data, "daily.csv")
    assert (guess.format, guess.detection) == ("google_fit", "ask")


def test_detect_garmin_csv_is_ask():
    data = b'Time,Weight,BMI,Body Fat\n"Mar 1, 2024",81.0 kg,24.1,18.2 %\n'
    guess = detect_format(data, "weight.csv")
    assert (guess.format, guess.detection) == ("garmin", "ask")


def test_detect_generic_csv_is_never_certain():
    """A bare readings CSV is the fallback, and it is ALWAYS 'unknown' — the user gets
    the picker rather than a silent guess that writes to the wrong series."""
    data = b"metric,value,unit,date\nweight,80.5,kg,2024-03-01\n"
    guess = detect_format(data, "readings.csv")
    assert (guess.format, guess.detection) == ("csv", "unknown")


def test_detect_unreadable_bytes_fall_back_to_csv_unknown():
    guess = detect_format(b"\x00\x01\x02not a health export at all", "mystery.bin")
    assert (guess.format, guess.detection) == ("csv", "unknown")


def test_format_labels_cover_every_importer():
    """FORMAT_LABELS names the source a file import auto-creates. A parser without a
    label would produce a HealthDataSource labelled with its raw key."""
    assert set(FORMAT_LABELS) == set(IMPORTERS)
    assert all(label and label.strip() for label in FORMAT_LABELS.values())


# --- zip-bomb guard (pre-launch fix) ----------------------------------------------------------


def _bomb_zip(name: str, size: int, *, head: bytes = b"") -> bytes:
    """A zip whose single member inflates to ``size`` bytes of zeros (after ``head``) —
    a few hundred KB compressed. Written in chunks so the test never holds ``size`` bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        with z.open(name, "w", force_zip64=True) as fh:
            fh.write(head)
            chunk = b"0" * (1024 * 1024)
            left = size - len(head)
            while left > 0:
                fh.write(chunk[: min(left, len(chunk))])
                left -= len(chunk)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("parser", "member"),
    [
        (parse_google_fit, "Takeout/Fit/Daily activity metrics/Daily activity metrics.csv"),
        (health_import.parse_garmin, "Weight.csv"),
        (parse_fitbit, "Takeout/Fitbit/Global Export Data/weight-2024-01-01.json"),
    ],
)
def test_in_memory_zip_members_are_capped(parser, member, monkeypatch):
    """A member that inflates past MAX_UNZIPPED_BYTES is refused with the parser's
    ordinary user-facing error — never read into memory. (The cap is shrunk here to keep
    the test fast; the default-size bomb runs end to end in test_integrations_api.py.)"""
    monkeypatch.setattr(health_import, "MAX_UNZIPPED_BYTES", 1024 * 1024)
    data = _bomb_zip(member, 2 * 1024 * 1024)
    from parser_runner.contract import ParserFailure

    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        parser(data)


def test_apple_export_xml_is_capped_while_streaming(monkeypatch):
    monkeypatch.setattr(health_import, "MAX_UNZIPPED_BYTES", 1024 * 1024)
    data = _bomb_zip("apple_health_export/export.xml", 2 * 1024 * 1024, head=b"<HealthData>")
    from parser_runner.contract import ParserFailure

    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        parse_apple_health(data)


def test_apple_export_under_the_cap_still_parses(monkeypatch):
    monkeypatch.setattr(health_import, "MAX_UNZIPPED_BYTES", 1024 * 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("apple_health_export/export.xml", APPLE_XML)
    samples, errors = parse_apple_health(buf.getvalue())
    assert samples and errors == []


@pytest.mark.security_foundation
def test_the_stream_cap_holds_even_when_the_header_lies():
    from app.services.zip_decode import (
        HealthDecodeBudget,
        admit_health_zip,
        iter_admitted_member_chunks,
    )
    from parser_runner.contract import ParserFailure
    from tests.zip_fixtures import forge_declared_sizes, zip_bytes

    data = forge_declared_sizes(
        zip_bytes({"export.xml": b"x" * 101}, compression=zipfile.ZIP_DEFLATED), size=100
    )
    budget = HealthDecodeBudget(1, 100, 100)
    admitted = admit_health_zip(bytes(data), budget=budget)
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        list(iter_admitted_member_chunks(admitted, "export.xml", budget=budget))


def test_a_member_whose_header_understates_its_size_is_a_clean_error():
    """Shrink the declared size in both headers: the read must end in the user-facing
    "could not read" error, not an exception or an unbounded read."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Weight.csv", b"0" * (2 * 1024 * 1024))
    data = bytearray(buf.getvalue())
    fake = (1024).to_bytes(4, "little")
    local = data.index(b"PK\x03\x04")
    data[local + 22 : local + 26] = fake  # local header: uncompressed size
    central = data.index(b"PK\x01\x02")
    data[central + 24 : central + 28] = fake  # central directory: uncompressed size
    assert zipfile.ZipFile(io.BytesIO(bytes(data))).getinfo("Weight.csv").file_size == 1024
    from parser_runner.contract import ParserFailure

    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        health_import.parse_garmin(bytes(data))


def test_fitbit_cap_is_one_budget_across_members(monkeypatch):
    """Many members each under the cap must not add up past it."""
    monkeypatch.setattr(health_import, "MAX_UNZIPPED_BYTES", 1024 * 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i in range(4):
            z.writestr(f"weight-{i}.json", b"[" + b" " * (400 * 1024) + b"]")
    from parser_runner.contract import ParserFailure

    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        parse_fitbit(buf.getvalue())


def test_apple_parse_releases_finished_elements_and_reads_nested_records(monkeypatch):
    """Every finished top-level element is detached from the root as the stream advances —
    clearing a Record alone left its shell (and every Workout/ActivitySummary whole) on the
    tree, so memory grew with the file. Records nested in a Correlation still parse."""
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_GB">
 <Record type="HKQuantityTypeIdentifierBodyMass" unit="kg" startDate="2024-03-01 08:00:00 +0000" value="81.2">
  <MetadataEntry key="k" value="v"/>
 </Record>
 <Workout workoutActivityType="HKWorkoutActivityTypeRunning" duration="30"><WorkoutEvent type="x"/></Workout>
 <ActivitySummary dateComponents="2024-03-01" activeEnergyBurned="400"/>
 <Correlation type="HKCorrelationTypeIdentifierBloodPressure" startDate="2024-03-02 07:02:00 +0000">
  <Record type="HKQuantityTypeIdentifierBloodPressureSystolic" unit="mmHg" startDate="2024-03-02 07:02:00 +0000" value="122"/>
  <Record type="HKQuantityTypeIdentifierBloodPressureDiastolic" unit="mmHg" startDate="2024-03-02 07:02:00 +0000" value="79"/>
 </Correlation>
</HealthData>
"""
    targets = []
    real = health_import._AppleTarget

    class ObservedTarget(real):
        def __init__(self, budget, issues):
            super().__init__(budget, issues)
            targets.append(self)

    monkeypatch.setattr(health_import, "_AppleTarget", ObservedTarget)
    samples, errors = parse_apple_health(xml)
    assert errors == []
    by = _by_metric(samples)
    assert by[MetricType.weight][0].value == 81.2
    assert (by[MetricType.blood_pressure][0].value, by[MetricType.blood_pressure][0].value2) == (
        122.0,
        79.0,
    )
    assert targets and targets[0].stack == []


# Every provider shares lexical admission and one sample budget.
@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "format,header,row",
    [
        ("csv", "metric,value,date", "weight,80,2026-10-16"),
        ("google_fit", "Date,Step count,Average weight", "2026-10-16,100,80"),
        ("garmin", "Date,Weight,BMI", "2026-10-16,80,25"),
        ("libreview", "Device Timestamp,Historic Glucose mg/dL", "2026-10-16,100"),
        ("dexcom", "Timestamp,Glucose Value mg/dL", "2026-10-16,100"),
    ],
)
def test_health_branch_budget(format, header, row):
    samples, errors = IMPORTERS[format]((header + "\n" + (row + "\n") * 20_001).encode())
    assert len(samples) == 20_000
    assert "Additional input was not counted; split the file to import the rest." in errors


@pytest.mark.security_foundation
@pytest.mark.parametrize("format", ["csv", "google_fit", "garmin", "libreview", "dexcom"])
@pytest.mark.parametrize("case", ["columns", "cell", "row"])
def test_health_budget_csv_lexical_refusal(format, case):
    from parser_runner.contract import ParserFailure

    if case == "columns":
        data = b",".join([b"x"] * 257) + b"\n"
    elif case == "cell":
        data = b'"' + "é".encode() * 32769 + b'"\n'
    else:
        data = b",".join([b"x" * 65536] * 17) + b"\n"
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        IMPORTERS[format](data)


@pytest.mark.security_foundation
def test_health_branch_bp_budget_and_exact_pairs():
    def xml(n):
        return (
            "<HealthData>"
            + "".join(
                f'<Record type="HKQuantityTypeIdentifierBloodPressure{kind}" startDate="{(datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC) + datetime.timedelta(minutes=i)).isoformat()}" value="{v}"/>'
                for i in range(n)
                for kind, v in (("Systolic", 120), ("Diastolic", 80))
            )
            + "</HealthData>"
        ).encode()

    exact, errors = parse_apple_health(xml(20_000))
    assert len(exact) == 20_000 and not errors
    capped, errors = parse_apple_health(xml(20_001))
    assert len(capped) == 20_000 and any("Additional input" in e for e in errors)


@pytest.mark.security_foundation
def test_health_branch_fitbit_budget():
    data = b"[" + b",".join([b'{"weight":80,"bmi":25,"date":"03/01/24"}'] * 10001) + b"]"
    samples, errors = parse_fitbit(data)
    assert len(samples) == 20_000 and any("Additional input" in e for e in errors)


@pytest.mark.security_foundation
@pytest.mark.parametrize("case", ["depth", "string", "nonfinite"])
def test_health_budget_json_before_expansion(case):
    from parser_runner.contract import ParserFailure

    data = {
        "depth": b"[" * 65 + b"0" + b"]" * 65,
        "string": b'[{"ignored":"' + b"x" * 65537 + b'"}]',
        "nonfinite": b'[{"weight":1e999,"date":"03/01/24"}]',
    }[case]
    with pytest.raises(ParserFailure):
        parse_fitbit(data)


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "format,data",
    [
        (
            "csv",
            b'\xef\xbb\xbfmetric,value,date,notes\r\nweight,80,2026-10-16,"a\r\nb""c\xc3\xa9"\r\n',
        ),
        ("apple_health", APPLE_XML),
        ("google_fit", b"Date,Step count\n2026-10-16,123\n"),
        ("libreview", LIBRE_CSV),
        ("dexcom", DEXCOM_CSV),
        ("garmin", GARMIN_WEIGHT_CSV),
        ("fitbit", b'[{"weight":80,"date":"03/01/24","ignored":"a\\u00e9"}]'),
    ],
)
def test_health_chunk_boundaries_preserve_goldens(format, data):
    from app.services.parser_limits import HealthBudget

    core = getattr(health_import, "parse_" + format + "_chunks")
    expected = IMPORTERS[format](data)
    for split in range(len(data) + 1):
        opts = {"member": "bare"} if format == "fitbit" else {}
        assert core((data[:split], data[split:]), budget=HealthBudget(), **opts) == expected
    assert (
        core((data[i : i + 1] for i in range(len(data))), budget=HealthBudget(), **opts) == expected
    )


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "kind,metric",
    [("steps", MetricType.steps), ("resting_heart_rate", MetricType.resting_heart_rate)],
)
def test_health_chunk_fitbit_member_identity(kind, metric):
    from app.services.parser_limits import HealthBudget

    body = b'[{"dateTime":"03/01/24","value":"58"}]'
    samples, errors = parse_fitbit(_zip((kind + "-2024.json", body)))
    chunked, chunk_errors = health_import.parse_fitbit_chunks(
        (body,), budget=HealthBudget(), member=kind
    )
    assert errors == chunk_errors == []
    assert samples == chunked and samples[0].metric_type == metric


@pytest.mark.security_foundation
@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-be"])
def test_health_chunk_xml_encoding_and_tokens(encoding):
    from app.services.parser_limits import HealthBudget

    xml = '<?xml version="1.0"?><HealthData><!-- split --><Ignored><![CDATA[é<&]]></Ignored><Record type="HKQuantityTypeIdentifierBodyMass" startDate="2026-10-16T12:00:00Z" value="80" unit="kg"/></HealthData>'
    data = xml.encode(encoding)
    expected = parse_apple_health(data)
    assert len(expected[0]) == 1 and not expected[1]
    for split in range(len(data) + 1):
        assert (
            health_import.parse_apple_health_chunks(
                (data[:split], data[split:]), budget=HealthBudget()
            )
            == expected
        )
    assert (
        health_import.parse_apple_health_chunks(
            (data[i : i + 1] for i in range(len(data))), budget=HealthBudget()
        )
        == expected
    )


@pytest.mark.security_foundation
@pytest.mark.parametrize("case", ["columns", "cell", "row"])
def test_health_chunk_lexical_exact_boundary_and_one_byte_over(case):
    from app.services.parser_limits import iter_csv_rows
    from parser_runner.contract import ParserFailure

    exact = {
        "columns": b",".join([b"x"] * 256),
        "cell": "é".encode() * 32768,
        "row": b",".join([b"x" * 65535] * 16) + b"x",
    }[case]
    assert list(iter_csv_rows((exact,)))
    over = {"columns": exact + b",x", "cell": exact + b"x", "row": exact + b"x"}[case]
    for cut in (len(over) - 1, len(over)):
        with pytest.raises(ParserFailure, match="input_limit_exceeded"):
            list(iter_csv_rows((over[:cut], over[cut:])))


@pytest.mark.security_foundation
def test_health_chunk_json_string_exact_decoded_budget():
    from app.services.parser_limits import iter_json_records
    from parser_runner.contract import ParserFailure

    body = b'[{"ignored":"' + b"\\u00e9" * 32768 + b'"}]'
    assert len(next(iter_json_records((body,)))["ignored"].encode()) == 65536
    over = body[:-3] + b'x"}]'
    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        list(iter_json_records((over,)))


@pytest.mark.security_foundation
def test_health_chunk_guarded_producer_admits_before_requesting_more():
    from app.services.parser_limits import iter_csv_rows
    from parser_runner.contract import ParserFailure

    def guarded():
        yield b"x" * 65537
        raise AssertionError("next chunk requested before cell admission")

    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        list(iter_csv_rows(guarded()))


@pytest.mark.security_foundation
def test_health_chunk_fitbit_ignores_unselected_json_bodies():
    data = _zip(
        ("weight-2024.json", b'[{"weight":80,"date":"03/01/24"}]'),
        ("profile.json", b'{"ordinary":"profile"}'),
    )
    samples, errors = parse_fitbit(data)
    assert len(samples) == 1 and samples[0].value == 80 and not errors


@pytest.mark.security_foundation
def test_health_chunk_xml_unfinished_entity_is_admitted_before_expat():
    from app.services.parser_limits import HealthBudget
    from parser_runner.contract import ParserFailure

    consumed = 0

    def chunks():
        nonlocal consumed
        yield b"<HealthData>&"
        for _ in range(257):
            consumed += 4096
            yield b"a" * 4096
        raise AssertionError("unfinished XML entity retained beyond its token cap")

    with pytest.raises(ParserFailure, match="input_limit_exceeded"):
        health_import.parse_apple_health_chunks(chunks(), budget=HealthBudget())
    assert consumed <= 1048576 + 4096


@pytest.mark.security_foundation
@pytest.mark.parametrize("first", [b"null", b'"ignored"', b"[]", b"0"])
def test_health_golden_bare_fitbit_uses_first_array_slot(first):
    data = b"[" + first + b',{"weight":80,"date":"03/01/24"}]'
    assert detect_format(data, None).detection == "unknown"
    samples, errors = parse_fitbit(data)
    assert samples == [] and errors


@pytest.mark.security_foundation
def test_health_budget_all_zip_inventory_is_admitted_before_selection(monkeypatch):
    from app.services import zip_decode
    from parser_runner.contract import ParserFailure
    from tests.zip_fixtures import forge_declared_sizes, zip_bytes

    valid = zip_bytes({"export.xml": APPLE_XML, "ignored.bin": b"ignored"})
    invalid = forge_declared_sizes(valid, size=1, codec=12)

    def forbidden(*args, **kwargs):
        raise AssertionError("decoder constructed before inventory admission")

    monkeypatch.setattr(zip_decode, "_decode_chunks", forbidden)
    with pytest.raises(ParserFailure, match="invalid_archive"):
        parse_apple_health(invalid)


@pytest.mark.security_foundation
def test_health_chunk_zip_crc_failure_is_atomic():
    import struct

    from parser_runner.contract import ParserFailure
    from tests.zip_fixtures import zip_bytes

    data = bytearray(zip_bytes({"export.xml": APPLE_XML}, compression=zipfile.ZIP_DEFLATED))
    for signature, offset in ((b"PK\x03\x04", 14), (b"PK\x01\x02", 16)):
        pos = data.index(signature) + offset
        struct.pack_into("<I", data, pos, struct.unpack_from("<I", data, pos)[0] ^ 1)
    with pytest.raises(ParserFailure, match="invalid_archive"):
        parse_apple_health(bytes(data))


@pytest.mark.security_foundation
@pytest.mark.parametrize("size", [1048576, 1048577])
def test_health_chunk_xml_text_exact_byte_ceiling(size):
    from app.services.parser_limits import HealthBudget
    from parser_runner.contract import ParserFailure

    prefix = b"<HealthData><Ignored>" + b"x" * size
    tail = b'</Ignored><Record type="HKQuantityTypeIdentifierBodyMass" startDate="2026-10-16T12:00:00Z" value="80"/></HealthData>'
    if size > 1048576:
        with pytest.raises(ParserFailure, match="input_limit_exceeded"):
            health_import.parse_apple_health_chunks(
                (prefix[:-1], prefix[-1:], tail), budget=HealthBudget()
            )
    else:
        samples, errors = health_import.parse_apple_health_chunks(
            (prefix, tail), budget=HealthBudget()
        )
        assert len(samples) == 1 and not errors


@pytest.mark.security_foundation
def test_health_chunk_replacement_decoding_is_persistent():
    from app.services.parser_limits import HealthBudget

    data = b"metric,value,date,notes\nweight,80,2026-10-16,\xff\xc3(\n"
    expected = parse_csv(data)
    assert expected[0][0].notes == "��("
    for split in range(len(data) + 1):
        assert (
            health_import.parse_csv_chunks((data[:split], data[split:]), budget=HealthBudget())
            == expected
        )


@pytest.mark.security_foundation
def test_health_chunk_selected_zip_admission_precedes_next_decoded_chunk(monkeypatch):
    from app.services import parser_limits, zip_decode
    from tests.health_fixtures import health_input

    _, data = health_input("health_chunk_retention", 2 * 1024**2)
    admitted = 0
    sent = 0
    real_feed = parser_limits._XmlLexicalAdmission.feed
    real_chunks = zip_decode._decode_chunks

    def feed(reader, raw, **kwargs):
        nonlocal admitted
        result = real_feed(reader, raw, **kwargs)
        admitted += len(raw)
        return result

    def guarded(*args, **kwargs):
        nonlocal sent
        for chunk in real_chunks(*args, **kwargs):
            sent += len(chunk)
            yield chunk
            assert admitted >= sent, "expanded member buffered before lexical admission"

    monkeypatch.setattr(parser_limits._XmlLexicalAdmission, "feed", feed)
    monkeypatch.setattr(zip_decode, "_decode_chunks", guarded)
    samples, errors = parse_apple_health(data)
    assert len(samples) == 1 and not errors and admitted == sent


@pytest.mark.security_foundation
def test_health_chunk_json_records_are_processed_before_pulling_more():
    from app.services.parser_limits import HealthBudget

    budget = HealthBudget()

    def chunks():
        yield b'[{"weight":80,"date":"03/01/24"},'
        assert budget.samples == 1, "JSON source buffered before lexical admission"
        yield b'{"weight":81,"date":"03/02/24"}]'

    samples, errors = health_import.parse_fitbit_chunks(chunks(), budget=budget, member="bare")
    assert len(samples) == 2 and not errors


@pytest.mark.parametrize(
    "entered,expected",
    [
        ("90.091,,MG/dL", (90.091, None, "MG/dL")),
        ("16,10,kPa", (16, 10, "kPa")),
        ("5,,", (5, None, None)),
    ],
)
def test_csv_reimport_prefers_the_original_column_family(entered, expected):
    samples, errors = parse_csv(
        (
            "measured_at,metric,value,value2,unit,entered_value,entered_value2,entered_unit,canonical_status,canonical_version\n"
            f"2026-10-16T08:15:00Z,blood_glucose,999,999,cups,{entered},ready,99\n"
        ).encode()
    )
    assert errors == []
    assert len(samples) == 1
    assert (samples[0].value, samples[0].value2, samples[0].unit) == expected


@pytest.mark.parametrize(
    "header,row",
    [
        ("entered_unit", "mg/dL"),
        ("entered_value", "54.0546"),
        ("entered_value2", ""),
        ("entered_value,entered_value2", "54.0546,"),
        ("entered_value,entered_unit", "54.0546,mg/dL"),
        ("entered_value2,entered_unit", ",mg/dL"),
        ("entered_value,entered_value2,entered_unit", ",,mg/dL"),
    ],
)
def test_csv_partial_entered_family_never_falls_back_to_primary(header, row):
    samples, errors = parse_csv(
        (f"date,metric,value,unit,{header}\n2026-10-16,blood_glucose,5,mmol/L,{row}\n").encode()
    )
    assert samples == []
    assert errors
    assert count_failed_rows(errors) == (1 if header.count(",") == 2 else 0)


@pytest.mark.parametrize("tail", ["", ",54.0546", ",54.0546,"])
def test_csv_short_entered_family_is_a_counted_row_error(tail):
    samples, errors = parse_csv(
        (
            "date,metric,value,value2,unit,entered_value,entered_value2,entered_unit,notes\n"
            f"2026-10-16,blood_glucose,3,,mmol/L{tail}\n"
        ).encode()
    )
    assert samples == []
    assert count_failed_rows(errors) == 1


def test_csv_complete_entered_family_can_omit_unrelated_optional_cells():
    samples, errors = parse_csv(
        b"date,metric,value,value2,unit,entered_value,entered_value2,entered_unit,notes\n"
        b"2026-10-16,blood_glucose,3,,mmol/L,54.0546,,\n"
    )
    assert errors == []
    assert (samples[0].value, samples[0].value2, samples[0].unit) == (54.0546, None, None)


def test_csv_short_row_without_metric_is_still_counted():
    samples, errors = parse_csv(
        b"date,metric,value,entered_value,entered_value2,entered_unit\n2026-10-16\n"
    )
    assert samples == []
    assert count_failed_rows(errors) == 1
