import XCTest
@testable import DossierMD

// TWIN: web/src/lib/documentReview.test.ts ↔ Android ui/DocumentReviewTest.kt, all on
// tests/fixtures/document_review_v1.json.
final class DocumentReviewTests: XCTestCase {
    private func fixture() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: DocumentReviewTests.self)
            .url(forResource: "document_review_v1", withExtension: "json"))
        let object = try JSONSerialization.jsonObject(with: Data(contentsOf: url), options: [.fragmentsAllowed])
        return try XCTUnwrap(object as? [String: Any])
    }

    private func rows(_ fixture: [String: Any], _ key: String) throws -> [[String: Any]] {
        try XCTUnwrap(fixture[key] as? [[String: Any]])
    }

    private func json(_ body: DocumentUpdate?) throws -> NSDictionary? {
        guard let body else { return nil }
        return try JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? NSDictionary
    }

    func testEveryCopyConstantIsPinnedVerbatim() throws {
        let copy = try XCTUnwrap(try fixture()["copy"] as? [String: String])
        let expected: [String: String] = [
            "mark_review_complete": MARK_REVIEW_COMPLETE,
            "review_marked_complete": REVIEW_MARKED_COMPLETE,
            "previously_reviewed": PREVIOUSLY_REVIEWED,
            "reopen_review": REOPEN_REVIEW,
            "refresh_suggestions": REFRESH_SUGGESTIONS,
            "review_helper": REVIEW_HELPER,
            "review_changed_message": REVIEW_CHANGED_MESSAGE,
            "review_upgrade_message": REVIEW_UPGRADE_MESSAGE,
            "review_mark_failed": REVIEW_MARK_FAILED,
            "review_reopen_failed": REVIEW_REOPEN_FAILED,
            "panel_saved_review_open": PANEL_SAVED_REVIEW_OPEN,
            "panel_saved": PANEL_SAVED,
        ]
        XCTAssertEqual(copy, expected)
    }

    func testPinsOnlyAReviewableWholeVersion() throws {
        for c in try rows(fixture(), "pin") {
            XCTAssertEqual(pinReview(parseStatus: c["parse_status"] as? String, version: c["version"] as? Int),
                           ReviewPin(version: c["expected"] as? Int), c["id"] as? String ?? "")
        }
    }

    func testASuggestionWithAnotherVersionRetiresThePin() throws {
        for c in try rows(fixture(), "observe") {
            let pin = ReviewPin(version: c["pin_version"] as? Int, stale: c["pin_stale"] as? Bool ?? false)
            XCTAssertEqual(observePreviewVersion(pin, c["preview_version"] as? Int).stale,
                           c["expected_stale"] as? Bool, c["id"] as? String ?? "")
        }
        XCTAssertEqual(observePreviewVersion(ReviewPin(version: 7), 8), ReviewPin(version: 7, stale: true))
        XCTAssertEqual(retireReview(ReviewPin(version: 7)), ReviewPin(version: 7, stale: true))
    }

    func testTheCompletionBodyCarriesThePinnedVersionOrNothing() throws {
        let f = try fixture()
        for c in try rows(f, "complete_body") {
            let pin = ReviewPin(version: c["pin_version"] as? Int, stale: c["pin_stale"] as? Bool ?? false)
            XCTAssertEqual(try json(completeReviewBody(pin)), c["expected"] as? NSDictionary, c["id"] as? String ?? "")
        }
        XCTAssertEqual(try json(reopenReviewBody()), f["reopen_body"] as? NSDictionary)
    }

    func testTheStatusNeverClaimsALegacyMarkWasAFullReview() throws {
        for c in try rows(fixture(), "status_label") {
            XCTAssertEqual(reviewStatusLabel(reviewedAt: c["reviewed_at"] as? String, method: c["method"] as? String),
                           c["expected"] as? String, c["id"] as? String ?? "")
        }
    }

    func testOnlyTheTwoExact409CodesAreRefusals() throws {
        let f = try fixture()
        for r in try rows(f, "refusals") {
            let code = try XCTUnwrap(r["code"] as? String)
            XCTAssertEqual(documentReviewRefusal(409, code), code)
            XCTAssertEqual(documentReviewRefusalMessage(code), r["message"] as? String)
            let error = ApiError.http(status: 409, body: #"{"detail":{"code":"\#(code)","message":"server copy"}}"#,
                                      contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
            XCTAssertEqual(documentReviewRefusalOf(error), code)
        }
        for r in try rows(f, "not_refusals") {
            XCTAssertNil(documentReviewRefusal(try XCTUnwrap(r["status"] as? Int), r["code"] as? String))
        }
        XCTAssertNil(documentReviewRefusalOf(ApiError.http(status: 409, body: "<html>document_review_changed</html>",
            contentType: "text/html", requestId: nil, retryAfterSeconds: nil)))
        XCTAssertNil(documentReviewRefusalOf(URLError(.notConnectedToInternet)))
        XCTAssertNil(documentReviewRefusalOf(nil))
    }

    func testAPanelSaveSaysTheReviewIsStillOpen() throws {
        for c in try rows(fixture(), "panel_saved") {
            XCTAssertEqual(panelSavedMessage(reviewedAt: c["reviewed_at"] as? String), c["expected"] as? String)
        }
        XCTAssertTrue(isReviewable("skipped"))
        XCTAssertFalse(isReviewable("pending"))
    }
}

