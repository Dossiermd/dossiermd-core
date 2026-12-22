import SwiftUI
import WidgetKit

/// The widget taps that keep failing to reach DossierMD (`PendingWidgetAction.isStuck`), for the shell.
/// iOS only: an Android widget tap writes in the app's own process and says so when it fails.
@MainActor final class StuckWidgetTaps: ObservableObject {
    static let shared = StuckWidgetTaps()

    @Published private(set) var taps: [PendingWidgetAction] = []

    func reload() {
        let stuck = WidgetActionQueue.pending().filter(\.isStuck)
        if stuck != taps { taps = stuck }
    }

    func discard() {
        let discarded = taps
        discarded.forEach(WidgetActionQueue.remove)
        reload()
        // The tiles still count the discarded taps, and the rebuild may not get through either. A
        // dose is counted out; the water total is withheld until its next read.
        WidgetSnapshotStore.write(WidgetSnapshotStore.read(), merging: { _, current, _ in
            var out = current
            let zone = current.zone.flatMap(TimeZone.init(identifier:)) ?? displayZone()
            func isOf(_ stamp: Int64?, _ tap: PendingWidgetAction) -> Bool {
                stamp.map { isoDate(Date(timeIntervalSince1970: Double($0) / 1000), in: zone) } == isoDate(tap.at, in: zone)
            }
            for tap in discarded {
                switch tap.kind {
                case .dose: if isOf(current.syncedAt, tap) { out = out.withDoseDiscarded(tap.supplementId) }
                case .water: if isOf(current.readingsSyncedAt, tap) { out.readingsSyncedAt = nil }
                }
            }
            return out
        })
        WidgetCenter.shared.reloadAllTimelines()
        Reminders.pollNow()
    }
}

func stuckWidgetTapsMessage(_ count: Int) -> String {
    count == 1
        ? "1 entry you logged from a widget hasn't reached DossierMD. It is saved on this device, and the app will keep trying."
        : "\(count) entries you logged from a widget haven't reached DossierMD. They are saved on this device, and the app will keep trying."
}

/// Persistent, so a tap made on the Home Screen is never held without the user knowing.
struct StuckWidgetTapsNotice: View {
    @ObservedObject private var stuck = StuckWidgetTaps.shared
    @State private var confirming = false

    var body: some View {
        if !stuck.taps.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                FormActionMessage(error: stuckWidgetTapsMessage(stuck.taps.count))
                Button("Discard", role: .destructive) { confirming = true }
                    .frame(minHeight: 44)
                    .accessibilityLabel("Discard widget entries")
            }
            .padding(.horizontal, 16)
            .confirmationDialog("Discard these widget entries?", isPresented: $confirming, titleVisibility: .visible) {
                Button("Discard", role: .destructive) { stuck.discard() }
                Button("Cancel", role: .cancel) {}
            } message: { Text("This removes the copies on this device. They may already be in your saved history.") }
        }
    }
}
