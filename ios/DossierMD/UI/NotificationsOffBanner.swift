import SwiftUI
import UIKit
import UserNotifications

// TWIN: Android ui/NotificationsOffBanner.kt (byte-identical copy; Android also asks its reminder channels).
let NOTIFICATIONS_OFF = "Notifications are off for DossierMD, so reminders won't appear."
let OPEN_NOTIFICATION_SETTINGS = "Open notification settings"
let REMINDER_BLOCKED = "Blocked"

private struct NotificationsDeniedKey: EnvironmentKey {
    /// Only a refusal: before the first ask there is nothing to turn on in the system settings.
    static let defaultValue: () async -> Bool = {
        await UNUserNotificationCenter.current().notificationSettings().authorizationStatus == .denied
    }
}
private struct RemindersBlockedKey: EnvironmentKey { static let defaultValue = false }
extension EnvironmentValues {
    /// Whether the system refuses this app's notifications; a test supplies its own answer.
    var notificationsDenied: () async -> Bool {
        get { self[NotificationsDeniedKey.self] }
        set { self[NotificationsDeniedKey.self] = newValue }
    }
    /// Set by the Reminders screen: its scheduled rows then read [REMINDER_BLOCKED].
    var remindersBlocked: Bool {
        get { self[RemindersBlockedKey.self] }
        set { self[RemindersBlockedKey.self] = newValue }
    }
}

/// A screen with the banner on top while notifications are off. The state is read again each time the
/// app becomes active, so coming back from the system settings updates the screen.
struct NotificationsOffScreen<Content: View>: View {
    @ViewBuilder let content: () -> Content
    @Environment(\.notificationsDenied) private var notificationsDenied
    @State private var blocked = false

    var body: some View {
        VStack(alignment: .leading) {
            if blocked { NotificationsOffBanner() }
            content()
        }
        .environment(\.remindersBlocked, blocked)
        .task { blocked = await notificationsDenied() }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in
            Task { @MainActor in blocked = await notificationsDenied() }
        }
    }
}

struct NotificationsOffBanner: View {
    @Environment(\.openURL) private var openURL

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(NOTIFICATIONS_OFF)
            Button(OPEN_NOTIFICATION_SETTINGS) {
                if let url = URL(string: UIApplication.openNotificationSettingsURLString) { openURL(url) }
            }
            .frame(minHeight: 44)
        }
        .font(.subheadline)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(Color.brandMuted)
    }
}
