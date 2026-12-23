"""Bounded, actionable diagnostics without exception disclosure."""

import dataclasses
import json

import pytest

from app.schemas import ImportIssue
from app.services.health_import import IMPORTERS, count_failed_rows
from app.services.import_issues import (
    append_import_issue,
    format_import_issue,
    make_import_issue,
    safe_import_value,
    safe_import_warning,
)
from app.services.measurement_import import _decode_messages, _encode_messages, _encode_samples
from tests.import_issue_fixtures import EXPECTED_SAMPLE_BYTES, FORMAT_FIXTURES

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("fmt", FORMAT_FIXTURES)
def test_seven_formats_keep_sample_bytes_with_diagnostics(fmt):
    issues = []
    samples, errors = IMPORTERS[fmt](FORMAT_FIXTURES[fmt], issues=issues)
    assert errors == issues == []
    assert _encode_samples(samples) == EXPECTED_SAMPLE_BYTES[fmt]
    assert count_failed_rows(errors) == 0


@pytest.mark.parametrize(
    "code,value,message",
    [
        ("not_number", "abc", "Row 8: 'abc' isn't a number."),
        ("not_number", "/srv/patient", "Row 8: enter a number."),
        ("missing_value", None, "Row 8: a required value is missing."),
        ("invalid_bp", "128/nope", "Row 8: enter blood pressure as two numbers, such as 128/82."),
        ("invalid_date", "not-a-date", "Row 8: the date could not be read."),
        ("unsupported_row", None, "Row 8: this row could not be read."),
    ],
)
def test_row_8_copy(code, value, message):
    issue = make_import_issue(row=8, column="Value", code=code, value=value)
    assert format_import_issue(issue) == message


def test_controls_headers_and_quotes_are_bounded():
    issue = make_import_issue(
        row=8, column="PATIENT_HEADER", code="not_number", value="ab\x00\n\u202ec"
    )
    assert issue.column is None
    assert issue.value == "abc"
    assert safe_import_value("x" * 100_000) == "x" * 80
    for value in ("/srv/PHI/file.csv", "<Record PHI='yes'/>", "two cells, PHI", "x" * 80 + "/"):
        assert safe_import_value(value) is None
    wire = ImportIssue(**dataclasses.asdict(issue), message=format_import_issue(issue))
    assert len(wire.message) <= 240


def test_unknown_failure_has_no_exception_input():
    issue = make_import_issue(code="unreadable_file")
    assert format_import_issue(issue) == (
        "We couldn't read this file. Check its format and try again."
    )
    assert dataclasses.asdict(issue) == {
        "row": None,
        "column": None,
        "code": "unreadable_file",
        "value": None,
    }


def test_collector_stops_retaining_issues_but_keeps_error_count(monkeypatch):
    from app.services import import_issues

    constructed = []
    original = import_issues.ParsedImportIssue

    def observe(*args, **kwargs):
        constructed.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(import_issues, "ParsedImportIssue", observe)
    errors, issues = [], []
    for row in range(1, 813):
        append_import_issue(errors, issues, row=row, column="Value", code="not_number", value="abc")
    assert len(issues) == len(constructed) == 25
    assert len(errors) == 812
    assert errors[-1] == "Row 812: 'abc' isn't a number."


@pytest.mark.parametrize(
    "row,code,column,value",
    [
        ("weight,abc,kg,2026-10-16T12:06:00Z", "not_number", "Value", "abc"),
        ("weight,,kg,2026-10-16T12:06:00Z", "missing_value", "Value", None),
        (",70,kg,2026-10-16T12:06:00Z", "missing_value", "Metric", None),
        (
            "blood pressure,128/82/90,mmHg,2026-10-16T12:06:00Z",
            "invalid_bp",
            "Blood pressure",
            None,
        ),
        ("weight,70,kg,PHI_SENTINEL /srv/patient.xml", "invalid_date", "Date/time", None),
    ],
)
def test_csv_row_8_failure_is_actionable(row, code, column, value, caplog):
    from tests.import_issue_fixtures import ROW_8_CSV

    issues = []
    data = ROW_8_CSV.rsplit(b"\n", 2)[0] + b"\n" + row.encode() + b"\n"
    samples, errors = IMPORTERS["csv"](data, issues=issues)
    assert len(samples) == 6
    assert count_failed_rows(errors) == 1
    assert issues == [make_import_issue(row=8, column=column, code=code, value=value)]
    assert errors == [format_import_issue(issues[0])]
    assert "PHI_SENTINEL" not in repr((errors, issues)) + caplog.text


