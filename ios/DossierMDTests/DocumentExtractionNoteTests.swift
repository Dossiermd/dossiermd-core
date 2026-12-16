import XCTest
@testable import DossierMD

/// How a document names the readings the parser found in it. Android twin:
/// `DocumentExtractionNoteTest.kt` over `ui/Documents.kt`.
///
/// Regression: a document kept inviting a review after its readings had been reviewed, because
/// nothing recorded the review. The server now stamps `extraction_reviewed_at`; the prompt goes
/// quiet once it is set.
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

    private func panel(documentId: String = "d1") throws -> LabPanelOut {
        let json = """
        {"id":"panel1","member_id":"m1","document_id":"\(documentId)","panel_type":"custom",
         "panel_name":"Blood test","collected_on":"2026-09-01","results":[]}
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
        XCTAssertEqual(review.savedPanel?.id, "panel1")
        // A re-read has not caught up with the confirmed save yet.
        review.panels = []
        XCTAssertFalse(review.canCreate)
        let reloaded = DocumentLabReview(documentId: "d1", panels: [try panel(documentId: "other"), try panel()])
        XCTAssertFalse(reloaded.canCreate)
        XCTAssertEqual(reloaded.savedPanel?.document_id, "d1")
        XCTAssertTrue(DocumentLabReview(documentId: "new", panels: [try panel()]).canCreate)
    }

    func testUnavailableExtractionPromptPointsToManualEntryForFoundReadings() throws {
        XCTAssertEqual(extractionPrompt(try doc(count: 6), enabled: false),
            "Automatic suggestions aren't available here. You can add lab results by hand.")
    }

    private func doc(count: Int, reviewedAt: String? = nil) throws -> DocumentOut {
        let reviewed = reviewedAt.map { "\"\($0)\"" } ?? "null"
        let json = """
        {"id": "d1", "member_id": "m1", "collection_id": null, "filename": "labs.pdf",
         "content_type": "application/pdf", "size_bytes": 1000, "document_type": "lab_report",
         "document_date": null, "parse_status": "parsed", "extracted_count": \(count),
         "extraction_reviewed_at": \(reviewed), "created_at": "2026-09-01T00:00:00Z",
         "linked_record_ids": [], "tags": []}
        """
        return try JSONDecoder().decode(DocumentOut.self, from: Data(json.utf8))
    }

    func testEmptyParseOffersANextStep() throws {
        XCTAssertEqual(extractionNote(try doc(count: 0)), "Text read. No results recognised. You can add lab results by hand.")
        XCTAssertEqual(extractionPrompt(try doc(count: 0)), "Text read. No results recognised. Review this document or add lab results by hand.")
    }

    func testUnavailableExtractionOffersManualEntry() throws {
        XCTAssertEqual(extractionNote(try doc(count: 3), enabled: false), "Automatic suggestions aren't available here. You can add lab results by hand.")
    }

    func testFoundReadingsInviteAReview() throws {
        XCTAssertEqual(extractionNote(try doc(count: 3)), "3 reading(s) found")
        XCTAssertEqual(
            extractionPrompt(try doc(count: 3)),
            "3 candidate reading(s) — open Extract to review."
        )
    }

    func testReviewedReadingsStopInvitingOne() throws {
        let reviewed = try doc(count: 3, reviewedAt: "2026-09-30T10:00:00Z")
        XCTAssertEqual(extractionNote(reviewed), "3 reading(s) reviewed")
        XCTAssertEqual(
            extractionPrompt(reviewed),
            "3 reading(s) reviewed — open Extract to see them again."
        )
    }
}
