import XCTest
@testable import DossierMD

/// The day sheet's preflight rules and ONE row's keyed create through the REAL
/// repository and ApiService (vault-less, so an unknown reply is retried by the form). Twin of
/// Android `MeasurementBackEntryTest.kt`.
final class MeasurementBackEntryTests: XCTestCase {
    private let london = TimeZone(identifier: "Europe/London")!
    // Noon on the day London leaves summer time, so its repeated 01:30 is already past.
    private let now = Int64(1_792_929_600_000) // 2026-10-25T12:00:00Z

    func testDayRowPreflightRefusesInVisualOrderAndNeverNormalisesAGap() {
        var row = DayRowDraft(id: "r1")
        XCTAssertEqual(dayRowError(row, date: "2026-10-15", metric: "heart_rate", unit: "bpm", paired: false, zone: london, nowMs: now),
                       "Enter a time for this reading.")
        row.time = "01:30"
        XCTAssertEqual(dayRowError(row, date: "2026-03-29", metric: "heart_rate", unit: "bpm", paired: false, zone: london, nowMs: now),
                       MEASUREMENT_TIME_GAP)
        XCTAssertEqual(dayRowError(row, date: "2026-10-25", metric: "heart_rate", unit: "bpm", paired: false, zone: london, nowMs: now),
                       MEASUREMENT_OFFSET_REQUIRED)
        row.offsetAt = 1_792_891_800_000 // 2026-10-25T01:30:00Z, the second 01:30
        row.value = "70"
        XCTAssertNil(dayRowError(row, date: "2026-10-25", metric: "heart_rate", unit: "bpm", paired: false, zone: london, nowMs: now))
        XCTAssertEqual(dayRowInstant(row, date: "2026-10-25", zone: london), 1_792_891_800_000)
        row.time = "23:00"
        XCTAssertEqual(dayRowError(row, date: "2026-10-25", metric: "heart_rate", unit: "bpm", paired: false, zone: london, nowMs: now),
                       MEASUREMENT_FUTURE_TIME)
    }

    func testPairedRowNeedsBothValues() {
        let row = DayRowDraft(id: "r1", time: "08:00", value: "120")
        XCTAssertEqual(dayRowError(row, date: "2026-10-15", metric: "blood_pressure", unit: "mmHg", paired: true, zone: london, nowMs: now),
                       "Enter the diastolic value.")
    }

    /// Two equal readings are two logical creates: each row's own key, each sent once.
    func testEqualRowsAreDistinctCreatesThroughTheRealRepository() async throws {
        RepoStubURLProtocol.reset()
        let tokens = TokenStore()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        defer { tokens.clear(); RepoStubURLProtocol.reset() }
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: #"{"id":"saved","idempotent_replay":false}"#) }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: nil)
        let owner = WriteOwner(epoch: tokens.refreshOwner()?.generation, userId: "user-1", familyId: "family-1", subjectId: "m1", endpoint: "measurements")
        let body = #"{"member_id":"m1","metric_type":"heart_rate","value":70,"measured_at":"2026-10-15T07:00:00Z","source":"manual"}"#
        for key in ["w3d-row-0001", "w3d-row-0002"] {
            let outcome = try await submitMeasurement(repo, WriteSnapshot(owner: owner, bodyJson: body, key: key, capturedAtEpochMs: now))
            XCTAssertEqual(outcome, .SYNCED)
        }
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements", method: "POST")
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(Set(sent.map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") ?? "" }).count, 2)
        XCTAssertNotNil(sent[0].body)
        XCTAssertEqual(sent[0].body, sent[1].body)
    }

    /// Rows, their handed-off outcome and the kept-open disposition live beside the
    /// store entry, keyed by owner — a reopened sheet finds them, another person never does, and a
    /// session boundary erases them.
    @MainActor func testEntryMemoryIsOwnerScopedAndErasedAtTheSessionBoundary() {
        let memory = MeasurementEntryMemory.shared
        memory.clearAll()
        let alice = WriteOwner(epoch: 1, userId: "u1", familyId: "f1", subjectId: "alice", endpoint: "measurements")
        let bob = WriteOwner(epoch: 1, userId: "u1", familyId: "f1", subjectId: "bob", endpoint: "measurements")
        let aliceKey = CreateSubmitStore.slot(alice, row: "day-sheet")
        memory.dayRows[aliceKey] = [DayRowDraft(id: "r1", time: "08:00", value: "71", key: "k1", outcome: .SYNCED)]
        memory.dispositions[CreateSubmitStore.slot(alice)] = .another
        XCTAssertEqual(memory.dayRows[aliceKey]?.first?.outcome, .SYNCED)
        XCTAssertNil(memory.dayRows[CreateSubmitStore.slot(bob, row: "day-sheet")])
        XCTAssertNil(memory.dispositions[CreateSubmitStore.slot(bob)])
        NotificationCenter.default.post(name: TokenStore.sessionBoundaryChanged, object: nil)
        let erased = expectation(description: "boundary erases")
        DispatchQueue.main.async {
            XCTAssertTrue(memory.dayRows.isEmpty)
            XCTAssertTrue(memory.dispositions.isEmpty)
            erased.fulfill()
        }
        wait(for: [erased], timeout: 2)
    }

    /// The held rows belong to one series as well as one person.
    @MainActor func testDaySheetMemoryKeyNamesTheSeries() {
        let owner = WriteOwner(epoch: 1, userId: "u1", familyId: "f1", subjectId: "alice", endpoint: "measurements")
        let weight = CreateSubmitStore.slot(owner, row: "day-sheet\u{0}weight\u{0}")
        let ketones = CreateSubmitStore.slot(owner, row: "day-sheet\u{0}other\u{0}Ketones")
        XCTAssertNotEqual(weight, ketones)
    }
}
