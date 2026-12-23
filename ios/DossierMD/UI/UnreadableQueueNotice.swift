import SwiftUI

// TWIN: Android ui/UnreadableQueueNotice.kt. Every string is byte-identical.
let DISCARD_UNREADABLE = "Discard unreadable entries"
let DISCARD_UNREADABLE_TITLE = "Discard unreadable entries?"
let DISCARD_UNREADABLE_FAILED = "Couldn't discard the unreadable entries. Try again."

func unreadableEntriesLine(_ count: Int) -> String {
    count == 1 ? "1 entry waiting to be sent can't be read by this app. It is kept."
        : "\(count) entries waiting to be sent can't be read by this app. They are kept."
}

/// What the person agrees to lose, said before anything is deleted. "May": the queue also holds an
/// entry whose answer was lost, or that DossierMD accepted a moment ago, and unreadable ones can't say.
func discardUnreadableBody(_ damage: QueueDamage) -> String {
    switch damage {
    case .entries:
        return "These entries were waiting to be sent, and DossierMD may never have received them. " +
            "Discarding deletes them from this device, and they can't be recovered. Entries that can be read stay. " +
            "Check your saved history before you enter any of them again."
    case .file:
        return "The entries on this device were waiting to be sent, and DossierMD may never have received them. " +
            "Discarding deletes all of them from this device, and they can't be recovered. " +
            "Check your saved history before you enter any of them again."
    }
}

/// "Measurement · 3 Sep 2026 09:41", from what the entry still says about itself.
func unreadableEntryLabel(_ entry: UnreadableEntry) -> String {
    let kind = entry.kind.map { kind -> String in
        let words = kind.replacingOccurrences(of: "_", with: " ")
        return words.prefix(1).uppercased() + words.dropFirst()
    }
    return [kind ?? "Entry", entry.capturedAtEpochMs.map { fmtInstant($0) }].compactMap { $0 }.joined(separator: " · ")
}

/// Entries waiting to be sent that cannot be read, online and offline alike: the one line saying they
/// are kept, and, only when they can never be read again (`UnreadableQueue.damage`), the way to
/// discard them. A phone that is still locked or a Keychain that did not answer shows the line alone.
struct UnreadableQueueNotice: View {
    let queue: OfflineQueue
    let state: UnreadableQueue
    /// What the open dialog named; the discard deletes nothing else.
    @State private var confirming: UnreadableQueue?
    @State private var failed = false

    var body: some View {
        if state.cannotOpen || !state.entries.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                FormActionMessage(error: state.cannotOpen ? QUEUE_CANNOT_OPEN_MESSAGE : unreadableEntriesLine(state.entries.count))
                if failed { WriteErrorText(message: DISCARD_UNREADABLE_FAILED) }
                if state.damage != nil {
                    Button(DISCARD_UNREADABLE) { failed = false; confirming = state }.frame(minHeight: 44)
                }
            }
            .sheet(isPresented: Binding(get: { confirming != nil }, set: { if !$0 { confirming = nil } })) {
                if let shown = confirming, let damage = shown.damage {
                    DiscardUnreadableSheet(damage: damage, entries: shown.entries,
                                           onDiscard: { confirming = nil; discard(damage) },
                                           onCancel: { confirming = nil })
                }
            }
        }
    }

    private func discard(_ damage: QueueDamage) {
        let queue = queue
        Task {
            // False means the damage is no longer there: nothing was deleted, and the shell reads again.
            do { _ = try await Task.detached { try await queue.discardUnreadable(damage) }.value }
            catch { failed = true }
        }
    }
}

/// The confirmation, as a sheet rather than an alert: the list of entries has to be able to scroll.
struct DiscardUnreadableSheet: View {
    let damage: QueueDamage
    let entries: [UnreadableEntry]
    let onDiscard: () -> Void
    let onCancel: () -> Void

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Text(discardUnreadableBody(damage))
                    ForEach(Array(entries.enumerated()), id: \.offset) { MutedText(unreadableEntryLabel($0.element)) }
                    Button("Discard", role: .destructive, action: onDiscard)
                        .buttonStyle(.borderedProminent)
                        .frame(minHeight: 44)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(16)
            }
            .background(Color.brandBackground)
            .navigationTitle(DISCARD_UNREADABLE_TITLE)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: onCancel) } }
        }
        .presentationDetents([.medium, .large])
    }
}