@pytest.mark.parametrize(
    "primary,secondary,invalid",
    [
        ("70", "abc", "abc"),
        ("70", "nan", "nan"),
        ("70", "inf", "inf"),
        ("70", "-inf", "-inf"),
        ("abc", "70", "abc"),
        ("nan", "abc", "nan"),
        ("70", "/srv/PHI_SENTINEL.csv", None),
    ],
)
def test_csv_numeric_issue_quotes_the_failing_cell(primary, secondary, invalid, caplog):
    data = f"metric,value,value2,date\nweight,{primary},{secondary},2026-10-16\n".encode()
    issues = []
    samples, errors = IMPORTERS["csv"](data, issues=issues)
    assert samples == []
    assert count_failed_rows(errors) == 1
    assert issues == [make_import_issue(row=2, column="Value", code="not_number", value=invalid)]
    assert errors == [format_import_issue(issues[0])]
    assert "PHI_SENTINEL" not in repr((errors, issues)) + caplog.text


@pytest.mark.parametrize("newline", [b"\n", b"\r\n", b"\r"])
def test_csv_blank_line_keeps_source_line(newline):
    issues = []
    data = newline.join([b"metric,value,date", b"", b"weight,abc,2026-10-16"])
    samples, errors = IMPORTERS["csv"](data, issues=issues)
    assert samples == []
    assert count_failed_rows(errors) == 1
    assert issues == [make_import_issue(row=3, column="Value", code="not_number", value="abc")]
    assert errors == ["Row 3: 'abc' isn't a number."]


@pytest.mark.parametrize("fmt", ["csv", "google_fit", "libreview", "dexcom", "garmin"])
@pytest.mark.parametrize("newline", [b"\n", b"\r\n", b"\r"])
def test_csv_provider_multiline_source_lines_preserve_samples_and_counts(fmt, newline):
    from app.services import health_import
    from app.services.parser_limits import HealthBudget

    header, valid = FORMAT_FIXTURES[fmt].splitlines()
    invalid = valid.replace(b"2026-10-16T12:00:00Z", b"bad-date")
    invalid = invalid.replace(b"2026-10-16T12:00:00", b"bad-date").replace(
        b"10-16-2026 12:00", b"bad-date"
    )
    # Multiline header and cells, blank records and an unterminated final line.
    data = (
        header
        + b',"unused\nheader"\n\n'
        + valid
        + ',"m\u00e9mo\nsecond ""line"""\n\n'.encode()
        + invalid
        + b',"bad\nrecord"\n\n'
        + invalid
        + b",last"
    )
    if fmt == "libreview":
        data = b'"LibreView\nexport"\n\n' + data
    data = data.replace(b"\n", newline)
    expected_rows = [10, 13] if fmt == "libreview" else [7, 10]
    expected_issues = [
        make_import_issue(row=row, column="Date/time", code="invalid_date") for row in expected_rows
    ]
    issues = []
    samples, errors = IMPORTERS[fmt](data, issues=issues)
    assert _encode_samples(samples) == EXPECTED_SAMPLE_BYTES[fmt]
    assert count_failed_rows(errors) == 2
    assert issues == expected_issues
    assert errors == [f"Row {row}: the date could not be read." for row in expected_rows]

    streamed, budget = [], HealthBudget()
    assert getattr(health_import, f"parse_{fmt}_chunks")(
        (bytes([byte]) for byte in data), budget=budget, issues=streamed
    ) == (samples, errors)
    assert streamed == expected_issues
    assert (budget.samples, budget.errors, budget.retained_rows) == (1, 2, 3)
    assert not budget.parse_limit_reached


def test_csv_source_lines_do_not_spend_or_refund_parse_budget(monkeypatch):
    from app.services import health_import, parser_limits
    from app.services.parser_limits import STOP_WARNING, TAIL_WARNING, HealthBudget

    monkeypatch.setattr(parser_limits, "MAX_PARSE_ROWS", 2)
    data = b"metric,value,date\n\n" + b"weight,abc,2026-10-16\n\n" * 3
    budget, issues = HealthBudget(), []
    samples, errors = health_import.parse_csv_chunks(
        (bytes([byte]) for byte in data), budget=budget, issues=issues
    )
    assert samples == []
    assert [issue.row for issue in issues] == [3, 5]
    assert count_failed_rows(errors) == 2
    assert (budget.samples, budget.errors, budget.retained_rows) == (0, 2, 2)
    assert budget.parse_limit_reached
    assert errors[:2] == [STOP_WARNING, TAIL_WARNING]


