import XCTest
@testable import DossierMD

final class LabPanelClearingTests: XCTestCase {
    func testLabNumbersRejectNonFiniteInputLikeUnparseableInput() {
        for raw in ["nan", "NaN", "NAN", "inf", "Inf", "INF", "infinity", "Infinity", "INFINITY",
                    "1e3", "1e999", "1E999", "-inf", "+Infinity", "  nan  ", "", "synthetic invalid"] {
            XCTAssertNil(labNumber(raw), raw)
        }
    }

    func testLabNumbersKeepFiniteAndCommaDecimalInput() {
        for (raw, expected) in [("0", 0.0), ("-2.75", -2.75), (" 12,5 ", 12.5)] {
            XCTAssertEqual(labNumber(raw), expected, raw)
        }
    }

    // Nonblank invalid drafts are refused by the hosted DecimalMedicationFormsTests editor.
    func testBlankOptionalReferenceBoundsAreOmittedFromThePayload() throws {
        let result = LabResultIn(analyte: "synthetic", value: 2,
            ref_low: labNumber(""), ref_high: labNumber(" "))
        let body = try encoded(LabPanelUpdate(results: [result]))
        let rows = try XCTUnwrap(body["results"] as? [[String: Any]])
        XCTAssertEqual(rows.first?["value"] as? Double, 2)
        XCTAssertNil(rows.first?["ref_low"])
        XCTAssertNil(rows.first?["ref_high"])
    }