// The shared review state behind both hosts (ExtractSection and MetadataDocumentReview). TWIN:
// Android DocumentReviewScreenTest's excluded-document and denied-extraction cases.
@MainActor
final class DocumentReviewModelTests: XCTestCase {
    private struct Refused: Error {}

    private func document(parse: String = "skipped", version: Int = 7, reviewedAt: String? = nil) throws -> DocumentOut {
        let stamp = reviewedAt.map { "\"\($0)\"" } ?? "null"
        let json = #"{"id":"doc-1","member_id":"mem-1","filename":"Synthetic.pdf","content_type":"application/pdf","document_type":"lab","exclude_from_processing":true,"parse_status":"\#(parse)","extraction_review_version":\#(version),"extraction_reviewed_at":\#(stamp),"extraction_review_method":"explicit"}"#
        return try JSONDecoder().decode(DocumentOut.self, from: Data(json.utf8))
    }

    func testMetadataAlonePinsAnExcludedSkippedDocument() async throws {
        let model = DocumentReviewModel()
        let doc = try document()
        await model.repin(documentId: "doc-1", parseStatus: "skipped", read: { doc }, accept: { true })
        XCTAssertEqual(model.pin, ReviewPin(version: 7))
        XCTAssertFalse(model.reading)
        XCTAssertNotNil(completeReviewBody(try XCTUnwrap(model.pin)))
    }

    func testAFailedPinReadLeavesTheVersionUnknown() async {
        let model = DocumentReviewModel()
        await model.repin(documentId: "doc-1", parseStatus: "parsed", read: { throw Refused() }, accept: { true })
        XCTAssertNil(model.pin)
        XCTAssertFalse(model.reading)
    }

    func testARetiredHostDropsThePinRead() async throws {
        let model = DocumentReviewModel()
        let doc = try document()
        await model.repin(documentId: "doc-1", parseStatus: "parsed", read: { doc }, accept: { false })
        XCTAssertNil(model.pin)
    }

    func testTheChangedRefusalRetiresThePinAndAnyOtherFailureSaysSo() async throws {
        let model = DocumentReviewModel()
        let doc = try document()
        await model.repin(documentId: "doc-1", parseStatus: "parsed", read: { doc }, accept: { true })
        let changed = ApiError.http(status: 409, body: #"{"detail":{"code":"document_review_changed","message":"server"}}"#,
                                    contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        let body = try XCTUnwrap(completeReviewBody(try XCTUnwrap(model.pin)))
        await model.send(body, write: { throw changed }, owns: { true }, accept: { true })?.value
        XCTAssertEqual(model.pin, ReviewPin(version: 7, stale: true))
        XCTAssertNil(model.message)
        XCTAssertFalse(model.busy)

        await model.send(reopenReviewBody(), write: { throw Refused() }, owns: { true }, accept: { true })?.value
        XCTAssertEqual(model.message, REVIEW_REOPEN_FAILED)
    }

    func testOnlyASuccessChangesTheShownDocument() async throws {
        let model = DocumentReviewModel()
        let reviewed = try document(reviewedAt: "2026-09-02T10:00:00Z")
        await model.send(DocumentUpdate(extraction_reviewed: true, review_version: 7), write: { reviewed },
                         owns: { true }, accept: { true })?.value
        XCTAssertEqual(model.doc?.extraction_reviewed_at, "2026-09-02T10:00:00Z")
    }
}
