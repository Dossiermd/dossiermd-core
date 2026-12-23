import XCTest
@testable import DossierMD

/// Twins: web lib/importPreview.test.ts ↔ Android ImportPreviewTest/ImportDtoTest.
final class ImportPreviewTests: XCTestCase {
    private let previewJSON = #"""
    {"run_id":"11111111-1111-1111-1111-111111111111",
     "member_id":"22222222-2222-2222-2222-222222222222",
     "format":"csv","detection":"unknown","filename":"fixture.csv",
     "rows":1,"staged":1,"duplicates":0,"skipped":5,"truncated":0,
     "rejected":[],"normalised_units":{},"span_start":null,"span_end":null,
     "series":[{"metric_type":"blood_pressure","custom_metric":null,
       "label":"Blood pressure","unit":"mmHg","count":2,"min_value":128,"max_value":140,
       "first_at":"2026-10-16T12:00:00Z","last_at":"2026-10-16T12:01:00Z"}],
     "warnings":[],"errors":[],
     "limits":{"max_import_rows":10000,"max_parse_rows":20000,"max_upload_mb":25},
     "expires_at":"2026-10-17T12:00:00Z"}
    """#

    func testOldAndNullImportFieldsStayUnknown() throws {
        for state in ["absent", "null", "empty"] {
            var wire = try XCTUnwrap(
                JSONSerialization.jsonObject(with: Data(previewJSON.utf8)) as? [String: Any]
            )
            if state != "absent" {
                if state == "null" { wire["issues"] = NSNull() }
                else { wire["issues"] = [Any]() }
                var series = try XCTUnwrap(wire["series"] as? [[String: Any]])
                for field in ["min_value2", "max_value2", "value2_count"] {
                    series[0][field] = NSNull()
                }
                wire["series"] = series
            }
            let preview = try JSONDecoder().decode(
                ImportPreviewOut.self, from: JSONSerialization.data(withJSONObject: wire)
            )
            if state == "empty" { XCTAssertEqual(preview.issues, []) }
            else { XCTAssertNil(preview.issues) }
            XCTAssertNil(preview.series[0].min_value2)
            XCTAssertNil(preview.series[0].max_value2)
            XCTAssertNil(preview.series[0].value2_count)
            XCTAssertEqual(preview.skipped, 5)
            XCTAssertEqual(importSeriesText(preview.series[0]), "Systolic 128–140 mmHg · Diastolic unavailable")
            XCTAssertNil(importSeriesStatus(preview.series[0]))
        }
    }

    func testPairedSummaryAndIssueWireDecode() throws {
        var wire = try XCTUnwrap(
            JSONSerialization.jsonObject(with: Data(previewJSON.utf8)) as? [String: Any]
        )
        wire["issues"] = [["row": 8, "column": "Value", "code": "not_number",
                          "value": "abc", "message": "Row 8: 'abc' isn't a number."]]
        var series = try XCTUnwrap(wire["series"] as? [[String: Any]])
        series[0]["min_value2"] = 82
        series[0]["max_value2"] = 90
        series[0]["value2_count"] = 2
        wire["series"] = series
        let preview = try JSONDecoder().decode(
            ImportPreviewOut.self, from: JSONSerialization.data(withJSONObject: wire)
        )
        XCTAssertEqual(preview.series[0].min_value2, 82)
        XCTAssertEqual(preview.series[0].max_value2, 90)
        XCTAssertEqual(preview.series[0].value2_count, 2)
        XCTAssertEqual(preview.issues?.first?.row, 8)
        XCTAssertEqual(preview.issues?.first?.code, "not_number")
        XCTAssertEqual(preview.issues?.first?.value, "abc")
        let resultJSON = #"{"created":1,"skipped":0,"errors":[],"duplicates":2,"rejected":[],"normalised_units":{"Kilogrammes":"kg"}}"#
        let result = try JSONDecoder().decode(MeasurementImportResult.self, from: Data(resultJSON.utf8))
        XCTAssertNil(result.issues)
        XCTAssertEqual(result.duplicates, 2)
        XCTAssertEqual(result.normalised_units["Kilogrammes"], "kg")
    }

    private let warningPreviewJSON = #"""
    {
      "run_id": "11111111-1111-1111-1111-111111111111",
      "member_id": "22222222-2222-2222-2222-222222222222",
      "format": "csv", "detection": "unknown", "filename": "fixture.csv",
      "rows": 10000, "staged": 10000, "duplicates": 0, "skipped": 0, "truncated": 10000,
      "rejected": [], "normalised_units": {}, "span_start": null, "span_end": null,
      "series": [],
      "warnings": [
        "stopped after 20000 readings (very large export)",
        "Additional input was not counted; split the file to import the rest.",
        "only the first 10000 new readings will be imported (10000 more are ready for a second import)"
      ],
      "errors": [],
      "limits": {"max_import_rows": 10000, "max_parse_rows": 20000, "max_upload_mb": 25},
      "expires_at": "2026-10-17T12:00:00Z"
    }
    """#
    private let generic = "We couldn't read this file. Check its format and try again."
    private let tail = "Additional input was not counted; split the file to import the rest."
    private var issue: ImportIssue {
        ImportIssue(row: 8, column: "Value", code: "not_number", value: "abc", message: "Row 8: 'abc' isn't a number.")
    }
    private func preview() throws -> ImportPreviewOut {
        try JSONDecoder().decode(ImportPreviewOut.self, from: Data(warningPreviewJSON.utf8))
    }
    private func bp() -> ImportSeriesSummary {
        ImportSeriesSummary(metric_type: "blood_pressure", label: "Blood pressure", unit: "mmHg",
            count: 1, min_value: 128, max_value: 128,
            first_at: "2026-10-16T12:00:00Z", last_at: "2026-10-16T12:00:00Z",
            min_value2: 82, max_value2: 82, value2_count: 1)
    }

    func testSinglePairSurvivesWireDecode() throws {
        let json = #"""
        {"metric_type":"blood_pressure","custom_metric":null,
         "label":"Blood pressure","unit":"mmHg","count":1,
         "min_value":128,"max_value":128,"min_value2":82,"max_value2":82,
         "value2_count":1,"first_at":"2026-10-16T12:00:00Z",
         "last_at":"2026-10-16T12:00:00Z"}
        """#
        var summary = try JSONDecoder().decode(ImportSeriesSummary.self, from: Data(json.utf8))
        XCTAssertEqual(importSeriesText(summary), "128/82 mmHg")
        // Only a delivered policy in the preview's unit yields a status.
        let policy = testDelivered("mmHg", 90, 120, 60, 80)
        XCTAssertEqual(importSeriesStatus(summary, policy), "high")
        XCTAssertNil(importSeriesStatus(summary))
        summary.value2_count = nil
        XCTAssertNil(importSeriesStatus(summary, policy))
        XCTAssertEqual(importIssueAction("invalid_bp"), "Use two numbers separated by / and import the file again.")
    }

    func testSeparateRangesAndUnknownSecondaryCoverage() {
        var summary = bp()
        XCTAssertEqual(importSeriesText(summary), "128/82 mmHg")
        summary.count = 2; summary.max_value = 140; summary.max_value2 = 90; summary.value2_count = 2
        XCTAssertEqual(importSeriesText(summary), "Systolic 128–140 mmHg · Diastolic 82–90 mmHg")
        summary.count = 3
        XCTAssertEqual(importSeriesText(summary), "Systolic 128–140 mmHg · Diastolic 82–90 mmHg · 2 of 3 readings have both values")
        for count in [0, nil] as [Int?] {
            summary = bp(); summary.min_value2 = nil; summary.max_value2 = nil; summary.value2_count = count
            XCTAssertEqual(importSeriesText(summary), "Systolic 128 mmHg · Diastolic unavailable")
        }
        summary = bp(); summary.metric_type = "weight"; summary.min_value = 70; summary.max_value = 70.25; summary.unit = "kg"
        XCTAssertEqual(importSeriesText(summary), "70–70.3 kg")
        summary.metric_type = "steps"; summary.min_value = 8000; summary.max_value = 12000; summary.unit = nil
        XCTAssertEqual(importSeriesText(summary), "8000–12000")
    }

    func testOnlyCompleteSinglePairsReceiveTheExistingBandVerdict() {
        for (sys, dia, expected) in [(118.0, 95.0, "high"), (118.0, 75.0, "normal"), (85.0, 55.0, "low"), (85.0, 95.0, "high")] {
            var summary = bp()
            summary.min_value = sys; summary.max_value = sys; summary.min_value2 = dia; summary.max_value2 = dia
            XCTAssertEqual(importSeriesStatus(summary, testDelivered("mmHg", 90, 120, 60, 80)), expected)
        }
        let edits: [(inout ImportSeriesSummary) -> Void] = [
            { $0.count = 2; $0.value2_count = 2 }, { $0.value2_count = nil }, { $0.value2_count = 0 },
            { $0.min_value2 = nil }, { $0.max_value2 = nil }, { $0.unit = "unknown" },
            { $0.metric_type = "weight" }, { $0.max_value = 140 }, { $0.max_value2 = 90 },
        ]
        for edit in edits { var summary = bp(); edit(&summary); XCTAssertNil(importSeriesStatus(summary, testDelivered("mmHg", 90, 120, 60, 80))) }
        // A non-BP series is never judged as a pair: even a one-value policy in its own unit yields no status.
        var weight = bp(); weight.metric_type = "weight"; weight.unit = "kg"; weight.min_value2 = nil; weight.max_value2 = nil; weight.value2_count = nil
        XCTAssertNil(importSeriesStatus(weight, testDelivered("kg", 50, 90)))
    }

    func testWarningOnlyOldPreviewHasNoUnreadableFileIssue() throws {
        for state in ["absent", "null", "empty"] {
            var wire = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(warningPreviewJSON.utf8)) as? [String: Any])
            if state == "null" { wire["issues"] = NSNull() }
            if state == "empty" { wire["issues"] = [Any]() }
            let preview = try JSONDecoder().decode(ImportPreviewOut.self, from: JSONSerialization.data(withJSONObject: wire))
            XCTAssertTrue(importPreviewIssues(preview).isEmpty)
            XCTAssertEqual(importPreviewWarnings(preview), preview.warnings)
            XCTAssertEqual(preview.skipped, 0)
        }
    }

    func testFractionalBoundariesMatchWebToFixed() {
        for (value, expected) in [
            (70.05, "70.0"), (70.15, "70.2"), (70.25, "70.3"), (70.35, "70.3"),
            (70.75, "70.8"), (0.05, "0.1"), (0.15, "0.1"),
            (-70.25, "-70.3"), (-70.35, "-70.3"), (-0.01, "-0.0"), (-0.0, "0"),
        ] {
            var summary = bp(); summary.metric_type = "weight"; summary.unit = "kg"
            summary.min_value = value; summary.max_value = value
            XCTAssertEqual(importSeriesText(summary), "\(expected) kg")
        }
    }

    func testMixedLegacyWarningsRetainOnlySafeNotices() throws {
        var p = try preview()
        p.warnings = [tail, "ValueError PHI_SENTINEL /srv/patient.xml"]
        XCTAssertEqual(importPreviewIssues(p).map(\.message), [generic])
        XCTAssertEqual(importPreviewWarnings(p), [tail])
        let output = String(describing: importPreviewIssues(p)) + String(describing: importPreviewWarnings(p))
        for forbidden in ["PHI_SENTINEL", "ValueError", "/srv/"] { XCTAssertFalse(output.contains(forbidden)) }
        p.issues = [issue]
        XCTAssertEqual(importPreviewIssues(p), [issue])
        XCTAssertEqual(importPreviewWarnings(p), [tail])
        p.issues = []
        XCTAssertTrue(importPreviewIssues(p).isEmpty)
        XCTAssertEqual(p.skipped, 0)
    }

    func testEveryOperationalTemplateIsRecognizedInBothChannelsAndDeduplicated() throws {
        for warning in ["stopped after 20000 readings (very large export)", tail,
            "only the first 1 new readings will be imported (20000 more are ready for a second import)",
            "20000 reading(s) are already in this person's history", "refused 1 implausible reading(s)",
            "only the first 20000 readings were imported", "skipped 1 reading(s) already imported",
            "left out 3 reading(s) from a time when stored readings can't be read"] {
            var p = try preview(); p.warnings = [warning]; p.errors = [warning]
            XCTAssertEqual(importPreviewWarnings(p), [warning])
            XCTAssertTrue(importPreviewIssues(p).isEmpty)
        }
    }

    func testAlteredWarningsAndMalformedIssuesNeverReachTheDisplay() throws {
        for warning in ["\(tail) extra", "\(tail)\n", String(repeating: "x", count: 241),
            "refused 0 implausible reading(s)", "refused 01 implausible reading(s)",
            "refused 20001 implausible reading(s)", "refused 99999999999999999999 implausible reading(s)",
            "refused １ implausible reading(s)", "<Record PHI_SENTINEL/>", "/srv/patient.csv"] {
            var p = try preview(); p.warnings = [warning]
            XCTAssertTrue(importPreviewWarnings(p).isEmpty)
            XCTAssertEqual(importPreviewIssues(p).map(\.message), [generic])
        }
        let edits: [(inout ImportIssue) -> Void] = [
            { $0.code = "new_code" }, { $0.column = "PHI_SENTINEL" }, { $0.message = "ValueError PHI_SENTINEL" },
            { $0.value = "/srv/patient.csv" }, { $0.value = "abc\n" }, { $0.value = String(repeating: "x", count: 81) },
            { $0.row = 0 }, { $0.row = 2147483648 },
        ]
        for edit in edits {
            var bad = issue; edit(&bad)
            var p = try preview(); p.issues = [bad]
            XCTAssertEqual(importPreviewIssues(p).map(\.message), [generic])
        }
    }

    func testBoundedIssuesNeverRecalculateSkipped() throws {
        var p = try preview(); p.skipped = 812; p.issues = Array(repeating: issue, count: 25)
        p.errors = ["ValueError PHI_SENTINEL"]
        XCTAssertEqual(importPreviewIssues(p).count, 25)
        XCTAssertEqual(p.skipped, 812)
        XCTAssertEqual(importInFile(rows: p.rows, truncated: p.truncated, skipped: p.skipped), 20812)
        p.issues = []; XCTAssertTrue(importPreviewIssues(p).isEmpty)
        p.issues = Array(repeating: issue, count: 26)
        XCTAssertEqual(importPreviewIssues(p).map(\.message), [generic])
    }

    func testSupportedReasonsAreReconstructedWithoutRawInput() throws {
        let reasons = [
            "not_number": "enter a number.",
            "missing_value": "a required value is missing.",
            "invalid_date": "the date could not be read.",
            "invalid_bp": "enter blood pressure as two numbers, such as 128/82.",
            "unsupported_row": "this row could not be read.",
        ]
        for (code, reason) in reasons {
            var supported = ImportIssue(row: 8, column: "Value", code: code, value: nil, message: "Row 8: \(reason)")
            var p = try preview(); p.issues = [supported]
            XCTAssertEqual(importPreviewIssues(p), [supported])
            supported.row = nil; supported.message = reason; p.issues = [supported]
            XCTAssertEqual(importPreviewIssues(p).first?.message, reason)
        }
    }

    func testActionsUseTheClosedVocabulary() {
        let actions = [
            "not_number": "Replace this with a number and import the file again.",
            "missing_value": "Fill in the missing value and import the file again.",
            "invalid_date": "Use a date such as 2026-10-16 and import the file again.",
            "invalid_bp": "Use two numbers separated by / and import the file again.",
            "unsupported_row": "Check this row against the selected format and import the file again.",
            "unreadable_file": "Choose the matching export format and try again.",
            "unknown": "Choose the matching export format and try again.",
        ]
        for (code, action) in actions { XCTAssertEqual(importIssueAction(code), action) }
    }
}
