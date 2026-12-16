import XCTest
@testable import DossierMD

/// Twin: Android DocumentReviewContractTest.kt. Old cached timestamps never imply explicit intent.
final class DocumentReviewContractTests: XCTestCase {
    private func document(_ extra: String = "") throws -> DocumentOut {
        let json = """
        {"id":"doc","member_id":"person","filename":"synthetic.txt","content_type":"text/plain","document_type":"other"\(extra)}
        """
        return try JSONDecoder().decode(DocumentOut.self, from: Data(json.utf8))
    }

    func testMissingAndNullFieldsAndHistoricalStamps() throws {
        XCTAssertNil(try document().extraction_review_version)
        XCTAssertNil(try document(",\"extraction_review_version\":null").extraction_review_version)
        XCTAssertNil(try document().reviewMethod)
        XCTAssertEqual(try document(",\"extraction_reviewed_at\":\"2026-10-16T10:00:00Z\"").reviewMethod, "legacy_unknown")
        XCTAssertEqual(try document(",\"extraction_reviewed_at\":\"2026-10-16T10:00:00Z\",\"extraction_review_method\":null").reviewMethod, "legacy_unknown")
        XCTAssertNil(try document(",\"extraction_review_method\":\"explicit\"").reviewMethod)
    }

    func testNewReviewAndBothPreviewTokensDecodeAdditively() throws {
        let doc = try document(",\"extraction_reviewed_at\":\"2026-10-16T10:00:00Z\",\"extraction_review_method\":\"explicit\",\"extraction_review_version\":7")
        XCTAssertEqual(doc.reviewMethod, "explicit")
        XCTAssertEqual(doc.extraction_review_version, 7)
        for extra in ["", ",\"extraction_review_version\":null", ",\"extraction_review_version\":7"] {
            let json = Data("{\"member_id\":\"person\",\"text_preview\":\"\",\"candidates\":[]\(extra)}".utf8)
            let expected: Int? = extra.hasSuffix("7") ? 7 : nil
            XCTAssertEqual(try JSONDecoder().decode(DocumentExtract.self, from: json).extraction_review_version, expected)
            XCTAssertEqual(try JSONDecoder().decode(DocumentLabExtract.self, from: json).extraction_review_version, expected)
        }
    }

    func testPatchKeepsFalseAndOmitsUnrelatedNullFields() throws {
        func fields(_ body: DocumentUpdate) throws -> NSDictionary {
            try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? NSDictionary)
        }
        XCTAssertEqual(try fields(DocumentUpdate(extraction_reviewed: true, review_version: 7)),
                       ["extraction_reviewed": true, "review_version": 7] as NSDictionary)
        XCTAssertEqual(try fields(DocumentUpdate(extraction_reviewed: false)),
                       ["extraction_reviewed": false] as NSDictionary)
        XCTAssertEqual(try fields(DocumentUpdate(tags: ["clinic"])), ["tags": ["clinic"]] as NSDictionary)
    }
}