@pytest.mark.parametrize("fmt", ["google_fit", "libreview", "dexcom", "garmin"])
def test_provider_bad_date_keeps_one_failed_row(fmt):
    data = FORMAT_FIXTURES[fmt].replace(b"2026-10-16T12:00:00Z", b"bad-date")
    data = data.replace(b"2026-10-16T12:00:00", b"bad-date").replace(
        b"10-16-2026 12:00", b"bad-date"
    )
    issues = []
    samples, errors = IMPORTERS[fmt](data, issues=issues)
    assert samples == []
    assert count_failed_rows(errors) == 1
    assert issues == [make_import_issue(row=2, column="Date/time", code="invalid_date")]


@pytest.mark.parametrize("fmt", FORMAT_FIXTURES)
def test_unrecognized_file_is_safe_and_does_not_count_as_row(fmt):
    # Structural XML/JSON failures keep the atomic protocol refusal.
    data = {"apple_health": b"<HealthData/>", "fitbit": b"[]"}.get(fmt, b"unknown\n")
    issues = []
    samples, errors = IMPORTERS[fmt](data, issues=issues)
    assert samples == []
    assert issues == [make_import_issue(code="unreadable_file")]
    assert errors == [format_import_issue(issues[0])]
    assert count_failed_rows(errors) == 0


def test_csv_issue_cap_preserves_812_failed_rows():
    data = b"metric,value,date\n" + b"weight,abc,2026-10-16\n" * 812
    issues = []
    samples, errors = IMPORTERS["csv"](data, issues=issues)
    assert samples == []
    assert count_failed_rows(errors) == 812
    assert len(issues) == 25
    assert count_failed_rows(["row 2: old", "Row 3: new", "file failure"]) == 2


@pytest.mark.parametrize("fmt", FORMAT_FIXTURES)
def test_whole_reader_exception_never_leaks_or_masks_infrastructure(fmt, monkeypatch, caplog):
    from app.services import health_import
    from parser_runner.contract import ParserCode, ParserFailure

    def bad_reader(*args, **kwargs):
        raise ValueError("PHI_SENTINEL /srv/patient.xml <Record>")

    monkeypatch.setattr(health_import, f"_parse_{fmt}_core", bad_reader)
    # C2 owns the structural refusal contract, including unexpected decoder errors.
    with pytest.raises(ParserFailure) as caught:
        IMPORTERS[fmt](FORMAT_FIXTURES[fmt], issues=[])
    assert caught.value.code == ParserCode.invalid_request
    assert "PHI_SENTINEL" not in str(caught.value) + caplog.text


def test_health_issue_collector_spans_stream_chunks_and_members():
    from app.services import health_import
    from app.services.parser_limits import HealthBudget
    from tests.import_issue_fixtures import fixed_zip

    data = FORMAT_FIXTURES["csv"] + b"weight,abc,kg,2026-10-16,fixture\n" * 40
    issues, streamed = [], []
    samples, errors = health_import.parse_csv(data, issues=issues)
    actual = health_import.parse_csv_chunks(
        (bytes([byte]) for byte in data),
        budget=HealthBudget(),
        issues=streamed,
    )
    assert actual == (samples, errors)
    assert streamed == issues
    assert len(samples) == 1 and count_failed_rows(errors) == 40
    assert len(issues) == 25 and issues[0].row == 3
    # Garmin deliberately selects its first CSV, and the unread one adds no count. Fitbit
    # reads every member, so a bad record in one file is counted beside the other's reading.
    for fmt, members in [
        (
            "garmin",
            {"first.csv": b"Time,Weight\nbad,70 kg\n" * 1, "second.csv": FORMAT_FIXTURES["garmin"]},
        ),
        (
            "fitbit",
            {
                "weight-1.json": b'[{"date":"bad","weight":70}]',
                "weight-2.json": FORMAT_FIXTURES["fitbit"],
            },
        ),
    ]:
        issues = []
        samples, errors = IMPORTERS[fmt](fixed_zip(members), issues=issues)
        assert (len(samples), count_failed_rows(errors), len(issues)) == (
            (0, 1, 1) if fmt == "garmin" else (1, 1, 1)
        )


