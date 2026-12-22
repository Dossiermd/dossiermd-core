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
        // The tiles still count the discarded taps, and the rebuild may not get through either.
        // Whether DossierMD has them is unknown, so the figures they are in are withheld, not
        // corrected, until the next read: shown as not taken, a dose could be taken twice.
        WidgetSnapshotStore.write(WidgetSnapshotStore.read(), merging: { _, current, _ in
            var out = current
            if discarded.contains(where: { $0.kind == .dose }) { out.syncedAt = nil }
            if discarded.contains(where: { $0.kind == .water }) { out.readingsSyncedAt = nil }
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
