import CryptoKit
import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

@MainActor final class DecimalWorkoutFormsTests: XCTestCase {
    private var repo: DossierMDRepository!
    private var tokens: TokenStore!
    private var vault: OfflineVault!
    private var directory: URL!
    override func setUp() async throws {
        executionTimeAllowance = 600 // many values typed into real fields, on CI machines whose speed varies twofold
        RepoStubURLProtocol.reset(); tokens = TokenStore(); tokens.clear()
        try tokens.save(TokenPair(access_token: "synthetic-access", refresh_token: "synthetic-refresh"))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        vault = OfflineVault(baseDir: directory) { key }; vault.setActiveScope("u1", "f1")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        // The signed-in login the app publishes; a save captured for nobody is refused.
        repo.sessionUserId = "u1"
        RepoStubURLProtocol.respond { request in
            let body = request.httpMethod == "POST" ? #"{"id":"w","member_id":"m1","performed_on":"2026-10-01","activity_type":"running","exercises":[]}"# : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }
    override func tearDown() async throws {
        vault.wipeAll(); tokens.clear(); WorkoutDraftStore.clear(); RepoStubURLProtocol.reset()
        OfflineState.shared.markOnline(); try? FileManager.default.removeItem(at: directory)
    }
    // DECIMAL_FORM_CASE D26.sessionDuration
    // DECIMAL_FORM_CASE D26.setDuration
    func testSessionDurationOversizedOnline() async throws { try await duration(set: false, offline: false) }
    func testSetDurationOversizedOnline() async throws { try await duration(set: true, offline: false) }
    func testSessionDurationOversizedOffline() async throws { try await duration(set: false, offline: true) }
    func testSetDurationOversizedOffline() async throws { try await duration(set: true, offline: true) }
    private func duration(set: Bool, offline: Bool) async throws {
        if offline { OfflineState.shared.markOffline(nil) } else { OfflineState.shared.markOnline() }
        let label = set ? "mm:ss" : "Duration (mm:ss or minutes, optional)"
        let draft = WorkoutDraftData(familyId: "f1", memberId: "m1", day: "2026-10-01", activity: "running", durationInput: "1",
            exercises: [WorkoutDraftExercise(name: "Synthetic run", measurementType: "distance_duration", sets: [WorkoutDraftSet(distanceKm: "1", duration: "1")])], submissionKey: "decimal-duration-capture")
        var saved = 0
        let host = DecimalFormHost(AddWorkoutDialog(repo: repo, familyId: "f1", memberId: "m1", day: draft.day, existing: nil, priorSessions: [], initialDraft: draft, onDismiss: {}, onSaved: { saved += 1 }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == label || $0.placeholder == label } }
        try await host.paste("6,2", into: host.field(label))
        for raw in ["35791394.2", "35791394,2", "2147483647:00", "596523:14:08", "9223372036854775807:00", "0:9223372036854775807", String(repeating: "9", count: 308) + ".5", String(repeating: "9", count: 308) + ",5", String(repeating: "9", count: 308) + ":00"] {
            try await host.paste(raw, into: host.field(label))
            try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Log" && $0.accessibilityTraits.contains(.notEnabled) } }
            XCTAssertTrue(try host.field(label).accessibilityHint?.contains(set ? "Enter a valid duration" : "Enter minutes") == true)
            XCTAssertEqual(saved, 0)
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/workout-sessions", method: "POST").isEmpty)
            let queued = await repo.offlineQueue()!.snapshot(); XCTAssertTrue(queued.isEmpty)
        }
        try await host.paste("2:29", into: host.field(label)); try await host.activate("Log")
        if !offline { try await host.activate("Done") }
        try await host.waitFor { saved == 1 }
        let data: Data
        if offline {
            let queued = await repo.offlineQueue()!.snapshot(); XCTAssertEqual(queued.count, 1)
            data = Data(try XCTUnwrap(queued.first).bodyJson.utf8)
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/workout-sessions", method: "POST").isEmpty)
        } else {
            let requests = RepoStubURLProtocol.requests(pathSuffix: "/workout-sessions", method: "POST")
            XCTAssertEqual(requests.count, 1); data = try XCTUnwrap(requests.first?.body)
        }
        let body = try JSONDecoder().decode(WorkoutSessionCreate.self, from: data)
        if set { XCTAssertEqual(body.exercises[0].sets[0].duration_seconds, 149) }
        else { XCTAssertEqual(body.duration_min, 149.0 / 60.0) }
    }

    // DECIMAL_FORM_CASE D25.weight
    // DECIMAL_FORM_CASE D25.distance
    // DECIMAL_FORM_CASE D25.rpe
    func testDecimalSetsRetainRawTextThroughDraftResumeAndOfflineSave() async throws { try await decimalSets(live: false) }
    func testImperialLiveDraftKeepsConversionAndRawText() async throws { try await decimalSets(live: true) }
    func testDecimalSetsDotReachTheRealSave() async throws { try await decimalSets(live: false, raw: "6.2", expected: 6.2) }
    func testDecimalSetsOuterWhitespaceReachTheRealSave() async throws { try await decimalSets(live: false, raw: " 6,2 ", expected: 6.2) }
    func testDecimalSetsLeadingCommaReachTheRealSave() async throws { try await decimalSets(live: false, raw: ",5", expected: 0.5) }
    func testDecimalSetsLeadingDotReachTheRealSave() async throws { try await decimalSets(live: false, raw: ".5", expected: 0.5) }
    func testDecimalSetsTrailingCommaReachTheRealSave() async throws { try await decimalSets(live: false, raw: "6,", expected: 6) }
    func testDecimalSetsTrailingDotReachTheRealSave() async throws { try await decimalSets(live: false, raw: "6.", expected: 6) }
    func testDecimalSetsSingleSeparatorReachTheRealSave() async throws { try await decimalSets(live: false, raw: "1,234", expected: 1.234) }
    func testTinyCommaDistanceRetainsRawTextThroughSiblingEdits() async throws { try await decimalSets(live: false, raw: "0,0021", expected: 0.0021) }
    private func decimalSets(live: Bool, raw: String = "6,2", expected: Double = 6.2) async throws {
        let previousSystem = UnitSystemPrefs.system
        UnitSystemPrefs.system = live ? "imperial" : "metric"
        defer { UnitSystemPrefs.system = previousSystem }
        OfflineState.shared.markOffline(nil)
        let draft = WorkoutDraftData(familyId: "f1", memberId: "m1", day: "2026-10-01", live: live, startedAtMs: Int64(Date().timeIntervalSince1970 * 1000) - 60000, exercises: [
            WorkoutDraftExercise(name: "Synthetic lift", restSeconds: "60", sets: [WorkoutDraftSet(completed: true, weight: "0.0000001", reps: "6", rpe: "2", rir: "2")]),
            WorkoutDraftExercise(name: "Synthetic run", measurementType: "distance_duration", sets: [WorkoutDraftSet(completed: true, distanceKm: "0.0000001", duration: "2:29")])], submissionKey: "decimal-fields-capture")
        var saved = 0
        let weightLabel = live ? "lb" : "kg"
        let host = DecimalFormHost(AddWorkoutDialog(repo: repo, familyId: "f1", memberId: "m1", day: draft.day, existing: nil, priorSessions: [], live: live, initialDraft: draft, onDismiss: {}, onSaved: { saved += 1 }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == weightLabel } }
        XCTAssertEqual(try host.field(weightLabel).text, "0.0000001")
        XCTAssertEqual(try host.field("km").text, "0.0000001")
        // The lift's effort controls share the existing expansion, not a test-only setter.
        let options = try XCTUnwrap(host.accessibleObjects.first { $0.accessibilityLabel == "More options for set 1" })
        XCTAssertTrue(options.accessibilityActivate())
        // Visible full-width grouping is guarded separately by tests/test_decimal_hint_layout.py;
        // these spoken-description assertions alone cannot detect duplicated or missing visual hints.
        for label in [weightLabel, "km", "RPE"] {
            try await host.waitFor { (try? host.field(label).accessibilityHint) == DECIMAL_HINT }
            for bad in ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u{00a0}234", "1\u{202f}234", "1'234", "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"] {
                try await host.paste(bad, into: host.field(label))
                try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == (live ? "Finish" : "Log") && $0.accessibilityTraits.contains(.notEnabled) } }
                XCTAssertTrue(try host.field(label).accessibilityHint?.contains(DECIMAL_HINT) == true)
                let queue = await repo.offlineQueue()!.snapshot(); XCTAssertTrue(queue.isEmpty)
            }
            try await host.paste("6,", into: host.field(label)); try await host.paste(raw, into: host.field(label))
        }
        XCTAssertEqual(try host.field("km").text, raw)
        try await host.activate(live ? "Finish" : "Log"); try await host.waitFor { saved == 1 }
        let queue = await repo.offlineQueue()!.snapshot(); XCTAssertEqual(queue.count, 1)
        let body = try JSONDecoder().decode(WorkoutSessionCreate.self, from: Data(XCTUnwrap(queue.first).bodyJson.utf8))
        XCTAssertEqual(body.exercises[0].sets[0].weight, live ? (expected * 0.45359237 * 1000).rounded() / 1000 : expected); XCTAssertEqual(body.exercises[0].sets[0].rpe, expected)
        XCTAssertEqual(body.exercises[1].sets[0].distance_m, expected * 1000)
        XCTAssertEqual(body.exercises[0].sets[0].reps, 6); XCTAssertEqual(body.exercises[0].rest_seconds, 60)
    }

    func testSaveAsRoutineRefusesInvalidNumbers() async throws { try await routineGate(replace: false) }
    func testUpdateStartedRoutineRefusesInvalidNumbers() async throws { try await routineGate(replace: true) }
    private func routineGate(replace: Bool) async throws {
        OfflineState.shared.markOnline()
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: #"{"id":"new","name":"Routine","exercises":[]}"#) }
        let routine = try JSONDecoder().decode(RoutineOut.self, from: Data(#"{"id":"old","name":"Routine","exercises":[]}"#.utf8))
        let draft = WorkoutDraftData(familyId: "f1", memberId: "m1", day: "2026-10-01", title: "Routine", exercises: [
            WorkoutDraftExercise(name: "Synthetic lift", sets: [WorkoutDraftSet(weight: "20", reps: "6")]),
            WorkoutDraftExercise(name: "Synthetic run", measurementType: "distance_duration", sets: [WorkoutDraftSet(distanceKm: "1", duration: "1")])])
        let host = DecimalFormHost(AddWorkoutDialog(repo: repo, familyId: "f1", memberId: "m1", day: draft.day, existing: nil, priorSessions: [], initialDraft: draft, startedFromRoutine: replace ? routine : nil, onDismiss: {}, onSaved: {}))
        defer { host.close() }
        let action = replace ? "Update routine “Routine”" : "Save as routine"
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "kg" } }
        for (label, bad, correction) in [("kg", "1e3", "6,2"), ("mm:ss", "2147483647:00", "2:29")] {
            try await host.paste(bad, into: host.field(label))
            try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == action && $0.accessibilityTraits.contains(.notEnabled) } }
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/workout-routines", method: "POST").isEmpty)
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/workout-routines/old", method: "DELETE").isEmpty)
            try await host.paste(correction, into: host.field(label))
        }
        try await host.activate(action)
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/workout-routines", method: "POST").count == 1 }
        let body = try JSONDecoder().decode(RoutineCreate.self, from: XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/workout-routines", method: "POST").first?.body))
        XCTAssertEqual(body.exercises[0].sets[0].weight, 6.2); XCTAssertEqual(body.exercises[1].sets[0].duration_seconds, 149)
    }
    func testGhostDistanceAdoptionKeepsTinyStoredPrecisionInTheRealSave() async throws {
        OfflineState.shared.markOffline(nil)
        let previous = try JSONDecoder().decode(WorkoutSessionOut.self, from: Data(#"{"id":"prior","member_id":"m1","performed_on":"2026-09-30","activity_type":"running","exercises":[{"name":"Synthetic run","measurement_type":"distance_duration","sets":[{"distance_m":0.0001,"duration_seconds":149}]}]}"#.utf8))
        let draft = WorkoutDraftData(familyId: "f1", memberId: "m1", day: "2026-10-01", activity: "running", exercises: [WorkoutDraftExercise(name: "Synthetic run", measurementType: "distance_duration", sets: [WorkoutDraftSet()])], submissionKey: "ghost-distance-capture")
        var saved = false
        let host = DecimalFormHost(AddWorkoutDialog(repo: repo, familyId: "f1", memberId: "m1", day: draft.day, existing: nil, priorSessions: [previous], initialDraft: draft, onDismiss: {}, onSaved: { saved = true }))
        defer { host.close() }
        try await host.activate("Complete set 1")
        // 0.0001 m / 1000 is not exactly 1e-7: the field holds that quotient whole, without an exponent.
        XCTAssertEqual(try host.field("km").text, "0.00000010000000000000001")
        try await host.activate("Log"); try await host.waitFor { saved }
        let queued = await repo.offlineQueue()!.snapshot()
        let body = try JSONDecoder().decode(WorkoutSessionCreate.self, from: Data(XCTUnwrap(queued.first).bodyJson.utf8))
        XCTAssertEqual(try XCTUnwrap(body.exercises[0].sets[0].distance_m), 0.0001, accuracy: 1e-12)
    }
}
