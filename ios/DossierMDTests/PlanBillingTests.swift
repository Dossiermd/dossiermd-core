import XCTest
import SwiftUI
@testable import DossierMD

// Twins: web PlanLimits.test.tsx ↔ Android PlanBillingTest.
// Retry stays unresolved through delayed usage and billing, including another failure.
@MainActor final class PlanBillingTests: XCTestCase {
    private let billingUsage = #"{"members_used":2,"member_seats":3,"users_used":1,"user_seats":2,"storage_used_bytes":1024,"storage_quota_bytes":2048,"preferred_taxonomy":"none","billing_enabled":true,"plan":"family","plan_status":"past_due","plan_summary":{"mode":"billing","display_name":"Family plan","included_features":[],"excluded_features":[],"upgrade_available":false,"manage_available":true}}"#
    private var offUsage: String {
        billingUsage.replacingOccurrences(of: #""billing_enabled":true"#, with: #""billing_enabled":false"#)
            .replacingOccurrences(of: #""mode":"billing""#, with: #""mode":"early_access""#)
            .replacingOccurrences(of: "Family plan", with: "Free during early access")
    }
    private func host(_ settings: Bool) throws -> DecimalFormHost<AnyView> {
        let tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let vm = MainViewModel(repo: DossierMDRepository(api: api, tokens: tokens), startBackgroundWork: false)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"synthetic@example.com","display_name":"Alex","units":[],"country":"GB"}"#.utf8))
        let session = Session(me: me, activeFamilyId: "family", selfMemberId: nil, role: "owner", flagResolution: .resolved)
        return DecimalFormHost(settings ? AnyView(SettingsScreen(vm: vm, session: session, initialPanel: "plan")) : AnyView(PlanLimitsScreen(vm: vm, session: session)))
    }
    override func tearDown() async throws { RepoStubURLProtocol.reset() }

    func testConfirmedSettingsUsagePublishesWithoutAnotherReadAndRejectsOtherOwner() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: "{}") }
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Sam Rivera").utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: nil, role: "owner", flagResolution: .resolved)
        RecoveryURLProtocol.route("/usage", .init(body: "{}"))
        let read = PlanRead()
        await read.refresh(fixture.repository, session)
        let count = RecoveryURLProtocol.requests().count
        var confirmed = UsageOut()
        confirmed.digest_email_enabled = true
        read.publishConfirmedUsage(confirmed, owner: planReadOwner(fixture.repository, session))
        XCTAssertTrue(read.usage.value?.digest_email_enabled == true)
        read.publishConfirmedUsage(UsageOut(), owner: "retired-family")
        XCTAssertTrue(read.usage.value?.digest_email_enabled == true)
        XCTAssertEqual(RecoveryURLProtocol.requests().count, count)
        RecoveryURLProtocol.reset()
    }

    func testStalePlanReadCannotOverwriteConfirmedSettingsUsage() async throws {
        RecoveryURLProtocol.reset()
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Sam Rivera").utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: nil, role: "owner", flagResolution: .resolved)
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route("/usage", .init(body: #"{"digest_email_enabled":false}"#, gate: gate))
        let read = PlanRead()
        let pending = Task { await read.refresh(fixture.repository, session) }
        try await waitUntil { gate.isPending }
        var confirmed = UsageOut(); confirmed.digest_email_enabled = true
        read.publishConfirmedUsage(confirmed, owner: planReadOwner(fixture.repository, session))
        gate.release(); await pending.value
        XCTAssertTrue(read.usage.value?.digest_email_enabled == true)
        XCTAssertEqual(RecoveryURLProtocol.count("/usage"), 1)
    }

    func testBothMountsRefreshUsageExactlyOnceOnBilling404() async throws {
        for settings in [false, true] {
            RepoStubURLProtocol.reset()
            var reads = 0
            let enabled = billingUsage, disabled = offUsage
            RepoStubURLProtocol.respond { request in
                if request.url!.path.hasSuffix("/usage") {
                    reads += 1
                    return .init(status: 200, contentType: "application/json", body: reads == 1 ? enabled : disabled)
                }
                return .init(status: 404, contentType: "application/json", body: #"{"detail":"Billing disabled"}"#)
            }
            let host = try host(settings)
            defer { host.close() }
            try await host.reveal("Free during early access")
            XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Family plan" || $0.accessibilityLabel == "Payment issue" })
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/usage").count, 2)
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/billing").count, 1)
        }
    }
    func testBothMountsKeepKnownPlanOn503AndRetryTheBillingRead() async throws {
        for settings in [false, true] {
            RepoStubURLProtocol.reset()
            let usage = billingUsage
            RepoStubURLProtocol.respond { request in
                request.url!.path.hasSuffix("/usage")
                    ? .init(status: 200, contentType: "application/json", body: usage)
                    : .init(status: 503, contentType: "application/json", body: #"{"detail":"Unavailable"}"#)
            }
            let host = try host(settings)
            defer { host.close() }
            try await host.reveal("Couldn't load payment details.")
            try await host.reveal("Family plan")
            for attempt in 2...3 {
                let usageGate = RecoveryResponseGate(), billingGate = RecoveryResponseGate()
                defer { usageGate.release(); billingGate.release() }
                RepoStubURLProtocol.respond { request in
                    if request.url!.path.hasSuffix("/usage") {
                        return .init(status: 200, contentType: "application/json", body: usage, gate: usageGate)
                    }
                    if request.url!.path.hasSuffix("/billing") {
                        return .init(status: attempt == 2 ? 503 : 200, contentType: "application/json",
                                     body: attempt == 2 ? #"{"detail":"Unavailable"}"# : #"{"plan":"family","status":"active","referral_enabled":false,"promo_enabled":false}"#,
                                     gate: billingGate)
                    }
                    return .init(status: 200, contentType: "application/json", body: "{}")
                }
                try await host.reveal("Retry payment details")
                try await host.activate("Retry payment details")
                try await host.waitFor { usageGate.isPending }
                try await host.waitFor {
                    host.accessibleObjects.contains { $0.accessibilityLabel == "Retry payment details" && $0.accessibilityTraits.contains(.notEnabled) }
                }
                XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Couldn't load payment details." })
                XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Retry payment details" && $0.accessibilityTraits.contains(.notEnabled) })
                XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/billing").count, attempt - 1)
                usageGate.release()
                try await host.waitFor { billingGate.isPending }
                XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Couldn't load payment details." })
                XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Retry payment details" && $0.accessibilityTraits.contains(.notEnabled) })
                billingGate.release()
                if attempt == 2 {
                    // Error text alone is stale during retry; enabled Retry proves it settled.
                    try await host.waitFor {
                        host.accessibleObjects.contains { $0.accessibilityLabel == "Retry payment details" && !$0.accessibilityTraits.contains(.notEnabled) }
                    }
                    XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Couldn't load payment details." })
                } else {
                    // The held phases above prove that a pending retry cannot clear the error.
                    try await host.waitFor {
                        !host.accessibleObjects.contains { $0.accessibilityLabel == "Couldn't load payment details." }
                    }
                    XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Retry payment details" })
                    try await host.reveal("Family plan")
                }
                XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/usage").count, attempt)
                XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/billing").count, attempt)
            }
            XCTAssertTrue(RepoStubURLProtocol.requests.allSatisfy { $0.request.httpMethod == "GET" })
        }
    }
    func testUnchangedOrFailedUsageRefreshKeeps404UnavailableWithoutLooping() async throws {
        for failed in [false, true] {
            RepoStubURLProtocol.reset()
            var reads = 0
            let usage = billingUsage
            RepoStubURLProtocol.respond { request in
                if request.url!.path.hasSuffix("/usage") {
                    reads += 1
                    return .init(status: failed && reads > 1 ? 503 : 200, contentType: "application/json", body: usage)
                }
                return .init(status: 404, contentType: "application/json", body: #"{"detail":"Billing disabled"}"#)
            }
            let host = try host(false)
            defer { host.close() }
            try await host.reveal("Plan details unavailable")
            try await host.reveal("Retry payment details")
            try await host.waitFor {
                host.accessibleObjects.contains { $0.accessibilityLabel == "Retry payment details" && !$0.accessibilityTraits.contains(.notEnabled) }
            }
            try await host.reveal("People: 2 / 3")
            if failed { try await host.reveal("Couldn't refresh plan and limits. Showing the last known usage.") }
            XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Family plan" || $0.accessibilityLabel == "Payment issue" })
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/usage").count, 2)
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/billing").count, 1)
        }
    }
}
