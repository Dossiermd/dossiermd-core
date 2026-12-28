import XCTest
import SwiftUI
@testable import DossierMD

// A report refusal withdraws a shown link + password in BOTH native mint dialogs.
// TWIN: Android ui/ReportAvailabilityTest.kt + HubDataLayerTest ↔ web reportAvailability.test.ts /
// ReportShareDialog.test.tsx. Real MainViewModel/repository over RecoveryURLProtocol, the real
// SwiftUI dialogs hosted in DecimalFormHost. These require `xcodebuild test` on a Mac.
final class ReportAvailabilityTests: XCTestCase {
    private var fixture: VMFixture!
    private var vm: MainViewModel!
    private let url = "https://example.test/report/tok-secret"
    private let password = "pw-secret-123"
    private var created: String {
        #"{"id":"link","url":"\#(url)","password":"\#(password)","password_protected":true,"expires_at":"2026-12-01","created_at":"2026-10-11"}"#
    }
    private let cases: [(Int, String?)] = [(404, nil), (410, nil), (503, "restore_replay_pending"), (503, "restore_gate_busy")]

    @MainActor
    override func setUp() async throws {
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
            fixture = VMFixture.make()
            try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
            vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        }
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
    }

    override func tearDown() async throws {
        await MainActor.run {
            vm?.onAppBackgrounded()
            vm?.cancelSignIn()
            fixture?.tearDown()
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
    }

    private func refusal(_ status: Int, _ code: String?) -> RecoveryURLProtocol.Reply {
        let detail = code.map { #"{"code":"\#($0)","message":"server copy"}"# } ?? #""This report is unavailable.""#
        return .init(status: status, body: #"{"detail":\#(detail)}"#, headers: ["Retry-After": "7"])
    }

    // MARK: pure twins

    func testCopyIsByteIdenticalToTheTwins() {
        XCTAssertEqual(REPORT_UNAVAILABLE_MESSAGE, "This report is unavailable.")
        XCTAssertEqual(LINK_UNAVAILABLE_MESSAGE, "This link has expired or is unavailable.")
        XCTAssertEqual(RESTORE_REPLAY_MESSAGE, "Your records are being restored. Please try again shortly.")
        XCTAssertEqual(RESTORE_GATE_BUSY_MESSAGE, "The service is busy. Please try again shortly.")
        XCTAssertEqual(REPORT_RETRY_LABEL, "Try again")
    }

    func testWithdrawalAndRecoveryMessagesMatchExactCodesOnly() {
        for status in [404, 410] {
            XCTAssertEqual(reportAvailabilityMessage(status, nil, publicLink: true), LINK_UNAVAILABLE_MESSAGE)
            XCTAssertEqual(reportAvailabilityMessage(status, nil, publicLink: false), REPORT_UNAVAILABLE_MESSAGE)
        }
        XCTAssertEqual(reportAvailabilityMessage(503, "restore_replay_pending", publicLink: false), RESTORE_REPLAY_MESSAGE)
        XCTAssertEqual(reportAvailabilityMessage(503, "restore_gate_busy", publicLink: true), RESTORE_GATE_BUSY_MESSAGE)
        XCTAssertNil(reportAvailabilityMessage(409, "hub_version_conflict", publicLink: false))
        XCTAssertNil(reportAvailabilityMessage(409, "private_source", publicLink: false))
        XCTAssertNil(reportAvailabilityMessage(410, "file_blocked", publicLink: false))
        XCTAssertNil(reportAvailabilityMessage(503, nil, publicLink: false))
        XCTAssertNil(reportAvailabilityMessage(409, "restore_replay_pending", publicLink: false))
        XCTAssertNil(reportAvailabilityMessage(401, nil, publicLink: true))
    }

    func testRetryDelayUsesAPositiveDeltaOrTheFallback() {
        XCTAssertEqual(reportRetryDelaySeconds(503, "restore_replay_pending", 7), 7)
        XCTAssertEqual(reportRetryDelaySeconds(503, "restore_replay_pending", 6.2), 7)
        for bad: Double? in [nil, 0, -3, .nan, .infinity] {
            XCTAssertEqual(reportRetryDelaySeconds(503, "restore_replay_pending", bad), 5)
        }
        XCTAssertEqual(reportRetryDelaySeconds(503, "restore_gate_busy", 7), 7)
        XCTAssertEqual(reportRetryDelaySeconds(503, "restore_gate_busy", nil), 1)
        XCTAssertNil(reportRetryDelaySeconds(404, nil, 7))
        XCTAssertNil(reportRetryDelaySeconds(503, nil, 7))
        XCTAssertEqual(retryAfterHeaderSeconds(" 7 "), 7)
        for bad: String? in [nil, "", "-1", "1.5", "Wed, 21 Oct 2026 07:28:00 GMT", "7s", "\u{0667}"] {
            XCTAssertNil(retryAfterHeaderSeconds(bad), bad ?? "nil")
        }
    }

    // Stream recovery. Twin vectors: web reportAvailability.test.ts
    // "stream recovery floors" ↔ Android recoveryFrameDelaySecondsVectors.
    func testRecoveryFrameDelaySecondsVectors() {
        XCTAssertEqual(recoveryFrameDelaySeconds(#"{"code":"restore_replay_pending","retry_after_seconds":5}"#), 5)
        XCTAssertEqual(recoveryFrameDelaySeconds(#"{"code":"restore_gate_busy","retry_after_seconds":1}"#), 1)
        XCTAssertEqual(recoveryFrameDelaySeconds(#"{"code":"restore_replay_pending","retry_after_seconds":7.2}"#), 8)
        XCTAssertEqual(recoveryFrameDelaySeconds(#"{"code":"restore_replay_pending"}"#), 5)
        XCTAssertEqual(recoveryFrameDelaySeconds(#"{"code":"restore_gate_busy","retry_after_seconds":0}"#), 1)
        XCTAssertEqual(recoveryFrameDelaySeconds(#"{"code":"restore_gate_busy","retry_after_seconds":-3}"#), 1)
        XCTAssertEqual(recoveryFrameDelaySeconds(#"{"code":"restore_gate_busy","retry_after_seconds":"9"}"#), 1)
        XCTAssertNil(recoveryFrameDelaySeconds(#"{"code":"private_source","retry_after_seconds":5}"#))
        XCTAssertNil(recoveryFrameDelaySeconds("not json"))
        XCTAssertNil(recoveryFrameDelaySeconds("null"))
    }

    // MARK: HubWrites keep the typed failure (status, body, Retry-After)

    @MainActor func testHubWritesPreserveReportRefusalsAsTypedFailures() async throws {
        let api = fixture.repository.api
        let update = HubUpdate(version: 1, title: "T", default_window: HubWindow(preset: "90d"), tiles: [])
        for (status, code) in cases.dropFirst(2) {
            RecoveryURLProtocol.route("/hubs/hub-1", refusal(status, code))
            do {
                _ = try await saveHubLayout(api, "family-1", "hub-1", update)
                XCTFail("save \(status) must throw")
            } catch let error as ApiError {
                XCTAssertTrue(isRestoreRefusal(error))
            }
        }
    }

    // MARK: the real dialogs

    @MainActor private func credentialsVisible(_ host: DecimalFormHost<AnyView>) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(password) || ($0.accessibilityLabel ?? "").contains(url) }
    }

    // Both native mint dialogs now route through the canonical ReportReview and the
    // native renderer hold — Review issues ONLY the POST report-preview, and no link is ever minted
    // (Create link stays disabled even with a valid receipt). TWIN: Android ReportAvailabilityTest.
    private var reviewed: String {
        #"{"report":{"member_name":"Robert","generated_at":"2026-11-01T12:00:00Z","expires_at":"2026-11-15T12:00:00Z","sections":["records"],"records":[{"record_type":"condition","title":"Fixture asthma"}]},"review_token":"fixture.receipt","review_expires_at":"2026-11-01T12:10:00Z"}"#
    }

    private func linkPosts() -> Int {
        RecoveryURLProtocol.requests().filter { $0.httpMethod == "POST" && ($0.url?.path ?? "").hasSuffix("/report-links") }.count
    }

    private func previewPosts() -> Int {
        RecoveryURLProtocol.requests().filter { $0.httpMethod == "POST" && ($0.url?.path ?? "").hasSuffix("/report-preview") }.count
    }

    // The one DoctorSharingFlow, here with a person preset. Person → Continue → Review
    // issues ONLY POST report-preview; Continue to delivery stays disabled under the hold.
    @MainActor private func loggedInSession() throws -> Session {
        guard case .LoggedIn(let session) = vm.auth else {
            XCTFail("the fixture must be signed in")
            throw NSError(domain: "ReportAvailabilityTests", code: 1)
        }
        return session
    }

    private let roster = #"[{"id":"member-1","display_name":"Robert","is_self":true,"journal_visibility":"private"}]"#

    @MainActor func testPersonReportReviewIsHeldAndNeverMints() async throws {
        RecoveryURLProtocol.reset()
        RecoveryURLProtocol.route("/families/family-1/members", .init(body: roster))
        RecoveryURLProtocol.route("/members/member-1/report-links", .init(body: "[]"))
        RecoveryURLProtocol.route("/members/member-1/report-preview", .init(body: reviewed))
        let session = try loggedInSession()
        let host = DecimalFormHost(AnyView(DoctorSharingFlow(
            repo: fixture.repository, session: session,
            preset: DoctorSharingPreset(memberId: "member-1", sections: ["records"], conditionIds: [], windowDays: nil),
            onDismiss: {}
        )))
        defer { host.close() }
        try await host.activate(DoctorSharingCopy.CONTINUE)
        try await host.activate(ReportReviewCopy.REVIEW_ACTION)
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == ReportReviewCopy.NATIVE_RENDERER_HOLD } }
        // Disabled: the hold withholds delivery and every final action, even with a valid receipt.
        XCTAssertTrue(host.accessibleObjects.contains {
            $0.accessibilityLabel == DoctorSharingCopy.CONTINUE_TO_DELIVERY && $0.accessibilityTraits.contains(.notEnabled)
        })
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == DoctorSharingCopy.CREATE_LINK })
        XCTAssertEqual(previewPosts(), 1)
        XCTAssertEqual(linkPosts(), 0)
        XCTAssertFalse(credentialsVisible(host))
        XCTAssertEqual(try fixture.tokens.accessToken(), "access")
        if case .LoggedIn = vm.auth {} else { XCTFail("a review must not end the session") }
    }
}
