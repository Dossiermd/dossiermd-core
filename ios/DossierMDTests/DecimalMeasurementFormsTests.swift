import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// Real hosted forms + captured HTTP bodies. Android twin: DecimalMeasurementFormsTest.
@MainActor final class DecimalMeasurementFormsTests: XCTestCase {
    private var tokens: TokenStore!
    private var repo: DossierMDRepository!
    private var session: Session!
    private let invalid = ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u{00a0}234", "1\u{202f}234", "1'234",
        "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"]
    private let valid: [(String, Double)] = [("6,2", 6.2), ("6.2", 6.2), (" 6,2 ", 6.2), (",5", 0.5),
        (".5", 0.5), ("6,", 6), ("6.", 6), ("1,234", 1.234)]

    override func setUp() async throws {
        executionTimeAllowance = 600 // many values typed into real fields, on CI machines whose speed varies twofold
        CreateSubmitStore.shared.clearAll()
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        repo = DossierMDRepository(api: api, tokens: tokens)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"synthetic@example.com","display_name":"Alex","country":"GB","unit_system":"metric","disclaimer_acknowledged_at":"2026-10-19T08:05:00Z","onboarding":{}}"#.utf8))
        session = Session(me: me, activeFamilyId: "f1", selfMemberId: "m1", featureFlags: ["voice": true, "lab_extraction": true, "documents": true, "labs": true], role: "owner", flagResolution: .resolved)
        OfflineState.shared.markOnline()
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let body: String
            if path.hasSuffix("/measurements"), request.httpMethod == "POST" {
                body = #"{"id":"r1","member_id":"m1","metric_type":"blood_glucose","value":6.2,"unit":"mmol/L","measured_at":"2026-10-19T08:05:00Z"}"#
            } else if path.hasSuffix("/members") {
                body = #"[{"id":"m1","display_name":"Alex","is_self":true}]"#
            } else if path.hasSuffix("/metric-ranges") {
                body = #"{"id":"range","member_id":"m1","metric_type":"blood_pressure","unit":"mmHg"}"#
            } else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }
    override func tearDown() async throws {
        RepoStubURLProtocol.reset()
        OfflineState.shared.markOnline()
        repo = nil; tokens = nil; session = nil
    }
    private var writes: [RepoStubURLProtocol.Seen] { RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST") }
    private func json(_ seen: RepoStubURLProtocol.Seen) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(seen.body)) as? [String: Any])
    }
    /// Replays the setup from a button, as Settings does: a sheet that is already open in the first
    /// render is presented before the window is on screen, and UIKit drops it.
    private struct SetupMount: View {
        let vm: MainViewModel
        let session: Session
        @State private var open = false
        var body: some View {
            Button("Open setup") { open = true }
            GettingStartedCard(vm: vm, session: session, forceOpen: open,
                members: [MemberDto(id: "m1", display_name: "Alex", is_self: true)], records: [], measurements: [], documents: [])
        }
    }
    private func setupHost(_ metric: String) async throws -> DecimalFormHost<SetupMount> {
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        let host = DecimalFormHost(SetupMount(vm: vm, session: session))
        try await host.activate("Open setup")
        for _ in 0..<3 { try await host.activate("Skip step") }
        try await host.activate(metric)
        return host
    }
    private func assertSaveDisabled<Content: View>(_ host: DecimalFormHost<Content>) async throws {
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Save" && $0.accessibilityTraits.contains(.notEnabled) } }
    }
    private func rangeHost(confirmsRemoval: Bool = true, onDismiss: @escaping () -> Void = {}, onSaved: @escaping () -> Void = {}) -> DecimalFormHost<EditRangeDialog> {
        let range = MetricRangeOut(id: "range", member_id: "m1", metric_type: "blood_pressure", unit: "mmHg",
            low: 0, high: 1000, target: 500, value2_low: 0, value2_high: 1000)
        return DecimalFormHost(EditRangeDialog(repo: repo, familyId: "f1", memberId: "m1", memberName: "Alex",
            metric: "blood_pressure", customMetric: nil, unit: "mmHg", override: range, confirmsRemoval: confirmsRemoval,
            onDismiss: onDismiss, onSaved: onSaved))
    }
    private var rangeWrites: [RepoStubURLProtocol.Seen] { RepoStubURLProtocol.requests(pathSuffix: "/metric-ranges", method: "PUT") }

    private func assertRangeBusy(_ host: DecimalFormHost<EditRangeDialog>, fields: [String]) async throws {
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Saving…" && $0.accessibilityTraits.contains(.notEnabled) } }
        for label in ["Cancel", "Remove my range"] {
            XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.notEnabled) })
        }
        for label in fields { XCTAssertFalse(try host.field(label).isEnabled) }
    }

    private var rangeDeletes: [RepoStubURLProtocol.Seen] { RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "DELETE" } }

    /// The confirmation alert is a UIAlertController that cannot be answered without private UIKit API, so
    /// its copy and the removal body are pinned at the pure level (TwinLogicTests); here the button must
    /// exist, and nothing is sent until it is pressed and confirmed.
    func testRemoveMyRangeIsOfferedAndSendsNothingByItself() async throws {
        let host = rangeHost()
        defer { host.close() }
        try await host.waitFor { host.fields.count >= 5 }
        XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Remove my range" })
        XCTAssertTrue(rangeDeletes.isEmpty)
        XCTAssertTrue(rangeWrites.isEmpty)
    }

    // TWIN: Android MeasurementRangeRetryTest.failedRangeSaveRetainsAllBoundsAndTargetWithDarkLargeControls.
    func testFailedRangeSaveRetainsAllFiveFieldsAndRetriesIdenticalBody() async throws {
        let failure = "Could not save reference range. Your changes are still here. Try again."
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: "{}") }
        var saved = 0, dismissed = 0
        let host = rangeHost(onDismiss: { dismissed += 1 }, onSaved: { saved += 1 })
        defer { host.close() }
        try await host.waitFor { host.fields.count >= 5 }
        let fields = [("Systolic low (mmHg)", "112,5"), ("Systolic high (mmHg)", "132,5"),
            ("Target (optional)", "122,5"), ("Diastolic low (mmHg)", "70,5"), ("Diastolic high (mmHg)", "85,5")]
        for (label, raw) in fields { try await host.paste(raw, into: host.field(label)) }
        try await host.activate("Save")
        try await host.reveal(failure)
        XCTAssertEqual(saved, 0); XCTAssertEqual(dismissed, 0)
        XCTAssertEqual(rangeWrites.count, 1)
        for (label, raw) in fields { XCTAssertEqual(try host.field(label).text, raw) }
        let first = try json(XCTUnwrap(rangeWrites.first))
        XCTAssertEqual(first["member_id"] as? String, "m1")
        XCTAssertEqual(first["metric_type"] as? String, "blood_pressure")
        XCTAssertEqual(first["unit"] as? String, "mmHg")
        for (key, expected) in [("low", 112.5), ("high", 132.5), ("target", 122.5), ("value2_low", 70.5), ("value2_high", 85.5)] {
            XCTAssertEqual((first[key] as? NSNumber)?.doubleValue, expected)
        }

        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json",
            body: #"{"id":"range","member_id":"m1","metric_type":"blood_pressure","unit":"mmHg","low":112.5,"high":132.5,"target":122.5,"value2_low":70.5,"value2_high":85.5}"#, gate: gate) }
        try await host.activate("Save")
        try await host.waitFor { gate.isPending }
        try await assertRangeBusy(host, fields: fields.map { $0.0 })
        XCTAssertEqual(saved, 0); XCTAssertEqual(dismissed, 0)
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == failure })
        XCTAssertEqual(rangeWrites.count, 2)
        XCTAssertEqual(first as NSDictionary, try json(XCTUnwrap(rangeWrites.last)) as NSDictionary)
        for request in rangeWrites { XCTAssertEqual(request.request.url?.path, "/families/f1/metric-ranges") }
        XCTAssertTrue(RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "DELETE" }.isEmpty)
        gate.release()
        try await host.waitFor { saved == 1 }
        XCTAssertEqual(dismissed, 0)
    }

    // TWIN: Android MeasurementRangeRetryTest.failedRangeRemovalRetainsDraftAndRetriesExactOverrideDelete.
    func testFailedRangeRemovalRetainsDraftAndRetriesExactOverrideDelete() async throws {
        let failure = "Could not remove the range. Try again."
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: "{}") }
        var saved = 0, dismissed = 0
        // confirmsRemoval: false runs the function the alert's confirm action calls.
        let host = rangeHost(confirmsRemoval: false, onDismiss: { dismissed += 1 }, onSaved: { saved += 1 })
        defer { host.close() }
        try await host.waitFor { host.fields.count >= 5 }
        let labels = ["Systolic low (mmHg)", "Systolic high (mmHg)", "Target (optional)", "Diastolic low (mmHg)", "Diastolic high (mmHg)"]
        try await host.activate("Remove my range")
        try await host.reveal(failure)
        XCTAssertEqual(saved, 0); XCTAssertEqual(dismissed, 0)
        XCTAssertEqual(host.fields.count, 5)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/metric-ranges/range", method: "DELETE").count, 1)

        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RepoStubURLProtocol.respond { _ in .init(status: 204, contentType: nil, body: "", gate: gate) }
        try await host.activate("Remove my range")
        try await host.waitFor { gate.isPending }
        try await assertRangeBusy(host, fields: labels)
        XCTAssertEqual(saved, 0); XCTAssertEqual(dismissed, 0)
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == failure })
        let deletes = RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "DELETE" }
        XCTAssertEqual(deletes.count, 2)
        for request in deletes { XCTAssertEqual(request.request.url?.path, "/families/f1/metric-ranges/range") }
        XCTAssertTrue(rangeWrites.isEmpty)
        gate.release()
        try await host.waitFor { saved == 1 }
        XCTAssertEqual(dismissed, 0)
    }

    // DECIMAL_FORM_CASE D01.value
    // DECIMAL_FORM_CASE D01.value2
    func testCommaAndDotReachTheRealSave() async throws {
        for (raw, expected) in valid {
            var saved: MeasurementCreate?
            let host = DecimalFormHost(AddMeasurementDialog(memberId: "m1", onDismiss: {}, onSave: { saved = $0 },
                lockedMetric: "blood_glucose", initialCapturedAt: Date(timeIntervalSince1970: 1792397100)))
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Value" || $0.placeholder == "Tap to enter" } }
            let field = try XCTUnwrap(host.fields.first { $0.placeholder == "Tap to enter" })
            try await host.paste(raw, into: field)
            try await host.activate("Save")
            try await host.waitFor { saved != nil || host.accessibleObjects.contains { $0.accessibilityLabel == "Save anyway" } }
            if saved == nil, host.accessibleObjects.contains(where: { $0.accessibilityLabel == "Save anyway" }) { try await host.activate("Save anyway") }
            try await host.waitFor { saved != nil }
            XCTAssertEqual(saved?.value, expected); XCTAssertEqual(saved?.unit, "mmol/L"); XCTAssertEqual(saved?.member_id, "m1")
            host.close()
        }
    }

    func testMalformedNonblankBlocksTheRealSave() async throws {
        var writes = 0
        let host = DecimalFormHost(AddMeasurementDialog(memberId: "m1", onDismiss: {}, onSave: { _ in writes += 1 }, lockedMetric: "blood_pressure"))
        defer { host.close() }
        try await host.waitFor { host.fields.filter { $0.placeholder == "Tap to enter" }.count == 2 }
        let fields = host.fields.filter { $0.placeholder == "Tap to enter" }
        try await host.paste("120,5", into: fields[0])
        for raw in invalid.filter({ $0 != "−6" && $0 != "1E-7" }) { // Built-in fields retain their pre-existing negative-edit refusal.
            try await host.paste(raw, into: fields[1])
            XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Save" && $0.accessibilityTraits.contains(.notEnabled) })
            XCTAssertEqual(writes, 0); XCTAssertEqual(fields[1].text, raw)
        }
        try await host.paste("80,5", into: fields[1]); try await host.activate("Save")
        try await host.waitFor { writes == 1 }
    }

    // DECIMAL_FORM_CASE D02.low
    // DECIMAL_FORM_CASE D02.high
    // DECIMAL_FORM_CASE D02.target
    // DECIMAL_FORM_CASE D02.v2Low
    // DECIMAL_FORM_CASE D02.v2High
    func testRangeCommaAndDotReachTheRealSave() async throws {
        let range = MetricRangeOut(id: "range", member_id: "m1", metric_type: "blood_pressure", unit: "mmHg",
            low: 100, high: 130, target: 115, value2_low: 65, value2_high: 85)
        let host = DecimalFormHost(EditRangeDialog(repo: repo, familyId: "f1", memberId: "m1", memberName: "Alex",
            metric: "blood_pressure", customMetric: nil, unit: "mmHg", override: range, onDismiss: {}, onSaved: {}))
        defer { host.close() }
        try await host.waitFor { host.fields.count >= 5 }
        // Visible full-width grouping is guarded separately by tests/test_decimal_hint_layout.py;
        // these spoken-description assertions alone cannot detect duplicated or missing visual hints.
        for field in host.fields { XCTAssertEqual(field.accessibilityHint, DECIMAL_HINT) }
        for (label, raw) in [("Systolic low (mmHg)", "104,2"), ("Systolic high (mmHg)", "126,2"),
                             ("Diastolic low (mmHg)", "64,2"), ("Diastolic high (mmHg)", "86,2"), ("Target (optional)", "115,2")] {
            try await host.paste(raw, into: host.field(label))
        }
        try await host.activate("Save")
        try await host.waitFor { !RepoStubURLProtocol.requests(pathSuffix: "/metric-ranges", method: "PUT").isEmpty }
        let body = try json(XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/metric-ranges", method: "PUT").last))
        for (key, expected) in [("low", 104.2), ("high", 126.2), ("target", 115.2), ("value2_low", 64.2), ("value2_high", 86.2)] {
            XCTAssertEqual((body[key] as? NSNumber)?.doubleValue, expected)
        }
    }

    func testEveryRangeFieldRejectsMalformedDraftThenSavesCorrectionAndBlank() async throws {
        let fields = [("Systolic low (mmHg)", "low"), ("Systolic high (mmHg)", "high"),
            ("Target (optional)", "target"), ("Diastolic low (mmHg)", "value2_low"), ("Diastolic high (mmHg)", "value2_high")]
        for (label, key) in fields {
            let host = rangeHost()
            defer { host.close() }
            try await host.waitFor { host.fields.count >= 5 }
            let field = try host.field(label)
            let before = rangeWrites.count
            for raw in invalid {
                try await host.paste(raw, into: field)
                try await assertSaveDisabled(host)
                XCTAssertEqual(field.text, raw)
                XCTAssertEqual(rangeWrites.count, before)
            }
            for (raw, expected) in valid {
                try await host.paste(raw, into: field)
                let count = rangeWrites.count
                try await host.activate("Save")
                try await host.waitFor { self.rangeWrites.count == count + 1 && host.accessibleObjects.contains { $0.accessibilityLabel == "Save" && !$0.accessibilityTraits.contains(.notEnabled) } }
                let body = try json(XCTUnwrap(rangeWrites.last))
                XCTAssertEqual((body[key] as? NSNumber)?.doubleValue, expected)
                for (other, value) in [("low", 0.0), ("high", 1000.0), ("target", 500.0), ("value2_low", 0.0), ("value2_high", 1000.0)] where other != key {
                    XCTAssertEqual((body[other] as? NSNumber)?.doubleValue, value)
                }
            }
            try await host.paste("", into: field)
            let count = rangeWrites.count
            try await host.activate("Save")
            try await host.waitFor { self.rangeWrites.count == count + 1 }
            let body = try json(XCTUnwrap(rangeWrites.last))
            XCTAssertTrue(body[key] == nil || body[key] is NSNull, "Blank \(key) must clear only that optional bound")
            for (other, value) in [("low", 0.0), ("high", 1000.0), ("target", 500.0), ("value2_low", 0.0), ("value2_high", 1000.0)] where other != key {
                XCTAssertEqual((body[other] as? NSNumber)?.doubleValue, value)
            }
            host.close()
        }
    }

    func testRangeInversionsRefuseAndEqualBoundariesSave() async throws {
        for (low, high) in [("Systolic low (mmHg)", "Systolic high (mmHg)"), ("Diastolic low (mmHg)", "Diastolic high (mmHg)")] {
            let host = rangeHost()
            defer { host.close() }
            try await host.waitFor { host.fields.count >= 5 }
            let before = rangeWrites.count
            try await host.paste("6,2", into: host.field(low))
            try await host.paste("6,1", into: host.field(high))
            try await assertSaveDisabled(host)
            XCTAssertEqual(rangeWrites.count, before)
            XCTAssertEqual(try host.field(low).text, "6,2")
            try await host.paste("6,2", into: host.field(high))
            try await host.activate("Save")
            try await host.waitFor { self.rangeWrites.count == before + 1 }
            let body = try json(XCTUnwrap(rangeWrites.last))
            let keys = low.hasPrefix("Systolic") ? ["low", "high"] : ["value2_low", "value2_high"]
            for key in keys { XCTAssertEqual((body[key] as? NSNumber)?.doubleValue, 6.2) }
            host.close()
        }
    }

    // DECIMAL_FORM_CASE D03.value
    // DECIMAL_FORM_CASE D03.value2
    // Setup has no numeric prefill: a newly mounted form is blank.
    func testSetupCommaAndDotReachTheRealSave() async throws {
        for (raw, expected) in valid {
            let host = try await setupHost("Blood glucose")
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Value (mmol/L)" } }
            let field = try host.field("Value (mmol/L)")
            XCTAssertEqual(field.text, "")
            try await assertSaveDisabled(host)
            let before = writes.count
            try await host.paste(raw, into: field)
            try await host.activate("Save")
            try await host.waitFor { self.writes.count == before + 1 }
            let body = try json(XCTUnwrap(writes.last))
            XCTAssertEqual((body["value"] as? NSNumber)?.doubleValue, expected)
            XCTAssertEqual(body["unit"] as? String, "mmol/L")
            XCTAssertEqual(body["member_id"] as? String, "m1")
            host.close()
        }
    }

    func testSetupEachPairedFieldRejectsMalformedAndBlankThenSavesCorrection() async throws {
        for label in ["Systolic (mmHg)", "Diastolic (mmHg)"] {
            let host = try await setupHost("Blood pressure")
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == label } }
            try await host.paste("120,5", into: host.field("Systolic (mmHg)"))
            try await host.paste("80,5", into: host.field("Diastolic (mmHg)"))
            let field = try host.field(label)
            let before = writes.count
            for raw in invalid + [""] {
                try await host.paste(raw, into: field)
                try await assertSaveDisabled(host)
                XCTAssertEqual(writes.count, before)
                XCTAssertEqual(field.text, raw)
                let other = label.hasPrefix("Systolic") ? "Diastolic (mmHg)" : "Systolic (mmHg)"
                XCTAssertEqual(try host.field(other).text, label.hasPrefix("Systolic") ? "80,5" : "120,5")
            }
            try await host.paste(label.hasPrefix("Systolic") ? "120,5" : "80,5", into: field)
            try await host.activate("Save")
            try await host.waitFor { self.writes.count == before + 1 }
            let body = try json(XCTUnwrap(writes.last))
            XCTAssertEqual((body["value"] as? NSNumber)?.doubleValue, 120.5)
            XCTAssertEqual((body["value2"] as? NSNumber)?.doubleValue, 80.5)
            XCTAssertEqual(body["unit"] as? String, "mmHg")
            host.close()
        }
    }

    func testSetupWeightHardBoundsRefuseThenInclusiveEndpointsSave() async throws {
        for (raw, expected) in [("0,2", 0.2), ("650", 650.0)] {
            let host = try await setupHost("Weight")
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Value (kg)" } }
            let field = try host.field("Value (kg)")
            let before = writes.count
            for refused in invalid + ["", "0,199", "650,001", "999"] {
                try await host.paste(refused, into: field)
                try await assertSaveDisabled(host)
                XCTAssertEqual(writes.count, before)
                XCTAssertEqual(field.text, refused)
            }
            try await host.paste(raw, into: field)
            try await host.activate("Save")
            try await host.waitFor { self.writes.count == before + 1 }
            let body = try json(XCTUnwrap(writes.last))
            XCTAssertEqual((body["value"] as? NSNumber)?.doubleValue, expected)
            XCTAssertEqual(body["unit"] as? String, "kg")
            host.close()
        }
    }

    func testSetupPairedHardBoundsRefuseThenInclusiveEndpointsSave() async throws {
        for (systolic, diastolic) in [("30", "10"), ("320", "220")] {
            let host = try await setupHost("Blood pressure")
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Systolic (mmHg)" } }
            let before = writes.count
            try await host.paste("120", into: host.field("Systolic (mmHg)"))
            try await host.paste("80", into: host.field("Diastolic (mmHg)"))
            for (label, invalidValues, correction) in [("Systolic (mmHg)", ["29,999", "320,001"], "120"),
                ("Diastolic (mmHg)", ["9,999", "220,001"], "80")] {
                for raw in invalidValues {
                    try await host.paste(raw, into: host.field(label))
                    try await assertSaveDisabled(host)
                    XCTAssertEqual(writes.count, before)
                    XCTAssertEqual(try host.field(label).text, raw)
                }
                try await host.paste(correction, into: host.field(label))
            }
            try await host.paste(systolic, into: host.field("Systolic (mmHg)"))
            try await host.paste(diastolic, into: host.field("Diastolic (mmHg)"))
            try await host.activate("Save")
            try await host.waitFor { self.writes.count == before + 1 }
            let body = try json(XCTUnwrap(writes.last))
            XCTAssertEqual((body["value"] as? NSNumber)?.doubleValue, Double(systolic))
            XCTAssertEqual((body["value2"] as? NSNumber)?.doubleValue, Double(diastolic))
            host.close()
        }
    }

    func testFailedSetupSaveRetainsTheCommaDraftForRetry() async throws {
        var attempts = 0
        RepoStubURLProtocol.respond { request in
            if request.url!.path.hasSuffix("/measurements"), request.httpMethod == "POST" {
                attempts += 1
                return .init(status: attempts == 1 ? 503 : 200, contentType: "application/json",
                    body: attempts == 1 ? "{}" : #"{"id":"r","member_id":"m1","metric_type":"blood_glucose","value":6.2,"unit":"mmol/L","measured_at":"2026-10-19T08:05:00Z"}"#)
            }
            return .init(status: 200, contentType: "application/json", body: "[]")
        }
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        let host = DecimalFormHost(SetupMount(vm: vm, session: session))
        defer { host.close() }
        try await host.activate("Open setup")
        for _ in 0..<3 { try await host.activate("Skip step") }
        try await host.activate("Blood glucose")
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Value (mmol/L)" } }
        try await host.paste("6,2", into: host.field("Value (mmol/L)"))
        try await host.activate("Save")
        // A 503 may still have saved the reading, so the form keeps it as sent and offers Retry, not a second Save.
        try await host.waitFor { self.writes.count == 1 && host.accessibleObjects.contains { $0.accessibilityLabel == "Retry" } }
        XCTAssertEqual(try host.field("Value (mmol/L)").text, "6,2")
        try await assertSaveDisabled(host)
        try await host.activate("Retry")
        try await host.waitFor { self.writes.count == 2 }
        let keys = writes.map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }
        XCTAssertNotNil(keys[0])
        XCTAssertEqual(keys[0], keys[1])
        let body = try json(XCTUnwrap(writes.last))
        XCTAssertEqual((body["value"] as? NSNumber)?.doubleValue, 6.2)
    }

    func testPrefillRoundTripsWithoutExponent() async throws {
        var saved: MeasurementCreate?
        let reading = MeasurementOut(id: "r", member_id: "m1", metric_type: "other", unit: "trace", measured_at: "2026-10-19T08:05:00Z", value: 1e-7, custom_metric: "Synthetic")
        let host = DecimalFormHost(AddMeasurementDialog(memberId: "m1", onDismiss: {}, onSave: { saved = $0 }, editing: reading))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.text == "0.0000001" } }
        try await host.activate("Save")
        try await host.waitFor { saved != nil }
        XCTAssertEqual(saved?.value, 1e-7)
    }

    func testBlankKeepsExistingMeaning() async throws {
        var saved = false
        let host = DecimalFormHost(AddMeasurementDialog(memberId: "m1", onDismiss: {}, onSave: { _ in saved = true }, lockedMetric: "blood_glucose"))
        defer { host.close() }
        try await host.waitFor { !host.fields.isEmpty }
        XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Save" && $0.accessibilityTraits.contains(.notEnabled) })
        XCTAssertFalse(saved)
    }
    // DECIMAL_FORM_CASE D04.value
    // D04.value2 is numeric extraction data on iOS, without an editable field.
    func testOCRMalformedNonblankBlocksTheWholeApproval() async throws {
        let doc = #"{"id":"doc","member_id":"m1","filename":"Synthetic.txt","content_type":"text/plain","document_type":"lab","document_date":"2026-10-16","parse_status":"parsed","scan_status":"clean","exclude_from_processing":false,"extracted_count":2}"#
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let body: String
            if path.hasSuffix("/documents") { body = "[\(doc)]" }
            else if path.hasSuffix("/documents/doc") { body = doc }
            else if path.hasSuffix("/lab-panels") { body = "[]" }
            else if path.hasSuffix("/lab-catalog") { body = #"{"panels":[],"analytes":[]}"# }
            else if path.hasSuffix("/lab-extract") { body = #"{"member_id":"m1","candidates":[]}"# }
            else if path.hasSuffix("/extract") { body = #"{"member_id":"m1","text_preview":"","candidates":[{"metric_type":"blood_glucose","value":6.2,"unit":"mmol/L","label":"Glucose","context":"Glucose"},{"metric_type":"blood_pressure","value":120.5,"value2":80.5,"unit":"mmHg","label":"BP","context":"BP"}]}"# }
            else if path.hasSuffix("/measurements"), request.httpMethod == "POST" { body = #"{"id":"r","member_id":"m1","metric_type":"blood_glucose","value":6.2,"unit":"mmol/L","measured_at":"2026-10-19T08:05:00Z"}"# }
            else { body = "{}" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let host = DecimalFormHost(ParseDocumentScreen(repo: repo, session: session, currentSession: { self.session }))
        defer { host.close() }
        try await host.waitFor { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Synthetic.txt") && $0.accessibilityTraits.contains(.button) } }
        let label = try XCTUnwrap(host.accessibleObjects.first { ($0.accessibilityLabel ?? "").contains("Synthetic.txt") && $0.accessibilityTraits.contains(.button) }?.accessibilityLabel)
        try await host.activate(label)
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Value" } }
        let field = try host.field("Value")
        for raw in invalid {
            try await host.paste(raw, into: field)
            XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Import 2 reading(s)" && $0.accessibilityTraits.contains(.notEnabled) })
            XCTAssertTrue(writes.isEmpty)
        }
        try await host.paste("6,2", into: field)
        try await host.activate("Import 2 reading(s)")
        try await host.waitFor { self.writes.count == 2 }
        let bodies = try writes.map { try json($0) }
        XCTAssertEqual((bodies[0]["value"] as? NSNumber)?.doubleValue, 6.2)
        XCTAssertEqual((bodies[1]["value2"] as? NSNumber)?.doubleValue, 80.5)
        // Each saved reading names the document it was read from.
        XCTAssertEqual(bodies.map { $0["document_id"] as? String }, ["doc", "doc"])
    }

    /// Quantity-only save: changing kcal as well would hide stale nutrient scaling. Android/web twins exercise the same correction.
    func testVoiceQuantityOnlyCorrectionScalesNutrientsInTheRealSave() async throws {
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let body: String
            if path.hasSuffix("/members") { body = #"[{"id":"m1","display_name":"Alex","is_self":true}]"# }
            else if path.hasSuffix("/voice-intent") {
                body = #"{"kind":"food","confidence":0.9,"transcript":"Synthetic entry","summary":"Synthetic entry","member_id":"m1","member_name":"Alex","food_items":[{"name":"Synthetic food","quantity":1,"serving_unit":"serving","nutrients":{"calories":100,"protein_g":10}}]}"#
            } else if path.hasSuffix("/apply-batch") { body = #"{"results":[{"kind":"food","summary":"Saved","resource":"nutrition","created_id":"food","created_ids":["food"]}]}"# }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let host = DecimalFormHost(VoiceAssistant(repo: repo, session: session))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Or type what to log" } }
        try await host.paste("Synthetic entry", into: host.field("Or type what to log"))
        try await host.activate("Parse")
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Qty" } }
        try await host.paste("1e3", into: host.field("Qty"))
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Confirm & log" && $0.accessibilityTraits.contains(.notEnabled) } }
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/apply-batch").isEmpty)
        XCTAssertEqual(try host.field("Qty").text, "1e3")
        try await host.paste("2,5", into: host.field("Qty"))
        try await host.waitFor { (try? host.field("kcal").text) == "250" }
        try await host.activate("Confirm & log")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/apply-batch").count == 1 }
        let body = try json(XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/apply-batch").last))
        let actions = try XCTUnwrap(body["actions"] as? [[String: Any]])
        let items = try XCTUnwrap(actions[0]["food_items"] as? [[String: Any]])
        let nutrients = try XCTUnwrap(items[0]["nutrients"] as? [String: Any])
        XCTAssertEqual((items[0]["quantity"] as? NSNumber)?.doubleValue, 2.5)
        XCTAssertEqual((nutrients["calories"] as? NSNumber)?.doubleValue, 250)
        XCTAssertEqual((nutrients["protein_g"] as? NSNumber)?.doubleValue, 25)
    }

    // DECIMAL_FORM_CASE D05.value
    // DECIMAL_FORM_CASE D05.value2
    // DECIMAL_FORM_CASE D05.water
    // DECIMAL_FORM_CASE D05.doseAmount
    // DECIMAL_FORM_CASE D05.quantity
    // DECIMAL_FORM_CASE D05.kcal
    // DECIMAL_FORM_CASE D05.distance
    // DECIMAL_FORM_CASE D26.voiceHours
    // DECIMAL_FORM_CASE D26.voiceMinutes
    func testVoiceMalformedNonblankBlocksTheRealSave() async throws {
        let forms: [(String, [(String, String)])] = [
            ("measurement", [("Systolic", "120,5"), ("Diastolic", "80,5")]),
            ("sleep", [("Hours", "6,2"), ("Minutes", "6,2")]),
            ("water", [("Amount (ml)", "6,2")]), ("dose", [("Amount", "6,2")]),
            ("food", [("Qty", "6,2"), ("kcal", "6,2")]), ("exercise", [("Distance (km)", "6,2")])]
        let cases = forms.flatMap { kind, fields in
            (kind == "measurement" ? Array(valid.prefix(2)) : valid).map { (kind, fields, $0) }
        }
        for (kind, fields, variant) in cases {
            RepoStubURLProtocol.respond { request in
                let path = request.url!.path
                let body: String
                if path.hasSuffix("/members") { body = #"[{"id":"m1","display_name":"Alex","is_self":true}]"# }
                else if path.hasSuffix("/voice-intent") {
                    body = """
                    {"kind":"\(kind)","confidence":0.9,"transcript":"Synthetic entry","summary":"Synthetic entry","member_id":"m1","member_name":"Alex","metric_type":"blood_pressure","value":120.5,"value2":80.5,"unit":"mmHg","dose_name":"Synthetic dose","duration_min":30,"activity_type":"walking","food_items":[{"name":"Synthetic food","quantity":1,"serving_unit":"serving","nutrients":{"calories":100}}]}
                    """
                } else if path.hasSuffix("/apply-batch") { body = #"{"results":[{"kind":"food","summary":"Saved","resource":"nutrition","created_id":"food","created_ids":["food"]}]}"# }
                else { body = "[]" }
                return .init(status: 200, contentType: "application/json", body: body)
            }
            let host = DecimalFormHost(VoiceAssistant(repo: repo, session: session))
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.placeholder == "Or type what to log" } }
            try await host.paste("Synthetic entry", into: host.field("Or type what to log"))
            try await host.activate("Parse")
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == fields[0].0 } }
            let before = RepoStubURLProtocol.requests(pathSuffix: "/apply-batch").count
            for (label, comma) in fields {
                let value = kind == "measurement" ? (variant.0 == "6,2" ? comma : comma.replacingOccurrences(of: ",", with: ".")) : variant.0
                let field = try host.field(label)
                for raw in (variant.0 == "6,2" ? invalid : []) {
                    try await host.paste(raw, into: field)
                    XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Confirm & log" && $0.accessibilityTraits.contains(.notEnabled) })
                    XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/apply-batch").count, before)
                }
                try await host.paste(value, into: field)
            }
            try await host.activate("Confirm & log")
            try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/apply-batch").count == before + 1 }
            let body = try json(XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/apply-batch").last))
            let actions = try XCTUnwrap(body["actions"] as? [[String: Any]])
            switch kind {
            case "measurement":
                XCTAssertEqual((actions[0]["value"] as? NSNumber)?.doubleValue, 120.5)
                XCTAssertEqual((actions[0]["value2"] as? NSNumber)?.doubleValue, 80.5)
            case "sleep": XCTAssertEqual((actions[0]["duration_min"] as? NSNumber)?.intValue, Int((variant.1 * 61).rounded()))
            case "water": XCTAssertEqual((actions[0]["value"] as? NSNumber)?.doubleValue, variant.1)
            case "dose": XCTAssertEqual((actions[0]["dose_amount"] as? NSNumber)?.doubleValue, variant.1)
            case "exercise": XCTAssertEqual((actions[0]["distance_m"] as? NSNumber)?.doubleValue, variant.1 * 1000)
            default:
                let food = try XCTUnwrap((actions[0]["food_items"] as? [[String: Any]])?.first)
                XCTAssertEqual((food["quantity"] as? NSNumber)?.doubleValue, variant.1)
                XCTAssertEqual(((food["nutrients"] as? [String: Any])?["calories"] as? NSNumber)?.doubleValue, variant.1)
            }
            host.close()
        }
    }

}
