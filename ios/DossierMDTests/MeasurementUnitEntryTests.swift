import CryptoKit
import XCTest
@testable import DossierMD

/// Source-only on Linux; these do not claim SwiftUI or XCTest execution.
final class MeasurementUnitEntryTests: XCTestCase {
    func testDiastolicClearIsExplicitNullWhileUntouchedFieldsStayOmitted() throws {
        let encoder = JSONEncoder()
        var update = MeasurementUpdate(value: 120, value2: nil, unit: nil, measured_at: nil, notes: nil)
        let untouched = try XCTUnwrap(JSONSerialization.jsonObject(with: encoder.encode(update)) as? [String: Any])
        XCTAssertNil(untouched["value2"])
        XCTAssertNil(untouched["unit"])
        update.clearValue2 = true
        let cleared = try XCTUnwrap(JSONSerialization.jsonObject(with: encoder.encode(update)) as? [String: Any])
        XCTAssertTrue(cleared["value2"] is NSNull)
        XCTAssertNil(cleared["clearValue2"])
        XCTAssertNil(cleared["notes"])
        update.value2 = 81.5
        let changed = try XCTUnwrap(JSONSerialization.jsonObject(with: encoder.encode(update)) as? [String: Any])
        XCTAssertEqual(changed["value2"] as? Double, 81.5)
    }
    func testUnusualPromptKeepsTheTypedCommaDecimal() {
        XCTAssertEqual(measurementSoftPrompt("temperature", 41.5, nil, "°C", nil, 0, "41,5"),
            "41,5 °C is outside the usual entry range of 35–40 °C. Check the value and unit before saving.")
    }
    func testDecimalDraftsAndRegistryDefaults() {
        XCTAssertEqual(parseNumber("6,2"), 6.2)
        XCTAssertEqual(normaliseMeasurementUnit("blood_glucose", "  "), "mmol/L")
        XCTAssertNil(measurementDraftError("blood_glucose", "6,2", nil, "  "))
        for raw in ["1.234,5", "1,2.3"] {
            let error = measurementDraftError("blood_glucose", raw, nil, "mmol/L")
            XCTAssertEqual(error?.field, "value")
            XCTAssertEqual(error?.message, DECIMAL_HINT)
            XCTAssertEqual(measurementSubmitDecision(error, nil, false), .refused)
        }
        for unit in ["Kilogrammes", "lbs"] { XCTAssertNil(measurementDraftError("weight", "82", nil, unit)) }
        XCTAssertNil(measurementDraftError("blood_glucose", "90,091", nil, "MG/DL"))
        XCTAssertNil(measurementDraftError("temperature", "98,6", nil, "deg F"))
        XCTAssertNil(measurementDraftError("inr", "1,2", nil, ""))
        XCTAssertEqual(measurementDraftError("heart_rate", "60", nil, "/min")?.field, "unit")
        XCTAssertEqual(measurementDraftError("blood_pressure", "120,5", "1.234,5", "mmHg")?.field, "value2")
    }
    func testHardBoundsAndSelectedUnitSoftCopy() {
        XCTAssertEqual(measurementDraftError("blood_glucose", "1081.0920001", nil, "mg/dL")?.message,
            "Enter Blood glucose between 5.40546 and 1081.092 mg/dL.")
        XCTAssertEqual(measurementSoftPrompt("blood_glucose", 999, nil, "mg/dL", nil, 0),
            "999 mg/dL is outside the usual entry range of 54.0546–360.364 mg/dL. Check the value and unit before saving.")
        XCTAssertEqual(measurementSoftPrompt("blood_pressure", 220, 220, "mmHg", nil, 0),
            "220 mmHg is outside the usual entry range of 80–200 mmHg. Check the value and unit before saving.")
        XCTAssertEqual(measurementSoftPrompt("blood_pressure", 120, 130, "mmHg", nil, 0), swapPromptText)
        XCTAssertEqual(measurementSubmitDecision(nil, "check", false), .confirm)
        XCTAssertEqual(measurementSubmitDecision(nil, "check", true), .save)
        XCTAssertEqual(measurementSubmitDecision(nil, nil, false), .save)
        XCTAssertNil(measurementDraftError("temperature", "41,5", nil, "°C"))
    }
    /// Exercises the same pure decision the SwiftUI save guard consumes. The source-wiring
    /// gate pins that guard before onSave; actual SwiftUI/XCTest execution remains a Mac gate.
    func testPreCaptureRefusalsKeepTheDraftAndQueueEmpty() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let key = SymmetricKey(size: .bits256)
        let queue = OfflineQueue(baseDir: directory, key: { key }, userId: "user-1")
        let cases: [(String, String, String?, String, String)] = [
            ("blood_glucose", "6,2", nil, "oz", "Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here."),
            ("blood_glucose", "1081.0920001", nil, "mg/dL", "Enter Blood glucose between 5.40546 and 1081.092 mg/dL."),
            ("blood_glucose", "1.234,5", nil, "mmol/L", DECIMAL_HINT),
            ("blood_pressure", "120", "221", "mmHg", "Enter Blood pressure between 10 and 220 mmHg.")
        ]
        for (metric, value, value2, unit, copy) in cases {
            let draft = ["metric": metric, "value": value, "value2": value2 ?? "", "unit": unit,
                         "member": "m", "notes": "resting", "date": "2026-09-08", "time": "08:12", "customName": ""]
            let before = draft
            let error = measurementDraftError(metric, value, value2, unit)
            XCTAssertEqual(error?.message, copy)
            // Even a prior soft acknowledgement cannot bypass a hard/unit/parser refusal.
            for confirmed in [false, true] {
                let decision = measurementSubmitDecision(error, "check", confirmed)
                XCTAssertEqual(decision, .refused)
                if decision == .save {
                    try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: "entry-draft-key", kind: "measurement",
                        familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 0))
                }
                let captured = await queue.snapshot()
                XCTAssertTrue(captured.isEmpty)
                XCTAssertEqual(draft, before)
            }
        }
    }
    func testReceiptMapperShowsTheTypedServerRefusalCopy() {
        let unsupported = #"{"detail":{"code":"measurement_unit_unsupported","metric_type":"blood_glucose","field":"unit","entered_unit":"mmol/L","allowed_units":["mmol/L","mg/dL"]}}"#
        XCTAssertEqual(serverDetail(unsupported), "Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.")
        let hard = #"{"detail":{"code":"measurement_value_out_of_bounds","metric_type":"blood_glucose","field":"value","entered_unit":"mg/dL","allowed_units":["mmol/L","mg/dL"],"min":5.40546,"max":1081.092}}"#
        XCTAssertEqual(serverDetail(hard), "Enter Blood glucose between 5.40546 and 1081.092 mg/dL.")
    }
    func testRegistryDriftAfterCaptureKeepsAReviewReceiptWithTheServerCopy() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        RepoStubURLProtocol.reset()
        defer {
            tokens.clear()
            RepoStubURLProtocol.reset()
            try? FileManager.default.removeItem(at: directory)
        }
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("user-1", "family-1")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        await MainActor.run { OfflineState.shared.markOnline() }
        let refusal = #"{"detail":{"code":"measurement_unit_unsupported","metric_type":"blood_glucose","field":"unit","entered_unit":"mmol/L","allowed_units":["mmol/L","mg/dL"]}}"#
        RepoStubURLProtocol.respond { _ in .init(status: 422, contentType: "application/json", body: refusal) }
        let outcome = try await repo.logMeasurement("family-1", MeasurementCreate(member_id: "m", metric_type: "blood_glucose",
            value: parseNumber("6,2")!, unit: "mmol/L", measured_at: "2026-09-08T08:12:00Z", notes: "resting"))
        XCTAssertEqual(outcome, .CAPTURED)
        let queue = try XCTUnwrap(repo.offlineQueue())
        let deadline = Date().addingTimeInterval(30)
        while await queue.snapshot().first?.failureStatus != 422 {
            if Date() >= deadline { XCTFail("Sender did not settle"); return }
            // A stalled machine can outlast the write's 6 s: it then waits as if offline, for a replay.
            if await MainActor.run(body: { OfflineState.shared.offline }) {
                await MainActor.run { OfflineState.shared.markOnline() }
                await ReplayWorker.drain(repo)
            }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        let captured = await queue.snapshot()
        let receipt = try XCTUnwrap(captured.first)
        XCTAssertFalse(receipt.willReplay)
        XCTAssertEqual(receipt.failureBody.flatMap { serverDetail($0) },
            "Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.")
        let draft = try JSONDecoder().decode(MeasurementCreate.self, from: Data(receipt.bodyJson.utf8))
        XCTAssertEqual(draft.value, 6.2)
        XCTAssertEqual(draft.notes, "resting")
        XCTAssertEqual(draft.measured_at, "2026-09-08T08:12:00Z")
    }
    /// The online-only edit wrapper still refuses before the sheet dismisses.
    func testTypedServerBodiesUseSafeCopyAndKeepTheSubmitForRetry() async {
        var submit = CreateSubmit()
        let key = submit.begin()!
        let error = await runFormWrite(key: key, failure: "Couldn't save.") { _ in
            throw ApiError.http(status: 422, body: #"{"detail":{"code":"measurement_unit_unsupported","metric_type":"blood_glucose","field":"unit","entered_unit":"mmol/L","allowed_units":["mmol/L","mg/dL"]}}"#, contentType: nil, requestId: nil, retryAfterSeconds: nil)
        }
        submit.end(error)
        XCTAssertEqual(submit.error, "Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.")
        XCTAssertEqual(submit.begin(), key)
        submit.end(nil)
        XCTAssertNil(submit.error)
        let hard = ApiError.http(status: 422, body: #"{"detail":{"code":"measurement_value_out_of_bounds","metric_type":"blood_pressure","field":"value2","entered_unit":"kPa","allowed_units":["mmHg","kPa"],"min":1.3,"max":29.3}}"#, contentType: nil, requestId: nil, retryAfterSeconds: nil)
        XCTAssertEqual(friendlyWriteError(hard, "Fallback"), "Enter Blood pressure between 1.3 and 29.3 kPa.")
    }
    func testMeasurementDraftCarriesNotesAndTheOriginalPairAndInstant() throws {
        let body = MeasurementCreate(member_id: "m", metric_type: "blood_pressure", value: 120.5,
            value2: 80.2, unit: "kPa", measured_at: "2026-09-08T08:12:34Z", source: "manual", notes: "resting")
        let decoded = try JSONDecoder().decode(MeasurementCreate.self, from: JSONEncoder().encode(body))
        XCTAssertEqual(decoded.notes, "resting")
        XCTAssertEqual(decoded.value2, 80.2)
        XCTAssertEqual(decoded.measured_at, "2026-09-08T08:12:34Z")
    }
    func testExpandedEditPrefillsRoundTripWithoutExponents() {
        for number in [1e-7, 1e21] {
            let draft = formatDecimalInput(number)
            XCTAssertFalse(draft.contains("e")); XCTAssertFalse(draft.contains("E"))
            XCTAssertEqual(parseNumber(draft), number)
        }
    }
}
