import XCTest
@testable import DossierMD

@MainActor final class PlanLimitsTests: XCTestCase {
    // Ownership guard only; actual SwiftUI navigation/labels remain an Apple device gate.
    func testCodingStaysInSettingsOutsideTheSharedPlanCard() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let settings = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/SettingsScreen.swift"), encoding: .utf8)
        let plan = try String(contentsOf: root.appendingPathComponent("DossierMD/UI/PlanSummaryCard.swift"), encoding: .utf8)
        XCTAssertTrue(settings.contains(#"SectionCard("Medical code preferences")"#))
        XCTAssertFalse(plan.contains("preferred_taxonomy"))
    }
    private func usage(_ summary: String = "null", enabled: Bool = false) throws -> UsageOut {
        try JSONDecoder().decode(UsageOut.self, from: Data("""
        {"members_used":2,"member_seats":0,"users_used":1,"user_seats":null,"storage_used_bytes":1024,"storage_quota_bytes":0,"preferred_taxonomy":"none","billing_enabled":\(enabled),"plan_summary":\(summary)}
        """.utf8))
    }
    func testMissingSummaryNeverClaimsFreeOrPurchase() throws {
        let u = try usage()
        XCTAssertEqual(planSummaryTitle(u), "Plan details unavailable")
        XCTAssertFalse(planCanUpgrade(u)); XCTAssertFalse(planCanManage(u))
        XCTAssertEqual(u.member_seats, 0); XCTAssertNil(u.user_seats)
        XCTAssertEqual(DataPortabilityCopy.backupAction, "Download encrypted backup")
    }
    func testOnlyRecognizedBillingModeAndPositiveCapabilitiesPermitActions() throws {
        for mode in ["early_access", "self_hosted", "billing", "future"] {
            let summary = #"{"mode":"MODE","display_name":"Server label","included_features":[{"key":"measurements","label":"Measurements"}],"excluded_features":[{"key":"voice","label":"Voice — unavailable on this instance"}],"upgrade_available":true,"manage_available":true}"#.replacingOccurrences(of: "MODE", with: mode)
            for enabled in [false, true] {
                let u = try usage(summary, enabled: enabled)
                XCTAssertEqual(planSummaryTitle(u), mode == "future" ? "Plan details unavailable" : "Server label")
                XCTAssertEqual(planCanUpgrade(u), enabled && mode == "billing")
                XCTAssertEqual(planCanManage(u), enabled && mode == "billing")
                XCTAssertEqual(u.plan_summary?.included_features.first?.label, "Measurements")
            }
        }
    }
    func testBillingInstantsUseAccountDatesAcrossDstAndFractionalOffsets() throws {
        let previousDevice = NSTimeZone.default
        let previousZone = DateFormatPrefs.timeZone
        let previousStyle = DateFormatPrefs.dateStyle
        defer { NSTimeZone.default = previousDevice; DateFormatPrefs.timeZone = previousZone; DateFormatPrefs.dateStyle = previousStyle }
        NSTimeZone.default = TimeZone(identifier: "America/Los_Angeles")!
        DateFormatPrefs.dateStyle = "dmy"
        let cases: [(String, String, String)] = [
            ("Europe/London", "2026-03-28T23:30:00Z", "28/03/2026"),
            ("Europe/London", "2026-03-29T23:30:00Z", "30/03/2026"),
            ("Europe/London", "2026-10-24T23:30:00Z", "25/10/2026"),
            ("Europe/London", "2026-10-25T23:30:00Z", "25/10/2026"),
            ("Asia/Kathmandu", "2026-10-24T18:30:00Z", "25/10/2026"),
            ("America/New_York", "2026-10-25T00:30:00Z", "24/10/2026"),
            ("Europe/London", "2026-10-25T00:30:00+01:00", "25/10/2026"),
        ]
        for (zone, instant, day) in cases {
            DateFormatPrefs.timeZone = zone
            var u = try usage(#"{"mode":"billing","display_name":"Family plan","included_features":[],"excluded_features":[],"upgrade_available":false,"manage_available":false}"#, enabled: true)
            XCTAssertEqual(planBillingDate(instant), day)
            u.plan_status = "trialing"; u.trial_ends_at = instant
            XCTAssertEqual(planStatusRow(u), "Trial — ends \(day)")
            u.plan_status = "active"; u.current_period_end = instant
            XCTAssertEqual(planStatusRow(u), "Renews \(day)")
            u.cancel_at_period_end = true
            XCTAssertEqual(planStatusRow(u), "Ends \(day)")
        }
        XCTAssertNil(planBillingDate(nil)); XCTAssertNil(planBillingDate("")); XCTAssertNil(planBillingDate("not-a-timestamp"))
    }
}