def test_diagnostic_projection_does_not_spend_or_refund_error_budget(monkeypatch):
    from app.services import health_import, import_issues, parser_limits
    from app.services.parser_limits import STOP_WARNING, TAIL_WARNING, HealthBudget

    monkeypatch.setattr(parser_limits, "MAX_PARSE_ROWS", 2)
    constructed = []
    original = import_issues.ParsedImportIssue

    def observe(*args, **kwargs):
        constructed.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(import_issues, "ParsedImportIssue", observe)
    budget, issues = HealthBudget(), []
    samples, errors = health_import.parse_csv_chunks(
        (b"metric,value,date\n" + b"weight,abc,2026-10-16\n" * 3,),
        budget=budget,
        issues=issues,
    )
    assert samples == []
    assert budget.errors == budget.retained_rows == len(issues) == len(constructed) == 2
    assert count_failed_rows(errors) == 2
    assert errors[:2] == [STOP_WARNING, TAIL_WARNING]


SAFE_WARNINGS = [
    "stopped after 20000 readings (very large export)",
    "Additional input was not counted; split the file to import the rest.",
    "only the first 10000 new readings will be imported (10000 more are ready for a second import)",
    "2 reading(s) are already in this person's history",
    "refused 3 implausible reading(s)",
    "only the first 10 readings were imported",
    "skipped 7 reading(s) already imported",
    "left out 3 reading(s) from a time when stored readings can't be read",
]


@pytest.mark.parametrize("notice", SAFE_WARNINGS)
def test_operational_warnings_are_recognized_in_full(notice):
    assert safe_import_warning(notice) == notice
    for bad in (notice + " PHI_SENTINEL", notice + "\n", notice.replace(" ", "\x00", 1), "x" * 241):
        assert safe_import_warning(bad) is None


@pytest.mark.parametrize("number", ["0", "01", "20001", "-1", "True", "1.5", "١"])
def test_warning_quantities_are_bounded_ascii_integers(number):
    assert safe_import_warning(f"refused {number} implausible reading(s)") is None


def test_legacy_payload_never_echoes_stored_exception():
    payload = json.dumps(
        {
            "warnings": ["PHI_SENTINEL /srv/patient.xml"],
            "errors": ["row 8: ValueError PHI_SENTINEL <Record>"],
            "rejected": [],
        }
    ).encode()
    decoded = _decode_messages(payload)
    assert [i.code for i in decoded.issues] == ["unreadable_file"]
    assert decoded.errors == [format_import_issue(make_import_issue(code="unreadable_file"))]
    assert "PHI_SENTINEL" not in repr(decoded)
    assert "ValueError" not in repr(decoded)


def test_v2_messages_are_versioned_bounded_and_round_trip():
    issue = ImportIssue(
        row=8,
        column="Value",
        code="not_number",
        value="abc",
        message="Row 8: 'abc' isn't a number.",
    )
    blob = _encode_messages([], [issue.message], [], [issue])
    assert json.loads(blob)["version"] == 2
    assert _decode_messages(blob).issues == [issue]
    capped = _decode_messages(_encode_messages([], [issue.message] * 812, [], [issue] * 812))
    assert len(capped.issues) == len(capped.errors) == 25


@pytest.mark.parametrize("version", [None, 2])
@pytest.mark.parametrize("state", ["absent", "null", "empty"])
@pytest.mark.parametrize("channel", ["warnings", "errors"])
def test_warning_only_payload_keeps_caps_without_diagnostic_failure(version, state, channel):
    payload = {"warnings": [], "errors": [], "rejected": [], channel: SAFE_WARNINGS * 2}
    if version is not None:
        payload["version"] = version
    if state != "absent":
        payload["issues"] = None if state == "null" else []
    decoded = _decode_messages(json.dumps(payload).encode())
    assert decoded.warnings == SAFE_WARNINGS
    assert decoded.errors == decoded.issues == []


@pytest.mark.parametrize("version", [None, 2, 99])
@pytest.mark.parametrize("state", ["absent", "null", "empty"])
def test_legacy_diagnostics_do_not_hide_safe_operational_warnings(version, state):
    payload = {
        "warnings": [SAFE_WARNINGS[1], "PHI_SENTINEL /srv/patient.xml"],
        "errors": ["row 8: ValueError PHI_SENTINEL <Record>"],
        "rejected": [],
    }
    if version is not None:
        payload["version"] = version
    if state != "absent":
        payload["issues"] = None if state == "null" else []
    decoded = _decode_messages(json.dumps(payload).encode())
    assert decoded.warnings == [SAFE_WARNINGS[1]]
    # A supported explicit empty array is authoritative, including over raw strings.
    assert [issue.code for issue in decoded.issues] == (
        [] if version == 2 and state == "empty" else ["unreadable_file"]
    )
    assert "PHI_SENTINEL" not in repr(decoded)


