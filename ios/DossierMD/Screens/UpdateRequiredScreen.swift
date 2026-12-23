import SwiftUI

// TWIN: Android ui/UpdateRequiredScreen.kt ↔ web "Update required" (ADR-0062). Copy:
// Data/ClientSignal.swift, pinned by tests/fixtures/client_signal_v1.json.

/// The app's App Store page. A compile-time constant, never anything a server sent.
/// nil until the app has a store listing (there is no App Store id yet); the button is hidden
/// while it is nil.
let APP_STORE_URL: URL? = nil

/// The blocking screen `AppRoot` shows instead of everything else while
/// ``ClientUpgradeState/required`` is set. It reads and clears nothing on the device.
struct UpdateRequiredScreen: View {
    @ObservedObject private var state = ClientUpgradeState.shared
    @Environment(\.openURL) private var openURL
    /// Re-reads `GET /client-policy` for "Check again" (`repo.checkClientPolicy`): true = still
    /// below the floor, false = supported, nil = could not read.
    let check: () async -> Bool?
    /// There is a signed-in session with a saved offline copy (`repo.canViewOfflineCopy`).
    let canViewOffline: Bool
    @Environment(\.overAppLock) private var overLock

    init(canViewOffline: Bool = false, check: @escaping () async -> Bool?) {
        self.canViewOffline = canViewOffline
        self.check = check
    }

    var body: some View {
        VStack(spacing: 16) {
            Text(UPDATE_REQUIRED_TITLE)
                .font(.title2.weight(.semibold))
                .fontDesign(.serif)
                .accessibilityAddTraits(.isHeader)
            Text(UPDATE_REQUIRED_BODY_IOS)
                .font(.subheadline)
                .multilineTextAlignment(.center)
            Text(UPDATE_REQUIRED_KEPT_NOTE)
                .font(.subheadline)
                .foregroundStyle(Color.brandMutedFg)
                .multilineTextAlignment(.center)
            if let store = APP_STORE_URL {
                Button(UPDATE_REQUIRED_OPEN_STORE_IOS) { openURL(store) }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("update.store")
            }
            Button(UPDATE_REQUIRED_CHECK_AGAIN) {
                Task { await state.checkAgain(check) }
            }
            .disabled(state.checking)
            .accessibilityIdentifier("update.check")
            if canViewOffline {
                Button(UPDATE_REQUIRED_VIEW_OFFLINE) { state.viewOffline() }
                    .accessibilityIdentifier("update.offline")
            }
            if let message = state.message {
                Text(message)
                    .font(.subheadline)
                    .multilineTextAlignment(.center)
                    .accessibilityIdentifier("update.message")
            }
        }
        .padding(32)
        .frame(maxWidth: 480)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("update.required")
        .onChange(of: state.message) { _, message in
            if let message { announce(message, overLock: overLock) }
        }
    }
}

/// The strip `MainShell` shows INSTEAD of the offline banner while the person views the offline
/// copy behind "Update required". "Update" goes back to the blocking screen.
struct UpdateRequiredOfflineBanner: View {
    @ObservedObject private var state = ClientUpgradeState.shared

    var body: some View {
        HStack(spacing: 8) {
            Text(UPDATE_REQUIRED_OFFLINE_BANNER)
                .font(.caption.weight(.medium))
                .accessibilityAddTraits(.updatesFrequently)
            Spacer(minLength: 8)
            Button(UPDATE_REQUIRED_OFFLINE_BACK) { state.leaveOffline() }
                .accessibilityIdentifier("update.offline.back")
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 16)
        .padding(.vertical, 6)
        .foregroundStyle(Color.brandMutedFg)
        .background(Color.brandMuted)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("update.offline.banner")
    }
}
