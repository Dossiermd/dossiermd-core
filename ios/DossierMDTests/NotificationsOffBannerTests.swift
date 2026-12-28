import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

/// TWIN: Android NotificationsOffBannerTest. The system's answer comes from a fake.
@MainActor
final class NotificationsOffBannerTests: XCTestCase {
    private final class System { var denied = true }
    private let tokens = TokenStore()
    private let session = Session(me: Me(id: "user-1", email: "fixture@example.com", display_name: "Maya", units: []),
                                  activeFamilyId: "family-1", selfMemberId: "mem-1", role: "owner")

    override func setUp() async throws {
        tokens.clear()
        await tokens.reminderPublication.currentRetirement?.finish()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        RepoStubURLProtocol.reset()
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            let body: String
            if path.hasSuffix("/members") { body = #"[{"id":"mem-1","display_name":"Maya","is_self":true}]"# }
            else if path.hasSuffix("/events") {
                body = #"[{"id":"e1","member_id":"mem-1","event_type":"measurement","title":"Weigh in","scheduled_for":"2026-09-08","status":"scheduled"}]"#
            }
            else if path.hasSuffix("/usage") { body = "{}" }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }
    override func tearDown() async throws { tokens.clear(); RepoStubURLProtocol.reset() }

    private func repo() -> DossierMDRepository {
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        return DossierMDRepository(api: api, rawApi: api, tokens: tokens)
    }
    private func says<V: View>(_ host: DecimalFormHost<V>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }

    func testRemindersSayTheyAreBlockedUntilNotificationsAreBackOn() async throws {
        let system = System()
        var opened: [URL] = []
        let host = DecimalFormHost(RemindersScreen(repo: repo(), session: session, todayDate: "2026-09-07")
            .environment(\.notificationsDenied) { system.denied }
            .environment(\.openURL, OpenURLAction { opened.append($0); return .handled }))
        defer { host.close() }
        try await host.waitFor { self.says(host, "Notifications are off for DossierMD, so reminders won't appear.") }
        try await host.waitFor { self.says(host, "Blocked · Measurement") }
        XCTAssertFalse(says(host, "Scheduled · Measurement"))
        try await host.activate("Open notification settings")
        XCTAssertEqual(opened.map(\.absoluteString), [UIApplication.openNotificationSettingsURLString])

        system.denied = false
        NotificationCenter.default.post(name: UIApplication.didBecomeActiveNotification, object: nil)
        try await host.waitFor { !self.says(host, NOTIFICATIONS_OFF) && self.says(host, "Scheduled · Measurement") }
    }

    func testTheNotificationsScreenHasTheBannerToo() async throws {
        let host = DecimalFormHost(NotificationsScreen(repo: repo(), session: session, onChanged: {}, onNavigate: { _ in })
            .environment(\.notificationsDenied) { true })
        defer { host.close() }
        try await host.waitFor { self.says(host, NOTIFICATIONS_OFF) && self.says(host, OPEN_NOTIFICATION_SETTINGS) }
    }
}
