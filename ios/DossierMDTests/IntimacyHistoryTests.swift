import CryptoKit
import XCTest
@testable import DossierMD

final class IntimacyHistoryTests: XCTestCase {
    // TWIN: Android IntimacyQuickLogTest.acceptedIntimacyStillShowsSavedWhenTheHistoryReadFails.
    @MainActor func testAcceptedIntimacyStillShowsSavedWhenTheHistoryReadFails() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        RepoStubURLProtocol.reset()
        OfflineState.shared.markOnline()
        defer {
            tokens.clear()
            RepoStubURLProtocol.reset()
            OfflineState.shared.markOnline()
            try? FileManager.default.removeItem(at: folder)
        }
        let key = SymmetricKey(data: Data(repeating: 5, count: 32))
        let vault = OfflineVault(baseDir: folder) { key }
        vault.setActiveScope("user-1", "family")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        let queue = try XCTUnwrap(repo.offlineQueue())
        RepoStubURLProtocol.respond { request in
            request.httpMethod == "POST"
                ? .init(status: 201, contentType: "application/json",
                        body: #"{"id":"saved-day","member_id":"m1","logged_on":"2026-10-07","sexual_activity":"protected"}"#)
                : .init(status: 503, contentType: "application/json", body: #"{"detail":"Try later"}"#)
        }
        let outcome = try await repo.logIntimacy("family",
            IntimacyLogCreate(member_id: "m1", logged_on: "2026-10-07", sexual_activity: "protected"))
        XCTAssertEqual(outcome, .CAPTURED)
        let deadline = Date().addingTimeInterval(30)
        while !(await queue.projectionSnapshot()).contains(where: { $0.confirmedId == "saved-day" }) {
            guard Date() < deadline else { XCTFail("Intimacy save was not acknowledged"); return }
            try await Task.sleep(nanoseconds: 10_000_000)
        }

        let history = await LoadState<[CycleLogOut]>.bounded {
            try await repo.api.cycleLogs("family", memberId: "m1", intimacyOnly: true)
        }
        XCTAssertNotNil(history?.error)
        let writes = await queue.projectionSnapshot()
        let visible = writes.filter { write in
            !(history?.value ?? []).contains { $0.id == write.confirmedId }
        }
        let saved = try XCTUnwrap(visible.first)
        XCTAssertEqual(visible.count, 1)
        XCTAssertEqual(saved.confirmedId, "saved-day")
        XCTAssertFalse(saved.willReplay)
        XCTAssertEqual(intimacyCaptureStatus(saved), "Saved")
        XCTAssertNotEqual(intimacyCaptureStatus(saved), "Waiting to send")
    }

    func testIntimacyCaptureStatusDistinguishesAcceptedWaitingAndRefusedEntries() {
        var capture = OfflineQueue.PendingWrite(idempotencyKey: "intimacy-key", kind: "intimacy",
            familyId: "family", pathSuffix: "intimacy-log", bodyJson: "{}", capturedAtEpochMs: 0)
        XCTAssertEqual(intimacyCaptureStatus(capture), "Waiting to send")
        capture.confirmedId = "saved-day"
        XCTAssertEqual(intimacyCaptureStatus(capture), "Saved")
        capture.confirmedId = nil
        capture.failureStatus = 422
        XCTAssertEqual(intimacyCaptureStatus(capture), "Needs review")
    }

    func testChangingPersonKeepsTheFocusedHistoryView() {
        XCTAssertEqual(routeReplacingMember("cycle/member-1/intimacy", with: "member-2"),
                       "cycle/member-2/intimacy")
    }

    // TWIN: Android IntimacyHistoryTest.intimacyHasItsOwnRouteGatedByIntimacyLogAloneAndAvailableOffline.
    func testIntimacyIsATrackItemOnItsOwnFlagWhateverCycleDoes() {
        XCTAssertTrue(navGroups.first { $0.title == "Track" }!.dests.contains(.Intimacy))
        XCTAssertFalse(primaryNavGroups({ $0 == "cycle" }, false, false).flatMap(\.dests).contains(.Intimacy))
        XCTAssertTrue(primaryNavGroups({ $0 == "intimacy_log" }, false, false).flatMap(\.dests).contains(.Intimacy))
        XCTAssertEqual(routeReplacingMember("intimacy/member-1", with: "member-2"), "intimacy/member-2")
        XCTAssertTrue(Dest.Intimacy.ownsRoute("intimacy/member-1"))
    }

    func testHistoryWorksWithoutPeriodsAndHidesPeriodFieldsFromCachedDays() throws {
        let data = Data("""
        [
          {"id":"period","member_id":"m1","logged_on":"2026-10-03","flow":"medium"},
          {"id":"older","member_id":"m1","logged_on":"2026-10-01","sexual_activity":"unprotected"},
          {"id":"newer","member_id":"m1","logged_on":"2026-10-02","flow":"medium","symptoms":["cramps"],"notes":"period note","bbt":36.6,"sexual_activity":"protected"}
        ]
        """.utf8)
        let rows = intimacyHistory(try JSONDecoder().decode([CycleLogOut].self, from: data))
        XCTAssertEqual(rows.map(\.id), ["newer", "older"])
        // A day that can't be opened may be an intimacy day, so it is listed.
        let damaged = CycleLogOut(id: "damaged", member_id: "m1", logged_on: "2026-10-04", unreadable: "damaged")
        XCTAssertEqual(intimacyHistory([damaged]).map(\.id), ["damaged"])
        XCTAssertEqual(rows.compactMap(\.sexual_activity), ["protected", "unprotected"])
        XCTAssertTrue(rows.allSatisfy { $0.flow == nil && $0.symptoms.isEmpty && $0.notes == nil && $0.bbt == nil })
    }
}
