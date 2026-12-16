import XCTest
@testable import DossierMD

// Twin: android/app/src/test/java/com/dossiermd/data/PlanSummaryModelsTest.kt.
final class PlanSummaryModelsTests: XCTestCase {
    func testOldUsageHasNoInventedSummary() throws {
        let data = Data(#"{"members_used":1,"storage_used_bytes":0,"preferred_taxonomy":"none"}"#.utf8)
        let usage = try JSONDecoder().decode(UsageOut.self, from: data)
        XCTAssertNil(usage.plan_summary)
        XCTAssertNil(usage.member_seats)
        XCTAssertNil(usage.user_seats)
        XCTAssertNil(usage.storage_quota_bytes)
        XCTAssertEqual(usage.storage_used_bytes, 0)
    }

    func testModernSummaryPreservesLabelsOrderAndRealLimits() throws {
        for mode in ["early_access", "self_hosted", "billing"] {
            let data = Data("""
                {
                    "members_used":3,"member_seats":0,"users_used":2,"user_seats":1,
                    "storage_used_bytes":4294967296,"storage_quota_bytes":1024,
                    "preferred_taxonomy":"none","billing_enabled":\(mode == "billing"),
                    "plan_summary":{
                        "mode":"\(mode)","display_name":"Server plan label",
                        "included_features":[
                            {"key":"measurements","label":"Measurements"},
                            {"key":"labs","label":"Lab results"}
                        ],
                        "excluded_features":[
                            {"key":"caregiver","label":"Caregiver overview — Not included in this plan"}
                        ],
                        "upgrade_available":false,"manage_available":true
                    }
                }
                """.utf8)
            let usage = try JSONDecoder().decode(UsageOut.self, from: data)
            let summary = try XCTUnwrap(usage.plan_summary)
            XCTAssertEqual(summary.mode, mode)
            XCTAssertEqual(summary.display_name, "Server plan label")
            XCTAssertEqual(summary.included_features.map(\.key), ["measurements", "labs"])
            XCTAssertEqual(summary.included_features.map(\.label), ["Measurements", "Lab results"])
            XCTAssertEqual(summary.excluded_features.first?.label, "Caregiver overview — Not included in this plan")
            XCTAssertFalse(summary.upgrade_available)
            XCTAssertTrue(summary.manage_available)
            XCTAssertEqual(usage.members_used, 3)
            XCTAssertEqual(usage.member_seats, 0)
            XCTAssertEqual(usage.users_used, 2)
            XCTAssertEqual(usage.user_seats, 1)
            XCTAssertEqual(usage.storage_used_bytes, 4294967296)
            XCTAssertEqual(usage.storage_quota_bytes, 1024)
        }
    }

    func testUnknownOrMissingModeDoesNotInventRecognizedPresentation() throws {
        for modeField in [#""mode":"future_mode","#, #""mode":null,"#, ""] {
            let data = Data("""
                {"members_used":1,"member_seats":null,"storage_used_bytes":0,
                 "storage_quota_bytes":null,"plan_summary":{\(modeField)
                 "display_name":"Future plan","included_features":[],"excluded_features":[]}}
                """.utf8)
            let usage = try JSONDecoder().decode(UsageOut.self, from: data)
            let summary = try XCTUnwrap(usage.plan_summary)
            XCTAssertEqual(summary.mode, modeField.contains("future_mode") ? "future_mode" : nil)
            XCTAssertFalse(summary.upgrade_available)
            XCTAssertFalse(summary.manage_available)
            XCTAssertNil(usage.member_seats)
            XCTAssertNil(usage.storage_quota_bytes)
        }
        let usage = try JSONDecoder().decode(UsageOut.self, from: Data(#"{"plan_summary":null}"#.utf8))
        XCTAssertNil(usage.plan_summary)
    }
}
