import XCTest
@testable import DossierMD

/// Intake read models over the real URLSession transport: the metadata-only summary page
/// through the keyset `X-Next-Cursor` adapter, and the per-submission detail whose `answers` is the RAW
/// saved JSON — a legacy row can carry a number, an object or an unknown string as `code_system`,
/// which the old typed read model could not decode at all. TWIN: Android `IntakePageTest.kt`.
final class IntakePageTests: XCTestCase {
    private let legacyDetail = #"""
        {"id":"sub-1","member_id":"mem-1","status":"pending","source":"link",
         "created_at":"2026-10-16T12:00:00Z","applied_at":null,"summary":{"conditions":3,"allergies":1},
         "answers":{"conditions":[{"label":"Asthma","code_system":7,"code":"J45"},
                                  {"label":"Gout","code_system":{"legacy":true}},
                                  {"label":"Migraine","code_system":"old-system"}],
                    "allergies":[{"substance":"Penicillin","code_system":null}]}}
        """#

    func testALegacyDetailDecodesWithItsRawCodeSystemsIntact() throws {
        let out = try JSONDecoder().decode(IntakeSubmissionOut.self, from: Data(legacyDetail.utf8))
        let conditions = try XCTUnwrap(out.answers?["conditions"]?.arrayValue)
        XCTAssertEqual(conditions[0].objectValue?["code_system"], .number(7))
        XCTAssertEqual(conditions[1].objectValue?["code_system"], .object(["legacy": .bool(true)]))
        XCTAssertEqual(conditions[2].objectValue?["code_system"], .string("old-system"))
        XCTAssertEqual(out.summary, ["conditions": 3, "allergies": 1])
        XCTAssertEqual(intakeDetailLines(out.answers), [
            IntakeDetailLine(label: "Conditions", value: "Asthma, Gout, Migraine"),
            IntakeDetailLine(label: "Allergies", value: "Penicillin"),
        ])
    }

    func testTheDetailReadsThroughTheRealTransport() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/intake-submissions/sub-1", .init(body: legacyDetail))
        let out = try await fixture.repository.intakeSubmission("family-1", "sub-1")
        XCTAssertEqual(out.id, "sub-1")
        XCTAssertEqual(out.answers?["conditions"]?.arrayValue?[1].objectValue?["code_system"], .object(["legacy": .bool(true)]))
        let requests = RecoveryURLProtocol.requests()
        XCTAssertEqual(requests.count, 1)
        XCTAssertEqual(requests.first?.httpMethod, "GET")
        XCTAssertTrue(requests.first?.url?.path.hasSuffix("/families/family-1/intake-submissions/sub-1") == true)
    }

    func testTheSummaryPageCarriesNoAnswersAndFollowsTheCursorWithTheSameFilters() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/intake-submissions",
            .init(body: #"[{"id":"sub-2","member_id":"mem-1","status":"pending","source":"link","created_at":"2026-10-16T12:00:00Z","applied_at":null}]"#,
                  headers: [nextCursorHeader: "older"]),
            .init(body: #"[{"id":"sub-1","member_id":"mem-1","status":"pending","source":"invite","created_at":"2026-10-15T12:00:00Z"}]"#))
        let window = try await fixture.repository.intakeSubmissionHistory("family-1", memberId: "mem-1", status: "pending")
        XCTAssertTrue(window.complete)
        XCTAssertNil(window.nextCursor)
        XCTAssertEqual(window.items.map(\.id), ["sub-2", "sub-1"])
        XCTAssertEqual(window.items[1].source, "invite")
        let queries = RecoveryURLProtocol.requests().compactMap { URLComponents(url: $0.url!, resolvingAgainstBaseURL: false)?.queryItems }
        XCTAssertEqual(queries.count, 2)
        XCTAssertEqual(queries.map { $0.first { $0.name == "cursor" }?.value }, [nil, "older"])
        for query in queries {
            XCTAssertEqual(query.first { $0.name == "member_id" }?.value, "mem-1")
            XCTAssertEqual(query.first { $0.name == "status" }?.value, "pending")
            XCTAssertEqual(query.first { $0.name == "limit" }?.value, "\(historyPageLimit)")
        }
        // The summary row has no answers to fill: the list never carries them.
        let labels = Mirror(reflecting: window.items[0]).children.compactMap(\.label)
        XCTAssertFalse(labels.contains("answers") || labels.contains("summary"))
    }

    func testARefusedLaterPageKeepsThePrefixAndARefusedFirstPageIsTheReadFailure() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/intake-submissions",
            .init(body: #"[{"id":"sub-1","member_id":"mem-1","status":"pending","source":"link","created_at":"2026-10-16T12:00:00Z"}]"#,
                  headers: [nextCursorHeader: "c1"]),
            .init(status: 422, body: #"{"detail":{"code":"invalid_history_cursor","message":"x"}}"#))
        let window = try await fixture.repository.intakeSubmissionHistory("family-1", memberId: "mem-1", status: "pending")
        XCTAssertFalse(window.complete)
        XCTAssertEqual(window.nextCursor, "c1")
        XCTAssertEqual(window.items.map(\.id), ["sub-1"])

        RecoveryURLProtocol.reset()
        RecoveryURLProtocol.route("/intake-submissions", .init(status: 404, body: #"{"detail":"feature not available"}"#))
        do {
            _ = try await fixture.repository.intakeSubmissionHistory("family-1", memberId: "mem-1", status: "pending")
            XCTFail("a refused first page must not settle as an empty queue")
        } catch {
            XCTAssertEqual((error as? ApiError)?.status, 404)
        }
    }

    func testTheLinkModelsCarryTheUseLimit() throws {
        let out = try JSONDecoder().decode(IntakeLinkOut.self, from: Data(
            #"{"id":"l","member_id":"mem-1","expires_at":"2026-10-30T12:00:00Z","created_at":"2026-01-16T12:00:00Z","use_count":150,"max_uses":150}"#.utf8))
        XCTAssertEqual(out.use_count, 150)
        XCTAssertEqual(out.max_uses, 150)
        XCTAssertTrue(intakeLinkExhausted(out.use_count, out.max_uses))
    }
}