@pytest.mark.parametrize(
    "change",
    [
        {"row": True},
        {"row": 0},
        {"column": "PHI_SENTINEL"},
        {"code": "ValueError"},
        {"value": "/srv/PHI_SENTINEL"},
        {"value": "ab\x00c"},
        {"value": "x" * 81},
        {"extra": "PHI_SENTINEL"},
        {"message": "x" * 241},
    ],
)
def test_malformed_stored_issue_is_generic(change):
    issue = {
        "row": 8,
        "column": "Value",
        "code": "not_number",
        "value": "abc",
        "message": "Row 8: 'abc' isn't a number.",
    }
    decoded = _decode_messages(
        json.dumps(
            {
                "version": 2,
                "warnings": [SAFE_WARNINGS[1]],
                "errors": ["PHI_SENTINEL"],
                "issues": [issue | change],
                "rejected": [],
            }
        ).encode()
    )
    assert decoded.warnings == [SAFE_WARNINGS[1]]
    assert [i.code for i in decoded.issues] == ["unreadable_file"]
    assert "PHI_SENTINEL" not in repr(decoded)


def test_valid_stored_fields_regenerate_message_and_replace_legacy_diagnostics():
    issue = {
        "row": 8,
        "column": "Value",
        "code": "not_number",
        "value": "abc",
        "message": "ValueError PHI_SENTINEL /srv/patient",
    }
    decoded = _decode_messages(
        json.dumps(
            {
                "version": 2,
                "warnings": SAFE_WARNINGS,
                "errors": ["PHI_SENTINEL"],
                "issues": [issue],
                "rejected": [],
            }
        ).encode()
    )
    assert decoded.warnings == SAFE_WARNINGS
    assert decoded.errors == ["Row 8: 'abc' isn't a number."]
    assert decoded.issues[0].message == decoded.errors[0]
    assert "PHI_SENTINEL" not in repr(decoded)


@pytest.mark.parametrize(
    "payload",
    [
        b"{",
        b"null",
        b"[]",
        b'{"version":2,"issues":"PHI_SENTINEL"}',
        b'{"issues":"PHI_SENTINEL"}',
        b'{"issues":[{}]}',
        b'{"version":99}',
        b'{"warnings":null}',
        b'{"errors":[false]}',
    ],
)
def test_invalid_message_payload_is_generic(payload):
    assert [i.code for i in _decode_messages(payload).issues] == ["unreadable_file"]


def test_empty_old_payload_stays_empty():
    decoded = _decode_messages(b'{"warnings":[],"errors":[],"rejected":[]}')
    assert decoded.errors == decoded.warnings == decoded.issues == decoded.rejected == []


def test_health_issue_wire_round_trip_has_only_bounded_data():
    from parser_runner.algorithms import health_issues_from_wire, health_issues_to_wire
    from parser_runner.contract import ParserFailure

    issue = make_import_issue(row=8, column="Value", code="not_number", value="abc")
    rows = health_issues_to_wire((issue,))
    assert rows == [{"row": 8, "column": "Value", "code": "not_number", "value": "abc"}]
    assert health_issues_from_wire(rows) == (issue,)
    assert health_issues_from_wire([]) == ()
    assert len(health_issues_from_wire(rows * 25)) == 25
    with pytest.raises(ParserFailure):
        health_issues_from_wire(rows * 26)
    with pytest.raises(ParserFailure):
        health_issues_to_wire((issue,) * 26)


@pytest.mark.parametrize(
    "change",
    [
        {"row": True},
        {"row": 0},
        {"row": 2_147_483_648},
        {"column": "PHI_SENTINEL"},
        {"code": "ValueError"},
        {"value": "x" * 81},
        {"value": "/srv/PHI_SENTINEL.xml"},
        {"value": "ab\x00c"},
        {"message": "PHI_SENTINEL"},
        {"exception": "PHI_SENTINEL"},
        {"code": "invalid_date"},
        {"code": "invalid_bp"},
        {"code": "unreadable_file"},
    ],
)
def test_health_issue_wire_rejects_compromised_child_fields(change, monkeypatch):
    from parser_runner import algorithms
    from parser_runner.contract import ParserFailure

    row = {"row": 8, "column": "Value", "code": "not_number", "value": "abc"}

    def forbidden(*args, **kwargs):
        pytest.fail("constructed an issue before admitting the complete array")

    monkeypatch.setattr(algorithms, "ParsedImportIssue", forbidden)
    with pytest.raises(ParserFailure):
        algorithms.health_issues_from_wire([row, row | change])
