import SwiftUI
import XCTest
@testable import DossierMD

/// The person page's Assessments card shows what the latest take flagged, and where to get help.
/// TWIN: web AssessmentsCard.test.tsx "AssessmentsCard warnings".
@MainActor final class AssessmentPersonWarningTests: XCTestCase {
    private let tokens = TokenStore()
    private let flag = #"{"question_id":"q1","severity":"severe","label":"Fixture warning","advice":"Fixture advice","crisis":true}"#

    override func setUp() async throws {
        OfflineState.shared.markOnline()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        RepoStubURLProtocol.reset()
    }
    override func tearDown() async throws {
        tokens.clear()
        RepoStubURLProtocol.reset()
    }

    private func result(_ id: String, band: String, flags: String = "", key: String = "fixture") -> String {
        #"{"id":"\#(id)","member_id":"m","questionnaire_key":"\#(key)","taken_on":"2026-10-20","score":3,"max_score":10,"band_severity":"\#(band)","flags":[\#(flags)],"answers":{"q1":3},"created_at":"2026-10-20T12:00:00Z"}"#
    }
    private func card(_ results: String...) -> DecimalFormHost<ScreenColumn<AssessmentsPersonSection>> {
        let rows = "[\(results.joined(separator: ","))]"
        RepoStubURLProtocol.respond { request in
            let catalog = #"{"questionnaires":[{"key":"breath","name":"Breath","short_name":"Breath","category":"respiratory","description":"Fixture","instructions":"Fixture","disclaimer":"Fixture","citation":"Fixture","max_score":10,"questions":[],"bands":[{"min":3,"max":3,"label":"Grade 5","severity":"severe","advice":"Fixture doctor advice"}]}],"crisis_resources":{"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Fixture help"}}"#
            let body = request.url?.path.hasSuffix("/questionnaire-catalog") == true ? catalog : rows
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        return DecimalFormHost(ScreenColumn("Person") {
            AssessmentsPersonSection(repo: repo, fid: "family-1", memberId: "m", editable: false)
        })
    }
    private func says<V: View>(_ host: DecimalFormHost<V>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }

    func testAFlaggedAnswerBelowTheSevereTotalShowsItsWarningAndWhereToGetHelp() async throws {
        let host = card(result("a", band: "minimal", flags: flag))
        defer { host.close() }
        try await host.waitFor { self.says(host, "Fixture warning") }
        XCTAssertTrue(says(host, "Fixture advice"))
        XCTAssertTrue(says(host, "Where to get help"))
        XCTAssertTrue(says(host, "Fixture help"))
        add(host.picture("person-questionnaire-warning"))
    }

    func testASevereTotalWithNoFlaggedAnswerShowsWhereToGetHelp() async throws {
        let host = card(result("a", band: "severe"))
        defer { host.close() }
        try await host.waitFor { self.says(host, "Where to get help") }
        XCTAssertFalse(says(host, "Fixture warning"))
    }

    func testASevereBreathlessnessScoreShowsItsOwnAdviceAndNoCrisisLines() async throws {
        let host = card(result("a", band: "severe", key: "breath"))
        defer { host.close() }
        try await host.waitFor { self.says(host, "Fixture doctor advice") }
        XCTAssertFalse(says(host, "Where to get help"))
    }

    func testOnlyTheLatestResultWarns() async throws {
        let host = card(result("new", band: "minimal"), result("old", band: "severe", flags: flag))
        defer { host.close() }
        try await host.waitFor { self.says(host, "3/10") }
        XCTAssertFalse(says(host, "Fixture warning"))
        XCTAssertFalse(says(host, "Where to get help"))
    }
}
