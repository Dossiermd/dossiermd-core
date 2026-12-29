import XCTest
@testable import DossierMD

// Twin: Android BillingEntryPointsTest.kt (same predicate name and vectors). A server with
// no billing shows no plan-status, payment, plan-support, referral or promo entry point, and no
// /billing route is called.
@MainActor final class BillingEntryPointsTests: XCTestCase {
    private func usage(_ enabled: Bool, _ mode: String?) throws -> UsageOut {
        let summary = mode.map { #"{"mode":"\#($0)","display_name":"Server label","included_features":[],"excluded_features":[],"upgrade_available":true,"manage_available":true}"# } ?? "null"
        return try JSONDecoder().decode(UsageOut.self, from: Data("""
        {"members_used":2,"member_seats":3,"users_used":1,"user_seats":2,"storage_used_bytes":1024,"storage_quota_bytes":2048,"preferred_taxonomy":"none","billing_enabled":\(enabled),"plan":"family","plan_status":"past_due","plan_summary":\(summary)}
        """.utf8))
    }

    /// The shared vectors: (billing_enabled, plan_summary.mode) → shown. Keep in step with Kotlin.
    func testPredicateVectors() throws {
        XCTAssertFalse(showsBillingEntryPoints(nil))
        let vectors: [(Bool, String?, Bool)] = [
            (false, nil, false),
            (true, nil, false),
            (false, "self_hosted", false),
            (true, "self_hosted", false),
            (false, "early_access", false),
            (true, "early_access", false),
            (false, "billing", false),
            (true, "future", false),
            (true, "billing", true),
        ]
        for (enabled, mode, shown) in vectors {
            let u = try usage(enabled, mode)
            let label = "\(enabled)/\(mode ?? "nil")"
            XCTAssertEqual(showsBillingEntryPoints(u), shown, label)
            XCTAssertEqual(planCanUpgrade(u), shown, label)
            XCTAssertEqual(planCanManage(u), shown, label)
            // The usage says past_due: the status row is the payment-issue entry point.
            XCTAssertEqual(planStatusRow(u), shown ? "Payment issue" : nil, label)
        }
        // An absent field (an older server, or the core default) is off.
        let absent = try JSONDecoder().decode(UsageOut.self, from: Data(#"{"members_used":0,"users_used":0,"storage_used_bytes":0,"plan_summary":{"mode":"billing","display_name":"x","included_features":[],"excluded_features":[]}}"#.utf8))
        XCTAssertFalse(showsBillingEntryPoints(absent))
    }

    /// With billing off the plan read never asks a /billing route, so nothing can feed the
    /// referral and promo cards.
    func testBillingOffReadsNoBillingRoute() async throws {
        let off = #"{"members_used":2,"member_seats":3,"users_used":1,"user_seats":2,"storage_used_bytes":1024,"storage_quota_bytes":2048,"preferred_taxonomy":"none","billing_enabled":false,"plan_status":"past_due","plan_summary":{"mode":"self_hosted","display_name":"Self-hosted","included_features":[],"excluded_features":[],"upgrade_available":true,"manage_available":true}}"#
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: off) }
        defer { RepoStubURLProtocol.reset() }
        let tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"synthetic@example.com","display_name":"Alex","units":[],"country":"GB"}"#.utf8))
        let session = Session(me: me, activeFamilyId: "family", selfMemberId: nil, role: "owner", flagResolution: .resolved)
        let read = PlanRead()
        await read.refresh(repo, session)
        XCTAssertEqual(read.usage.value?.plan_summary?.display_name, "Self-hosted")
        XCTAssertNil(read.billing)
        XCTAssertFalse(read.billingFailed)
        let paths = RepoStubURLProtocol.requests.compactMap { $0.request.url?.path }
        XCTAssertFalse(paths.isEmpty)
        XCTAssertFalse(paths.contains { $0.contains("/billing") }, "\(paths)")
    }

    /// Every billing gate goes through the one predicate: no screen keeps a private rule.
    func testEveryGateUsesThePredicate() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        for file in ["DossierMD/UI/PlanSummaryCard.swift", "DossierMD/UI/PlanRead.swift", "DossierMD/Screens/SettingsScreen.swift"] {
            let source = try String(contentsOf: root.appendingPathComponent(file), encoding: .utf8)
            XCTAssertTrue(source.contains("showsBillingEntryPoints("), file)
            XCTAssertEqual(source.components(separatedBy: "billing_enabled == true").count - 1, file.hasSuffix("PlanSummaryCard.swift") ? 1 : 0, file)
        }
    }
}
