import XCTest
@testable import DossierMD

/// The canonical review state, copy and 409 refusals.
/// TWIN: Android ui/ReportReviewTest.kt (same method names, same literals) ↔ web
/// lib/reportReview.test.ts. Copy and refusal vectors come from tests/fixtures/report_review_v1.json.
final class ReportReviewTests: XCTestCase {
    private func fixture() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "report_review_v1", withExtension: "json"))
        return try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    }

    private func scope(owner: String = "1|user-1", sections: [String] = ["records", "labs"],
                       conditionIds: Set<String> = [], hubRef: String? = nil, windowDays: Int? = nil,
                       expiresInDays: Int = 14, format: String = "GB|dmy|h24|Europe/London") -> ReviewScope {
        ReviewScope(owner: owner, familyId: "f1", memberId: "m1", sections: sections, windowDays: windowDays,
            conditionIds: conditionIds, hubRef: hubRef, expiresInDays: expiresInDays, format: format)
    }

    private func reviewed(_ preview: ReportPreviewOut, _ s: ReviewScope? = nil) -> ReportReviewState {
        let target = s ?? scope()
        let started = startReview(ReportReviewState(), target)
        return applyPreview(started, target, started.generation, preview)
    }

    // MARK: fixture copy + refusal vectors

    func testCopyMatchesTheFixture() throws {
        let copy = try XCTUnwrap(fixture()["copy"] as? [String: String])
        let swift: [String: String] = [
            "REVIEW_HEADING": ReportReviewCopy.REVIEW_HEADING,
            "REVIEW_ACTION": ReportReviewCopy.REVIEW_ACTION,
            "SECTIONS_HEADING": ReportReviewCopy.SECTIONS_HEADING,
            "SENSITIVE_GROUP": ReportReviewCopy.SENSITIVE_GROUP,
            "UNSUPPORTED_DOMAINS": ReportReviewCopy.UNSUPPORTED_DOMAINS,
            "HEREDITARY_ACK": ReportReviewCopy.HEREDITARY_ACK,
            "LIVE_LINK_WARNING": ReportReviewCopy.LIVE_LINK_WARNING,
            "EMPTY_REPORT": ReportReviewCopy.EMPTY_REPORT,
            "REVIEW_REQUIRED": ReportReviewCopy.REVIEW_REQUIRED,
            "REPORT_CHANGED": ReportReviewCopy.REPORT_CHANGED,
            "WEB_RENDERER_HOLD": ReportReviewCopy.WEB_RENDERER_HOLD,
            "NATIVE_RENDERER_HOLD": ReportReviewCopy.NATIVE_RENDERER_HOLD,
            "VIEWER_RENDERER_HOLD": ReportReviewCopy.VIEWER_RENDERER_HOLD,
            "LEGACY_LINK_REVIEW": ReportReviewCopy.LEGACY_LINK_REVIEW,
            "EDIT_SECTIONS": ReportReviewCopy.EDIT_SECTIONS,
            "CONTINUE": ReportReviewCopy.CONTINUE,
            "REVIEW_AGAIN": ReportReviewCopy.REVIEW_AGAIN,
            "EXCLUDED_HEADING": ReportReviewCopy.EXCLUDED_HEADING,
            "LABEL_FIELD": ReportReviewCopy.LABEL_FIELD,
            "LABEL_HINT": ReportReviewCopy.LABEL_HINT,
        ]
        XCTAssertEqual(copy, swift)
    }

    func testRefusalVectorsMatchTheFixture() throws {
        let vectors = try XCTUnwrap(fixture()["refusals"] as? [[String: Any]])
        XCTAssertEqual(vectors.count, 9)
        for vector in vectors {
            let status = try XCTUnwrap(vector["status"] as? Int)
            let kinds: [String: ReviewRefusalKind] = ["review_required": .reviewRequired, "report_changed": .reportChanged]
            let expected = (vector["kind"] as? String).flatMap { kinds[$0] }
            XCTAssertEqual(reviewRefusalOf(status: status, detail: vector["detail"]), expected, "\(vector)")
        }
        XCTAssertEqual(reviewRefusalMessage(.reviewRequired), ReportReviewCopy.REVIEW_REQUIRED)
        XCTAssertEqual(reviewRefusalMessage(.reportChanged), ReportReviewCopy.REPORT_CHANGED)
    }

    // MARK: the paired state tests (TWIN: Android ReportReviewTest)

    func testSafeDefaults() {
        let state = ReportReviewState()
        XCTAssertNil(state.scope)
        XCTAssertEqual(state.generation, 0)
        XCTAssertNil(state.preview)
        XCTAssertFalse(state.acknowledgedHereditary)
        XCTAssertEqual(state.phase, .selection)
        XCTAssertNil(currentReviewToken(state))
        XCTAssertFalse(canContinueReview(state))
        XCTAssertFalse(canFinishReview(state, true))
        XCTAssertFalse(NATIVE_RENDERER_COMPLETE)
        // A fresh selection never preselects relatives or a sensitive domain.
        let fresh = initialReportSections(REPORT_SECTIONS.map { $0.0 })
        XCTAssertFalse(fresh.contains("hereditary"))
        XCTAssertTrue(fresh.allSatisfy { !SENSITIVE_REPORT_SECTIONS.contains($0) })
        // Acknowledging with nothing previewed changes nothing.
        XCTAssertEqual(acknowledgeHereditary(state, true), state)
    }

    func testEmptyHereditaryHasNoAcknowledgment() throws {
        var state = reviewed(try reviewFixturePreview(hereditary: false))
        XCTAssertFalse(reviewNeedsAcknowledgment(state))
        XCTAssertTrue(canContinueReview(state))
        state = continueReview(state)
        XCTAssertEqual(state.phase, .delivery)
        XCTAssertEqual(currentReviewToken(state), "fixture-review")
        XCTAssertTrue(canFinishReview(state, true))
        XCTAssertTrue(reportIsEmpty(try reviewFixturePreview(hereditary: false, empty: true).report))
    }

    func testPopulatedHereditaryRequiresAcknowledgment() throws {
        var state = reviewed(try reviewFixturePreview(hereditary: true))
        XCTAssertTrue(reviewNeedsAcknowledgment(state))
        XCTAssertFalse(canContinueReview(state))
        XCTAssertEqual(continueReview(state), state)
        state = acknowledgeHereditary(state, true)
        XCTAssertTrue(canContinueReview(state))
        state = continueReview(state)
        XCTAssertTrue(canFinishReview(state, true))
        state = acknowledgeHereditary(state, false)
        XCTAssertFalse(canFinishReview(state, true))
    }

    func testChangedScopeClearsReceipt() throws {
        let base = scope()
        let state = continueReview(reviewed(try reviewFixturePreview(hereditary: false), base))
        XCTAssertNotNil(currentReviewToken(state))
        XCTAssertEqual(changeReviewScope(state, base), state, "the same scope keeps the review")
        let changes = [
            scope(owner: "2|user-1"), scope(owner: "1|user-2"),
            ReviewScope(owner: base.owner, familyId: "f2", memberId: "m1", sections: base.sections, windowDays: nil,
                conditionIds: [], hubRef: nil, expiresInDays: 14, format: base.format),
            ReviewScope(owner: base.owner, familyId: "f1", memberId: "m2", sections: base.sections, windowDays: nil,
                conditionIds: [], hubRef: nil, expiresInDays: 14, format: base.format),
            scope(sections: ["labs", "records"]), scope(sections: ["records"]),
            scope(conditionIds: ["c1"]), scope(windowDays: 30), scope(expiresInDays: 7),
            scope(format: "US|mdy|h12|America/New_York"), scope(hubRef: "r:rec:0"),
        ]
        for next in changes {
            let changed = changeReviewScope(state, next)
            XCTAssertNil(currentReviewToken(changed), "\(next)")
            XCTAssertNil(changed.preview)
            XCTAssertFalse(changed.acknowledgedHereditary)
            XCTAssertEqual(changed.phase, .selection)
            XCTAssertEqual(changed.generation, state.generation + 1)
            XCTAssertEqual(changed.scope, next)
        }
        // Condition ids are a set: the same ids in another order are the same scope.
        XCTAssertEqual(scope(conditionIds: ["a", "b"]), scope(conditionIds: ["b", "a"]))
        // Edit sections invalidates too.
        XCTAssertNil(currentReviewToken(invalidateReview(state)))
    }

    func testLatePreviewCannotCrossOwner() throws {
        let preview = try reviewFixturePreview(hereditary: false)
        let first = scope(owner: "1|user-1")
        let started = startReview(ReportReviewState(), first)
        // The owner changed (sign-out, account switch, lock) before the response landed.
        let switched = changeReviewScope(started, scope(owner: "2|user-2"))
        XCTAssertEqual(applyPreview(switched, first, started.generation, preview), switched)
        // A newer review of the same scope: the older response's generation is stale.
        let restarted = startReview(started, first)
        XCTAssertEqual(applyPreview(restarted, first, started.generation, preview), restarted)
        // After Edit sections nothing applies either.
        let edited = invalidateReview(started)
        XCTAssertEqual(applyPreview(edited, first, edited.generation, preview), edited)
        // The current request alone lands.
        XCTAssertEqual(applyPreview(restarted, first, restarted.generation, preview).preview, preview)
    }

    func testReview409KeepsSessionAndQueue() throws {
        for (code, kind) in [("report_review_required", ReviewRefusalKind.reviewRequired), ("report_changed", .reportChanged)] {
            let error = ApiError.http(status: 409, body: #"{"detail":{"code":"\#(code)","message":"x"}}"#,
                contentType: "application/json")
            XCTAssertEqual(reviewRefusalOfError(error), kind)
            // Not a session rejection (only DossierMD's JSON 401/403 ends a session) and not
            // unreachable (nothing is queued or served from the vault).
            XCTAssertFalse(OfflinePolicy.isApiRejection(error))
            XCTAssertFalse(OfflinePolicy.isUnreachable(error))
        }
        // An appliance's non-JSON 409 is not DossierMD's answer.
        XCTAssertNil(reviewRefusalOfError(ApiError.http(status: 409,
            body: #"{"detail":{"code":"report_changed"}}"#, contentType: "text/html")))
        // The review state after a refusal: no receipt, the draft scope kept, Review again restarts.
        let base = scope()
        let refused = invalidateReview(continueReview(reviewed(try reviewFixturePreview(hereditary: false), base)))
        XCTAssertNil(currentReviewToken(refused))
        XCTAssertEqual(refused.scope, base)
        XCTAssertEqual(startReview(refused, base).phase, .review)
        // The preview request is the exact reviewed scope, never a write.
        let body = reportPreviewRequest(scope(conditionIds: ["c2", "c1"], windowDays: 30, expiresInDays: 7))
        XCTAssertEqual(body.sections, ["records", "labs"])
        XCTAssertEqual(body.condition_ids, ["c1", "c2"])
        XCTAssertEqual(body.window_days, 30)
        XCTAssertEqual(body.expires_in_days, 7)
        XCTAssertNil(body.hub_ref)
    }

    func testPartialRendererCannotFinish() throws {
        for hereditary in [false, true] {
            var state = reviewed(try reviewFixturePreview(hereditary: hereditary))
            state = continueReview(acknowledgeHereditary(state, true))
            XCTAssertEqual(state.phase, .delivery)
            XCTAssertNotNil(currentReviewToken(state))
            XCTAssertFalse(canFinishReview(state, NATIVE_RENDERER_COMPLETE))
        }
        // A hub-only review is held too: the native body is partial for every report.
        let hub = scope(sections: [], hubRef: "r:rec:0", windowDays: 90)
        let state = continueReview(reviewed(try reviewFixturePreview(hereditary: false), hub))
        XCTAssertFalse(canFinishReview(state, NATIVE_RENDERER_COMPLETE))
        XCTAssertEqual(reportPreviewRequest(hub).sections, [])
        XCTAssertEqual(reportPreviewRequest(hub).hub_ref, "r:rec:0")
    }

    func testLegacyWarningsStayVisible() throws {
        let link = try JSONDecoder().decode(ReportLinkOut.self, from: Data(
            #"{"id":"l1","expires_at":"2026-12-01","created_at":"2026-11-01","sections":["records"],"review_required":true}"#.utf8))
        XCTAssertTrue(link.review_required)
        let row = try JSONDecoder().decode(ShareOverviewItem.self, from: Data(
            #"{"kind":"report_link","id":"l1","title":"Report","subtitle":"Report link · records","created_at":"2026-11-01","review_required":true}"#.utf8))
        XCTAssertTrue(row.review_required)
        // An older server omits the flag: no warning is invented.
        let older = try JSONDecoder().decode(ReportLinkOut.self, from: Data(
            #"{"id":"l2","expires_at":"2026-12-01","created_at":"2026-11-01"}"#.utf8))
        XCTAssertFalse(older.review_required)
        // The rows render the copy (person dialog + Sharing & access) and a review-paused schedule
        // keeps no Resume.
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let person = try String(contentsOf: root.appendingPathComponent("Screens/PersonScreen.swift"), encoding: .utf8)
        XCTAssertTrue(person.contains("link.review_required ? \" · \\(ReportReviewCopy.LEGACY_LINK_REVIEW)\""))
        let sharing = try String(contentsOf: root.appendingPathComponent("Screens/SharingScreen.swift"), encoding: .utf8)
        XCTAssertTrue(sharing.contains("item.kind == \"report_link\" && item.review_required"))
        let reports = try String(contentsOf: root.appendingPathComponent("Screens/ReportsScreen.swift"), encoding: .utf8)
        XCTAssertTrue(reports.contains("s.active || s.last_status != REVIEW_REQUIRED_STATUS"))
        XCTAssertTrue(reports.contains("t.selection_policy_version == \"doctor-v1\""))
    }
}

/// A preview as the server sends it (decoded, so the DTO's defaults apply). Shared with
/// HubDataLayerTests.
func reviewFixturePreview(hereditary: Bool, empty: Bool = false, token: String = "fixture-review") throws -> ReportPreviewOut {
    let relatives = hereditary
        ? #"[{"title":"Familial condition","relative_id":"relative-fixture","relative_name":null,"relation":"Parent","degree":1,"inheritance_pattern":null,"occurred_on":null}]"#
        : "[]"
    let records = empty ? "[]" : #"[{"record_type":"condition","title":"Fixture asthma"}]"#
    let json = #"{"report":{"member_name":"Fixture","generated_at":"2026-11-01T12:00:00Z","expires_at":"2026-11-15T12:00:00Z","sections":["records","hereditary"],"records":\#(records),"hereditary":\#(relatives)},"review_token":"\#(token)","review_expires_at":"2026-11-01T12:10:00Z"}"#
    return try JSONDecoder().decode(ReportPreviewOut.self, from: Data(json.utf8))
}
