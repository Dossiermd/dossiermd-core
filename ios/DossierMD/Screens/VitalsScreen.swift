import HealthKit
import SwiftUI

// Port of android ui/Screens.kt — VitalsScreen (the Health tab) + HealthKitSyncCard (the
// Health Connect sync card, adapted to Apple Health per PORTING.md "Platform substitutions";
// the Samsung Health card is a recorded Android-only parity exception and is not ported).

// --- Health (flagship: Apple Health sync) ---------------------------------

struct VitalsScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let onOpenReminders: () -> Void
    /// Opens the history of one of the login's own series.
    let onOpenMetric: (String) -> Void

    @State private var readings: LoadState<[MeasurementOut]> = .loading
    @State private var retry = 0

    var body: some View {
        ScreenColumn("Health") {
            HealthKitSyncCard(vm: vm, session: session)

            Button(action: onOpenReminders) {
                Text("Measurement reminders").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)

            // Without the login's own person there is nobody whose readings these would be.
            if session.selfMemberId != nil {
                SectionCard("Recent readings") {
                    ListState(state: readings, empty: "No readings yet — sync from Apple Health. Synced nights are on the Sleep page.", onRetry: { retry += 1 }) { list in
                        ForEach(Array(list.sorted { $0.measured_at > $1.measured_at }.prefix(30))) { m in
                            RowItem(
                                title: prettyMetric(m.metric_type, m.custom_metric),
                                subtitle: "\(m.display()) · \(fmtDate(m.measured_at)) · \(sourceLabel(m.source, m.source_label, m.source_app))" + (measurementForComputation(m) == nil ? " · Unit needs review — excluded from calculations" : ""),
                                onClick: { onOpenMetric(seriesKeyOf(m)) }
                            )
                        }
                    }
                }
            }
        }
        // Reload readings whenever a sync finishes (syncMessage changes).
        .loadTask(id: ("\(vm.syncMessage ?? "")|\(session.selfMemberId ?? "")|\(retry)") + "|\(displayZone().identifier)", into: $readings) {
            guard let own = session.selfMemberId else { return [] }
            return try await vm.repo.measurements(session.activeFamilyId, own)
        }
    }
}

/**
 * Apple Health sync card — status (availability · access · N readings · last synced), a
 * "Sync now" button, and a re-import. ONE component, shown on both the Health tab and the
 * Integrations screen (mirrors the LibreView integration row's status + Sync now). The iOS
 * twin of the Android HealthConnectSyncCard: HealthKit is built into iOS, so the Android
 * install/update-the-provider branches collapse to a single "not available on this device"
 * fallback.
 */
struct HealthKitSyncCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session

    // Re-check permissions + source stats whenever a sync finishes.
    @State private var granted: LoadState<Bool> = .loading
    @State private var source: LoadState<HealthSourceOut?> = .loading
    // Mirrored into @State (rather than bound straight to the static pref) because the pref is not
    // observable, so a plain Binding would leave the switch visually stuck.
    @State private var liveGlucose = GlucoseObserver.enabled

    private var available: Bool { HKHealthStore.isHealthDataAvailable() }

    var body: some View {
        SectionCard("Apple Health") {
            if !canEdit(session) {
                MutedText(VIEW_ONLY_MESSAGE + " — syncing is off.")
            } else {
                cardBody
            }
        }
        .loadTask(id: vm.syncMessage ?? "", into: $granted) {
            await vm.repo.health.hasAllPermissions()
        }
        .loadTask(id: "\(vm.syncMessage ?? "")|\(session.selfMemberId ?? "")", into: $source) {
            guard let mid = session.selfMemberId else { return nil }
            return ((try? await vm.repo.api.healthSources(session.activeFamilyId, memberId: mid)) ?? [])
                .first { $0.kind == "apple_health" }
        }
    }

    @ViewBuilder private var cardBody: some View {
        let hasPerms = granted.value == true
        let src = source.value ?? nil
        let statusLine: String = {
            if !available { return "Not available" }
            if !hasPerms { return "Tap Sync now to grant access" }
            return "Connected"
        }()
        Text("Apple Health · \(statusLine)")
            .font(.subheadline)
            .fontWeight(.semibold)
        MutedText(
            src.map { s in
                var line = "\(s.reading_count) readings"
                if let d = s.last_synced_at { line += " · synced \(fmtDate(d))" }
                return line
            } ?? "Reads steps and vitals from Apple Health on-device — only the readings are sent, "
                + "nothing leaves your phone unencrypted."
        )
        if let message = vm.syncMessage {
            Text(message)
                .font(.subheadline)
                .foregroundStyle(Color.brandPrimary)
        }
        if available {
            Button {
                if vm.syncing {
                    vm.cancelHealthSync()
                    return
                }
                vm.startSync(session: session) {
                    // Ask HealthKit for read access, then sync with whatever was granted —
                    // readSamples skips types we lack access to (the permission-launcher
                    // result handler on Android).
                    Task {
                        if let hk = vm.repo.health as? HealthKitManager {
                            try? await hk.requestPermissions()
                        }
                        // Background delivery can only be enabled once access exists, so the
                        // launch-time attempt failed for a first-run user — this is the moment it
                        // can succeed. Idempotent.
                        GlucoseObserver.start()
                        vm.syncHealth(session: session)
                    }
                }
            } label: {
                if vm.syncing {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small).accessibilityHidden(true)
                        Text("Cancel sync")
                    }
                    .frame(maxWidth: .infinity)
                } else {
                    Text("Sync now").frame(maxWidth: .infinity)
                }
            }
            .buttonStyle(.brandProminent)
            .disabled(session.selfMemberId == nil)
            Button {
                vm.resyncHealth(session: session)
            } label: {
                Text("Re-import the last year (fix missing readings)").frame(maxWidth: .infinity)
            }
            .disabled(vm.syncing || session.selfMemberId == nil)
            // Glucose only — the one reading whose value decays in minutes. Everything else keeps
            // arriving on the ordinary sync (Health/GlucoseObserver.swift explains why).
            Toggle(isOn: $liveGlucose) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Live glucose updates").font(.body)
                    MutedText("Update your readings and widgets as soon as a CGM app writes to Apple Health, instead of waiting for the next sync.")
                }
            }
            .onChange(of: liveGlucose) { _, on in GlucoseObserver.enabled = on }
            .padding(.top, 8)
        } else {
            MutedText("Health data isn't available on this device.")
        }
    }
}
