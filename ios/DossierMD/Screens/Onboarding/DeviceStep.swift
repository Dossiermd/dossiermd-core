import HealthKit
import SwiftUI

// TWIN: web/src/components/onboarding/DeviceStep.tsx ↔ Android ui/onboarding/DeviceStep.kt.
//
// iOS has no outside redirect: HealthKit's permission sheet opens on top of the app and returns
// here, so (unlike web) this step needs no resume marker. Cloud connectors (Withings, Oura, …) hand
// the person to a browser and back through the Integrations deep link, which cannot be done inside
// a wizard sheet, so they are named and left to Integrations.
//
// PLATFORM DEVIATION: HealthKit never says whether a READ type was allowed (Health/HealthKitManager.swift,
// deviation 1), so unlike Android's none/some/all grant this step only knows whether access was
// ASKED for, the same approximation Settings → Apple Health shows as "Connected".

let DEVICE_CLOUD_NOTE =
    "Watches, scales and other services (such as Withings or Oura) connect from Integrations in the menu."
let DEVICE_NOT_AVAILABLE = "Apple Health is not available on this device."
let DEVICE_NOT_EDITABLE = "Connecting a device is not available on this account."

/// The recap line once access was asked for; nothing before that.
func deviceRecap(_ asked: Bool) -> RecapItem? {
    asked ? RecapItem(kind: "device", id: "apple_health", label: "Apple Health connected", route: "integrations") : nil
}

/// One plain line for the connection state.
func deviceStatusLine(_ available: Bool, _ asked: Bool) -> String {
    if !available { return DEVICE_NOT_AVAILABLE }
    return asked ? "Connected. You can change what is shared in the Health app." : "Not connected yet."
}

/// "Connect a device": asks for HealthKit access inline, starts a first sync, and lets the person
/// continue once access was asked for.
struct DeviceStep: View {
    let scope: FollowUpScope

    @State private var asked = false
    @State private var requesting = false

    private var available: Bool { HKHealthStore.isHealthDataAvailable() }
    private var canConnect: Bool { available && scope.session.canEdit && !scope.selfId.isEmpty && !requesting }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            MutedText(deviceStatusLine(available, asked))
            if !scope.session.canEdit { MutedText(DEVICE_NOT_EDITABLE) }
            if available && !asked {
                Button { connect() } label: {
                    Text("Connect Apple Health").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(!canConnect)
            }
            MutedText(DEVICE_CLOUD_NOTE)
            if asked {
                Button {
                    if let item = deviceRecap(asked) { scope.addRecap(item) }
                    scope.onDone()
                } label: {
                    Text("Continue").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
            }
        }
        // Already asked earlier (Settings, or a previous run): show it as connected.
        .task { asked = await scope.vm.repo.health.hasAllPermissions() }
    }

    /// Ask HealthKit for read access, then sync with whatever was granted (readSamples skips types
    /// we lack access to), as Settings → Apple Health does.
    private func connect() {
        guard canConnect else { return }
        requesting = true
        let vm = scope.vm
        let session = scope.session
        Task { @MainActor in
            if let hk = vm.repo.health as? HealthKitManager {
                asked = await hk.requestPermissions()
            }
            if asked {
                // Background delivery can only be enabled once access exists. Idempotent.
                GlucoseObserver.start()
                vm.syncHealth(session: session)
            }
            requesting = false
        }
    }
}
