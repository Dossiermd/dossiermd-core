import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// The day editor is made before the day's first read lands (a read shows no logs until then).
/// It seeds again when that read lands, so saving a saved day names its revision instead of
/// being refused as changed on another device. TWIN: Android CycleScreen DayEditorCard, which
/// keeps the previous read on screen while a read runs.
@MainActor final class CycleDayEditorSeedTests: XCTestCase {
    private var repo: DossierMDRepository!
    private var session: Session!
    private var tokens: TokenStore!
    private let revision = "2026-10-01T08:00:00.000001Z"

    override func setUp() async throws {
        RepoStubURLProtocol.reset(); tokens = TokenStore(); OfflineState.shared.markOnline()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        repo = DossierMDRepository(api: api, tokens: tokens)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"synthetic@example.com","display_name":"Maya","country":"GB","onboarding":{}}"#.utf8))
        session = Session(me: me, activeFamilyId: "f1", selfMemberId: "m1", featureFlags: [:], role: "owner", flagResolution: .resolved)
        let day = #"{"id":"c1","member_id":"m1","logged_on":"\#(cycleTodayIso())","flow":"light","symptoms":[],"exclude_from_processing":false,"updated_at":"\#(revision)"}"#
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let body: String
            if path.hasSuffix("/members") { body = #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"# }
            else if path.hasSuffix("/cycle-preference") { body = #"{"member_id":"m1"}"# }
            else if path.hasSuffix("/usage") { body = #"{"default_private":false}"# }
            else if path.hasSuffix("/cycle-logs") { body = request.httpMethod == "POST" ? day : "[" + day + "]" }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }

    override func tearDown() async throws { tokens?.clear(); RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); repo = nil; tokens = nil }

    func testASavedDaySavesUnderItsRevisionOnceTheReadLands() async throws {
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"))
        defer { host.close() }
        // "Update day" is offered once the saved day's read has landed.
        try await host.waitFor { !RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "GET").isEmpty }
        try await host.reveal("Update day")
        try await Task.sleep(nanoseconds: 300_000_000)
        try await host.activate("Update day")
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count == 1 }
        let request = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").last)
        let saved = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.body)) as? [String: Any])
        XCTAssertEqual(saved["expected_updated_at"] as? String, revision)
        // The fields came from the saved day too, not the blank editor made before the read.
        XCTAssertEqual(saved["flow"] as? String, "light")
    }

    /// An edited editor takes a landed revision only when it shows that day, allowing for what a
    /// save normalises (trimmed notes, how a temperature was typed). TWIN: Android `showsSameCycleDay`.
    func testAnEditedEditorShowsTheSavedDayOnlyWhenItsFieldsMatch() {
        let saved = DayFields(flow: "light", symptoms: ["cramps"], mood: nil, notes: "tired", bbt: "36.5",
                              lhTest: nil, mucus: nil, activity: nil, keepPrivate: false)
        func shows(notes: String = "tired ", bbt: String = "36,50", keepPrivate: Bool = false,
                   symptoms: Set<String> = ["cramps"]) -> Bool {
            DayFields(flow: "light", symptoms: symptoms, mood: nil, notes: notes, bbt: bbt, lhTest: nil,
                      mucus: nil, activity: nil, keepPrivate: keepPrivate).showsSameDay(as: saved)
        }
        XCTAssertTrue(shows())
        XCTAssertFalse(shows(notes: "tired, later"))
        XCTAssertFalse(shows(bbt: "36.7"))
        XCTAssertFalse(shows(bbt: "36.48"))
        XCTAssertFalse(shows(bbt: ""))
        XCTAssertFalse(shows(keepPrivate: true))
        XCTAssertFalse(shows(symptoms: []))
    }
}
