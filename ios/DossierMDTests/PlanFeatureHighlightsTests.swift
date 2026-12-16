import XCTest
import SwiftUI
@testable import DossierMD

// Twins: web PlanLimits.test.tsx ↔ Android PlanFeatureHighlightsTest.
@MainActor final class PlanFeatureHighlightsTests: XCTestCase {
    func testBothEmptyHidesTheWholeSection() async throws { try await checkHighlights(false, false) }
    func testIncludedOnlyHidesTheExcludedHeading() async throws { try await checkHighlights(true, false) }
    func testExcludedOnlyHidesTheIncludedHeading() async throws { try await checkHighlights(false, true) }
    func testBothPopulatedShowsBothHeadingsAndLists() async throws { try await checkHighlights(true, true) }

    private func host(
        _ included: Bool, _ excluded: Bool, billing: Bool = false, onOpenSupport: (() -> Void)? = nil
    ) throws -> DecimalFormHost<some View> {
        let includedJSON = included ? #"[{"key":"measurements","label":"Measurements"},{"key":"documents","label":"Documents"}]"# : "[]"
        let excludedJSON = excluded ? #"[{"key":"voice","label":"Voice — unavailable on this instance"},{"key":"caregiver","label":"Caregiver overview — Not included in this plan"}]"# : "[]"
        let usage = try JSONDecoder().decode(UsageOut.self, from: Data("""
        {"members_used":0,"member_seats":null,"users_used":0,"user_seats":null,"storage_used_bytes":0,"storage_quota_bytes":null,"preferred_taxonomy":"none","billing_enabled":\(billing),"plan_summary":{"mode":"\(billing ? "billing" : "early_access")","display_name":"\(billing ? "Family plan" : "Free during early access")","included_features":\(includedJSON),"excluded_features":\(excludedJSON),"upgrade_available":false,"manage_available":false}}
        """.utf8))
        return DecimalFormHost(ScrollView {
            PlanSummaryCard(usage: .loaded(usage), onRetry: {}, onOpenSupport: onOpenSupport, planRead: PlanRead())
        })
    }

    private func checkHighlights(_ included: Bool, _ excluded: Bool) async throws {
        let host = try host(included, excluded)
        defer { host.close() }
        try await host.reveal("Free during early access")
        try await host.reveal("Backup and export are available on every plan.")
        for (label, shown) in [
            ("Feature highlights", included || excluded),
            ("Included", included),
            ("Measurements", included),
            ("Documents", included),
            ("Not included or unavailable", excluded),
            ("Voice — unavailable on this instance", excluded),
            ("Caregiver overview — Not included in this plan", excluded),
        ] {
            if shown { try await host.reveal(label) }
            XCTAssertEqual(host.accessibleObjects.contains { $0.accessibilityLabel == label }, shown, label)
        }
    }

    func testEmptyHighlightsKeepBillingSupportAvailable() async throws {
        var opened = false
        let host = try host(false, false, billing: true, onOpenSupport: { opened = true })
        defer { host.close() }
        try await host.reveal("Contact support for plan help.")
        try await host.reveal("Contact support")
        try await host.activate("Contact support")
        XCTAssertTrue(opened)
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Feature highlights" })
    }
}