    func testLabJson4xxDetailsAndSpecialFailureMessagesSurvive() {
        let fallback = "Could not save results. Try again."
        for code in [400, 401, 404, 409, 422, 429] {
            let error = ApiError.http(status: code, body: #"{"detail":"Synthetic lab refusal"}"#,
                contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
            XCTAssertEqual(labPanelWriteError(error, fallback), "Synthetic lab refusal")
        }
        let viewOnly = ApiError.http(status: 403,
            body: #"{"detail":"read-only access — needs member role or higher"}"#,
            contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(labPanelWriteError(viewOnly, fallback), VIEW_ONLY_MESSAGE)
        let off = ApiError.http(status: 403, body: #"{"detail":"policy_denied"}"#,
            contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(labPanelWriteError(off, fallback), POLICY_DENIED_MESSAGE)
        let field = ApiError.http(status: 422, body: #"{"detail":[{"loc":["body","results",0,"value"],"msg":"Synthetic field refusal","type":"value_error"}]}"#,
            contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertTrue(labPanelWriteError(field, fallback).contains("Synthetic field refusal"))
        XCTAssertEqual(labPanelWriteError(URLError(.notConnectedToInternet), fallback), OFFLINE_WRITE_MESSAGE)
        XCTAssertEqual(labPanelWriteError(URLError(.timedOut), fallback), UNCONFIRMED_WRITE_MESSAGE)
        XCTAssertEqual(labPanelWriteError(CancellationError(), fallback), UNCONFIRMED_WRITE_MESSAGE)
    }

    func testOtherLabFailuresUseTheSafeSentenceWithoutLocalizedDescriptions() {
        let fallback = "Could not save results. Try again."
        let failures: [Error] = [
            ApiError.http(status: 503, body: #"{"detail":"Synthetic internal server description"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 422, body: #"{"detail":"Synthetic proxy description"}"#, contentType: "text/html", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 422, body: #"{"detail":"Synthetic unknown-source description"}"#, contentType: nil, requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 422, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 422, body: "{broken", contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            ApiError.http(status: 422, body: #"{"detail":"   "}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil),
            EncodingError.invalidValue(Double.nan, .init(codingPath: [], debugDescription: "Synthetic encoding description")),
            NSError(domain: "SyntheticLabFailure", code: 1, userInfo: [NSLocalizedDescriptionKey: "Synthetic localized description"]),
        ]
        for failure in failures {
            XCTAssertEqual(labPanelWriteError(failure, fallback), fallback)
        }
    }

    func testLabValidationDetailsNameTheFieldsWithoutShowingInputMetadata() {
        let error = ApiError.http(status: 422, body: #"{"detail":[{"loc":["body","results",0,"value"],"msg":"Invalid number","input":"Synthetic hidden input"},{"loc":["body","collected_on"],"msg":"Invalid date"},{"loc":["query"],"msg":"Synthetic refusal"},{"msg":"   "}]}"#,
            contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(labPanelWriteError(error, "Could not save results. Try again."),
            "Value: Invalid number\nCollected on: Invalid date\nSynthetic refusal")
    }

    func testLabDetailShapesMatchTheAndroidHumanReasonParser() {
        let fallback = "Could not save results. Try again."
        let cases: [(String, String)] = [
            (#"{"detail":{"message":"  Synthetic lab refusal  "}}"#, "Synthetic lab refusal"),
            (#"{"detail":["  Synthetic refusal  ",{"loc":["header"],"msg":"Missing header"}]}"#, "Synthetic refusal\nMissing header"),
            (#"{"detail":42}"#, "42"),
            (#"{"detail":true}"#, "true"),
            (#"{"detail":false}"#, "false"),
            (#"{"detail":[]}"#, fallback),
            (#"{"detail":[{},null,[],{"msg":"   "}]}"#, fallback),
            (#"{"detail":{"message":"   "}}"#, fallback),
            (#"{"detail":{"message":[]}}"#, fallback),
            (#"{"detail":null}"#, fallback),
            (#"{"detail":{}}"#, fallback),
        ]
        for (body, expected) in cases {
            XCTAssertEqual(labPanelWriteError(ApiError.http(status: 422, body: body,
                contentType: "application/json", requestId: nil, retryAfterSeconds: nil), fallback), expected, body)
        }
    }

    func testEditorUsesFiniteNumbersAndTheLabMapperForCreateAndEdit() throws {
        let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/LabsScreen.swift")
        let source = try String(contentsOf: url, encoding: .utf8)
        let editor = try block("struct AddLabPanelDialog: View", in: source)
        XCTAssertTrue(editor.contains("labNumber(r.value) != nil"))
        for field in ["value: labNumber(r.value)", "ref_low: labNumber(r.refLow)", "ref_high: labNumber(r.refHigh)"] {
            XCTAssertTrue(editor.contains(field), field)
        }
        XCTAssertEqual(editor.components(separatedBy: "failureMessage: { labPanelWriteError(").count - 1, 2)
    }

    private func block(_ marker: String, in source: String) throws -> String {
        let start = try XCTUnwrap(source.range(of: marker))
        let opening = try XCTUnwrap(source[start.lowerBound...].firstIndex(of: "{"))
        var depth = 0
        for index in source[opening...].indices {
            if source[index] == "{" { depth += 1 }
            if source[index] == "}" { depth -= 1 }
            if depth == 0 { return String(source[opening...index]) }
        }
        throw NSError(domain: "LabPanelClearingTests", code: 1)
    }

    func testLabErrorsStayPinnedAndThePendingFormCannotBeDismissed() throws {
        let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/LabsScreen.swift")
        let source = try String(contentsOf: url, encoding: .utf8)
        let editor = try block("struct AddLabPanelDialog: View", in: source)
        let body = try block("var body: some View", in: editor)
        XCTAssertTrue(body.contains(".safeAreaInset(edge: .bottom) { recovery }"))
        XCTAssertTrue(try block("private var recovery: some View", in: editor).contains("FormActionMessage(error: submit.error, blockedReason:"))
        XCTAssertFalse(try block("ScrollView", in: body).contains("submit.error"))
        let toolbar = try block(".toolbar", in: body)
        XCTAssertTrue(try block("ToolbarItem(placement: .cancellationAction)", in: toolbar).contains(".disabled(submit.saving)"))
        XCTAssertTrue(body.contains(".interactiveDismissDisabled(submit.editsLocked)"))
        XCTAssertFalse(editor.contains("exclude_from_processing` is deliberately absent"))
        XCTAssertTrue(editor.contains("exclude_from_processing: keepPrivate"))
        XCTAssertTrue(editor.contains("let failure = \"Could not save results. Try again.\""))
    }

    private func encoded<T: Encodable>(_ value: T) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(value)) as? [String: Any])
    }

    func testEditClearSetSendsNullWithoutClearingUntouchedFields() throws {
        let body = try encoded(LabPanelUpdate(clear: ["lab_name", "notes"]))
        XCTAssertTrue(body["lab_name"] is NSNull)
        XCTAssertTrue(body["notes"] is NSNull)
        XCTAssertNil(body["document_id"])
        XCTAssertNil(body["panel_name"])
        XCTAssertNil(body["clear"])
    }

    func testEnteredValuesWinOverTheClearSetAndEveryOtherFieldStillEncodes() throws {
        let body = try encoded(LabPanelUpdate(panel_type: "other", panel_name: "Synthetic panel",
            collected_on: "2026-10-01", fasting: false, source: "manual", document_id: "doc_fixture",
            lab_name: "Synthetic lab", notes: "Synthetic notes", exclude_from_processing: true,
            results: [], clear: ["lab_name", "notes"]))
        XCTAssertEqual(body["lab_name"] as? String, "Synthetic lab")
        XCTAssertEqual(body["notes"] as? String, "Synthetic notes")
        XCTAssertEqual(Set(body.keys), ["panel_type", "panel_name", "collected_on", "fasting", "source",
            "document_id", "lab_name", "notes", "exclude_from_processing", "results"])
    }

    func testCreateAndAnUpdateWithoutAClearSetStillOmitNilFields() throws {
        let create = try encoded(LabPanelCreate(member_id: "mem_fixture", panel_type: "other",
            panel_name: "Synthetic panel", collected_on: "2026-10-01"))
        let update = try encoded(LabPanelUpdate())
        for body in [create, update] {
            XCTAssertNil(body["lab_name"])
            XCTAssertNil(body["notes"])
            XCTAssertNil(body["document_id"])
        }
    }

    func testEditorExplicitlyClearsOnlyItsOptionalText() throws {
        let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/LabsScreen.swift")
        let source = try String(contentsOf: url, encoding: .utf8)
        let start = try XCTUnwrap(source.range(of: "let update = LabPanelUpdate("))
        let end = try XCTUnwrap(source.range(of: "let create = LabPanelCreate(", range: start.upperBound..<source.endIndex))
        let edit = String(source[start.lowerBound..<end.lowerBound])
        XCTAssertTrue(edit.contains("lab_name: blankToNil(labName)"))
        XCTAssertTrue(edit.contains("notes: blankToNil(notes)"))
        XCTAssertTrue(edit.contains("clear: [\"lab_name\", \"notes\"]"))
        XCTAssertFalse(edit.contains("\"document_id\""))
    }
}
