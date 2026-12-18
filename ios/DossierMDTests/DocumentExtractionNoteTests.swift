import XCTest
@testable import DossierMD

/// How a document states what happened to it, and the linked-panel model. Android twin:
/// `DocumentExtractionNoteTest.kt` over `ui/Documents.kt`.
final class DocumentExtractionNoteTests: XCTestCase {
    // TWIN: Android DocumentExtractionNoteTest ↔ web AddLabPanelDialog.test.tsx.
    func testAReviewedRangeIsTheReportsWholeOrTheCataloguesWholeNeverAMix() throws {
        // An ALT printed "< 41" keeps its open low side rather than borrowing the catalogue's 7.
        XCTAssertEqual(seedRange(nil, 41, 7, 56), SeedRange(low: nil, high: 41, source: "report"))
        // Nothing printed: the catalogue's range, converted into the report's unit, is a suggestion.
        let stated = suggestedRangeIn("hba1c", 5.7, nil, "%", "%")
        XCTAssertEqual(seedRange(nil, nil, stated?.low, stated?.high), SeedRange(low: 5.7, high: nil, source: "suggested"))
        // The catalogue's range in another unit fills nothing, so there is no source to record.
        let unconverted = suggestedRangeIn("hba1c", 5.7, nil, "%", "unknown")
        XCTAssertEqual(seedRange(nil, nil, unconverted?.low, unconverted?.high), SeedRange(low: nil, high: nil, source: nil))
        // The catalogue entry no longer carries critical thresholds; an old payload's keys are ignored.
        let json = #"{"key":"glucose_fasting","label":"Glucose","unit":"mmol/L","critical_low":2.8,"critical_high":25}"#
        let catalog = try JSONDecoder().decode(AnalyteCatalogEntry.self, from: Data(json.utf8))
        XCTAssertEqual(catalog.unit, "mmol/L")
        XCTAssertEqual(autoFlag(500, nil, nil), "indeterminate")
    }
    func testReviewRangesUseReportedUnitsOrRemainBlank() throws {
        XCTAssertNil(suggestedRangeIn("hba1c", 5.7, nil, "%", "mmol/mol"))
        XCTAssertNil(suggestedRangeIn("hba1c", 5.7, nil, "%", "unknown"))
        XCTAssertEqual(try XCTUnwrap(suggestedRangeIn("hba1c", 42, nil, "mmol/mol", "%")?.low), 42 / 10.929 + 2.15, accuracy: 1e-9)
        // A printed bound is the report's own, whatever the catalogue could have suggested.
        XCTAssertEqual(seedRange(41, nil, suggestedRangeIn("hba1c", 5.7, nil, "%", "mmol/mol")?.low, nil),
            SeedRange(low: 41, high: nil, source: "report"))
        XCTAssertEqual(suggestedRangeIn("hba1c", 5.7, nil, "%", "%")?.low, 5.7)
    }

    private func panel(documentId: String = "d1", id: String = "panel1", memberId: String = "m1", name: String = "Blood test") throws -> LabPanelOut {
        let json = """
        {"id":"\(id)","member_id":"\(memberId)","document_id":"\(documentId)","panel_type":"custom",
         "panel_name":"\(name)","collected_on":"2026-09-01","results":[]}
        """
        return try JSONDecoder().decode(LabPanelOut.self, from: Data(json.utf8))
    }

    func testSaveThenReopenAndReloadCannotCreateTheSuggestionsAgain() throws {
        var review = DocumentLabReview(documentId: "d1")
        XCTAssertFalse(review.canCreate)
        review.panels = []
        XCTAssertTrue(review.canCreate)
        review.saved(try panel())
        XCTAssertFalse(review.canCreate)
        XCTAssertEqual(review.linked.map(\.id), ["panel1"])
        // A re-read has not caught up with the confirmed save yet.
        review.panels = []
        XCTAssertFalse(review.canCreate)
        let reloaded = DocumentLabReview(documentId: "d1", panels: [try panel(documentId: "other"), try panel()])
        XCTAssertFalse(reloaded.canCreate)
        XCTAssertEqual(reloaded.linked.map(\.document_id), ["d1"])
        XCTAssertTrue(DocumentLabReview(documentId: "new", panels: [try panel()]).canCreate)
    }

    func testEveryPanelLinkedToTheDocumentIsListedOnceWhoeverItBelongsTo() throws {
        let mine = try panel(id: "p1", name: "Mine")
        let theirs = try panel(id: "p2", memberId: "m2", name: "Theirs")
        let other = try panel(documentId: "d2", id: "p3", name: "Other")
        var review = DocumentLabReview(documentId: "d1", panels: [mine, theirs, other])
        review.saved(try panel(id: "p2", memberId: "m2", name: "Theirs edited"))
        XCTAssertEqual(review.linked.map(\.id), ["p1", "p2"])
        XCTAssertEqual(review.linked.map(\.panel_name), ["Mine", "Theirs edited"])
        XCTAssertTrue(review.canAddAnother)
        XCTAssertFalse(DocumentLabReview(documentId: "d1").canAddAnother)
        XCTAssertEqual(editSavedPanelLabel(mine), "Edit saved panel: Mine")
    }

    // TWIN: web DocumentExtractionNote.test.ts ↔ Android DocumentExtractionNoteTest, all on
    // tests/fixtures/document_extraction_note_v1.json. A letter with no suggestions never reads as a
    // failed lab report, and a review is named by its method.
    func testTheNoteFollowsTheSharedTable() throws {
        let url = try XCTUnwrap(Bundle(for: DocumentExtractionNoteTests.self)
            .url(forResource: "document_extraction_note_v1", withExtension: "json"))
        let fixture = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let cases = try XCTUnwrap(fixture["cases"] as? [[String: Any]])
        XCTAssertGreaterThanOrEqual(cases.count, 10)
        for c in cases {
            let reviewed = (c["reviewed"] as? Bool) == true
            let doc: [String: Any] = [
                "id": "d1", "member_id": "m1", "filename": "file.pdf", "content_type": "application/pdf",
                "size_bytes": 1000, "document_type": try XCTUnwrap(c["document_type"] as? String),
                "parse_status": try XCTUnwrap(c["parse_status"] as? String),
                "extracted_count": try XCTUnwrap(c["extracted_count"] as? Int),
                "exclude_from_processing": try XCTUnwrap(c["exclude_from_processing"] as? Bool),
                "extraction_reviewed_at": reviewed ? "2026-09-02T10:00:00Z" : NSNull(),
                "extraction_review_method": c["method"] as? String ?? NSNull(),
                "linked_record_ids": [], "tags": [],
            ]
            let decoded = try JSONDecoder().decode(DocumentOut.self, from: JSONSerialization.data(withJSONObject: doc))
            XCTAssertEqual(extractionNote(decoded), c["expected"] as? String, c["id"] as? String ?? "")
        }
    }
}
