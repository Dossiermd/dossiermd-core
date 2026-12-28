import XCTest
@testable import DossierMD

/// The review preview decodes the WHOLE reviewed report (treatments included) and
/// the mint/template bodies carry the receipt. TWIN: Android ReportReviewContractTest.kt.
final class ReportReviewContractTests: XCTestCase {
    func testPreviewDecodesTheFullReportAndReceipt() throws {
        let body = """
        {"report": {"member_name": "Fixture", "generated_at": "2026-11-01T12:00:00Z",
          "expires_at": "2026-11-15T12:00:00Z", "sections": ["records", "treatments"],
          "records": [{"record_type": "condition", "title": "Fixture asthma"}],
          "treatments": [{"regimen": "Fixture regimen", "status": "active",
            "started_on": "2026-10-20", "cycle_length_days": 21, "current_cycle": 2}]},
         "review_token": "fixture.receipt", "review_expires_at": "2026-11-01T12:10:00Z"}
        """
        let out = try JSONDecoder().decode(ReportPreviewOut.self, from: Data(body.utf8))
        XCTAssertEqual(out.review_token, "fixture.receipt")
        XCTAssertEqual(out.review_expires_at, "2026-11-01T12:10:00Z")
        XCTAssertEqual(out.report.sections, ["records", "treatments"])
        XCTAssertEqual(out.report.treatments.first?.regimen, "Fixture regimen")
        XCTAssertEqual(out.report.treatments.first?.current_cycle, 2)
    }

    func testAnOlderReportWithoutTreatmentsStillDecodes() throws {
        let out = try JSONDecoder().decode(
            ReportOut.self,
            from: Data(#"{"member_name": "F", "generated_at": "x", "expires_at": "y"}"#.utf8)
        )
        XCTAssertTrue(out.treatments.isEmpty)
    }

    func testMintAndTemplateBodiesCarryTheReceiptOnlyWhenSet() throws {
        var mint = ReportLinkPrepare()
        mint.sections = ["records"]
        mint.review_token = "r"
        mint.label = "GP"
        let minted = try JSONSerialization.jsonObject(with: JSONEncoder().encode(mint)) as? [String: Any]
        XCTAssertEqual(minted?["review_token"] as? String, "r")
        XCTAssertEqual(minted?["label"] as? String, "GP")
        let bare = try JSONSerialization.jsonObject(
            with: JSONEncoder().encode(ReportTemplateUpdate(name: "New"))
        ) as? [String: Any]
        // Omitted, never null: a null member_id is refused and a null receipt means nothing.
        XCTAssertNil(bare?["member_id"])
        XCTAssertNil(bare?["review_token"])
    }
}
